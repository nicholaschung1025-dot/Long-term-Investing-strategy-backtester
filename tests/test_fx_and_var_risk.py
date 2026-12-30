"""Offline tests for opt-in multi-currency FX engine and 3-method VaR/CVaR risk analytics."""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.api.app import create_app
from backend.data.cache import (
    ParquetCacheManager,
    align_market_frame,
    compute_market_provenance,
    infer_symbol_currency,
)
from backend.data.provider import DataProvider, FredProvider
from backend.engine.ast import AssetNode, Condition, IfElseNode, IndicatorOperand, WeightNode
from backend.engine.config import (
    BacktestConfig,
    DividendConfig,
    FrictionConfig,
    RebalanceConfig,
)
from backend.engine.risk import (
    compute_fx_exposure_report,
    compute_portfolio_cov_vol,
    compute_risk_var_report,
)
from backend.engine.simulator import MarketFrame, SimulationResult, SymbolFrame, run_simulation


class _SyntheticProvider(DataProvider):
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        return self.frames[symbol].copy()


class _OfflineFredProvider(FredProvider):
    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        return self._fetch_bundled(series_id)


def _offline_fred() -> _OfflineFredProvider:
    return _OfflineFredProvider(bundled_dir=Path("data_cache/bundled"))


def _make_df(
    dates: pd.DatetimeIndex,
    close_values: np.ndarray | float,
    dividends: np.ndarray | float = 0.0,
) -> pd.DataFrame:
    close = np.broadcast_to(np.asarray(close_values, dtype=float), len(dates)).copy()
    divs = np.broadcast_to(np.asarray(dividends, dtype=float), len(dates)).copy()
    return pd.DataFrame(
        {
            "Open": close,
            "High": close * 1.005,
            "Low": close * 0.995,
            "Close": close,
            "Adj Close": close,
            "Volume": 1_000_000.0,
            "Dividends": divs,
            "Stock Splits": 0.0,
        },
        index=pd.DatetimeIndex(dates, name="Date"),
    )


def _align(
    cache_mgr: ParquetCacheManager,
    symbols: list[str],
    start_date: str,
    end_date: str,
    warmup_days: int = 2,
    *,
    fx_enabled: bool = False,
    base_currency: str = "USD",
    symbol_currencies: dict[str, str] | None = None,
):
    return align_market_frame(
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        warmup_days=warmup_days,
        inflation_mode="none",
        fixed_inflation_rate=0.0,
        cash_yield_mode="zero",
        cache_mgr=cache_mgr,
        offline_only=True,
        fx_enabled=fx_enabled,
        base_currency=base_currency,
        symbol_currencies=symbol_currencies,
    )


def _base_config(
    start_date: str,
    end_date: str,
    **overrides: object,
) -> BacktestConfig:
    data: dict[str, object] = {
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": 100_000.0,
        "execution_timing": "same_close",
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": FrictionConfig(commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0),
        "rebalance": RebalanceConfig(calendar="none", signal_eval_frequency="daily", min_trade_threshold=0.0),
    }
    data.update(overrides)
    return BacktestConfig(**data)


def _empty_sim(dates: list[str], nav: list[float], twr: list[float]) -> SimulationResult:
    return SimulationResult(
        dates=dates,
        nav_nominal=nav,
        nav_real=nav,
        twr_daily_returns=twr,
        twr_index=[1.0 for _ in nav],
        external_cashflows=[0.0 for _ in nav],
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=nav[0] if nav else 0.0,
        total_withdrawn=0.0,
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
        active_until=dates[-1] if dates else None,
    )


def test_infer_symbol_currency_and_invalid_override_validation() -> None:
    assert infer_symbol_currency("CASH", base_currency="HKD") == "HKD"
    assert infer_symbol_currency("0700.HK") == "HKD"
    assert infer_symbol_currency("2330.TW") == "TWD"
    assert infer_symbol_currency("6488.TWO") == "TWD"
    assert infer_symbol_currency("7203.T") == "JPY"
    assert infer_symbol_currency("VWRA.L") == "GBP"
    assert infer_symbol_currency("EXSA.DE") == "EUR"
    assert infer_symbol_currency("600519.SS") == "CNY"
    assert infer_symbol_currency("SPY") == "USD"
    assert infer_symbol_currency("VWRA", overrides={"VWRA": "eur"}) == "EUR"

    cfg = _base_config(
        "2020-01-01",
        "2020-06-30",
        fx_enabled=True,
        base_currency="HKD",
        symbol_currencies={"vwra": "eur"},
    )
    assert cfg.symbol_currencies == {"VWRA": "EUR"}

    with pytest.raises(ValidationError, match="Unsupported currency"):
        _base_config("2020-01-01", "2020-06-30", symbol_currencies={"VWRA": "INVALID"})


def test_fx_disabled_by_default_preserves_legacy_behavior_and_api_none(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2021-06-30")
    hk_close = np.linspace(500.0, 550.0, len(dates))
    hk_divs = np.zeros(len(dates))
    hk_divs[25] = 3.0
    provider = _SyntheticProvider(
        {
            "0700.HK": _make_df(dates, hk_close, dividends=hk_divs),
            "USDHKD=X": _make_df(dates, np.linspace(7.75, 8.25, len(dates))),
        }
    )
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    cache_mgr.refresh_equity("0700.HK", force=True)

    # Even if base_currency='HKD' was left over while fx_enabled=False, FX stays disabled safely.
    market_off, notice_off = _align(
        cache_mgr,
        ["0700.HK"],
        "2021-02-01",
        "2021-06-30",
        warmup_days=5,
        fx_enabled=False,
        base_currency="HKD",
    )
    frame = market_off.symbols["0700.HK"]
    assert market_off.base_currency == "USD"
    assert frame.currency == "USD"
    assert frame.fx_rate is None
    local_hk = provider.frames["0700.HK"].reindex(market_off.dates)
    np.testing.assert_allclose(
        frame.open.to_numpy(), local_hk["Open"].to_numpy(), rtol=0.0, atol=1e-12
    )
    np.testing.assert_allclose(
        frame.close.to_numpy(), local_hk["Close"].to_numpy(), rtol=0.0, atol=1e-12
    )
    np.testing.assert_allclose(
        frame.dividend.to_numpy(), local_hk["Dividends"].to_numpy(), rtol=0.0, atol=1e-12
    )
    assert float(frame.close.iloc[-1]) == pytest.approx(550.0)
    assert "FX rates used offline fallback" not in notice_off.message

    cfg_no_spread = _base_config(
        "2021-02-01",
        "2021-06-30",
        fx_enabled=False,
        friction=FrictionConfig(commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0, fx_spread_bps=0.0),
    )
    cfg_spread_ignored = _base_config(
        "2021-02-01",
        "2021-06-30",
        fx_enabled=False,
        friction=FrictionConfig(commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0, fx_spread_bps=50.0),
    )
    res_a = run_simulation(AssetNode(symbol="0700.HK"), cfg_no_spread, market_off)
    res_b = run_simulation(AssetNode(symbol="0700.HK"), cfg_spread_ignored, market_off)
    assert res_a.total_fees_slippage == 0.0
    assert res_b.total_fees_slippage == 0.0
    assert res_b.nav_nominal[-1] == pytest.approx(res_a.nav_nominal[-1])

    app = create_app(data_dir=tmp_path / "app", provider=provider, fred=_offline_fred(), offline_only=False)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "HK Raw", "tree": {"type": "asset", "symbol": "0700.HK"}}],
            "config": {
                "start_date": "2021-02-01",
                "end_date": "2021-06-30",
                "initial_capital": 100000.0,
                "cash_yield_mode": "zero",
                "inflation_mode": "none",
                "fx_enabled": False,
                "base_currency": "HKD",
            },
        },
    )
    assert resp.status_code == 200
    strat = resp.json()["strategies"][0]
    assert strat["fx_exposure"] is None
    assert strat["risk_var"] is not None


def test_fx_conversion_and_local_currency_indicator_preservation(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2021-06-30")
    n = len(dates)
    # Local asset stays flat at 100 HKD first half, rises smoothly in second half (always > 20-day SMA after rise).
    local_prices = np.concatenate([np.full(40, 100.0), np.linspace(100.0, 120.0, n - 40)])
    # HKD weakens drastically (USDHKD rises 5.0 -> 10.0) so USD price drops (-50%), yet local price rises (+20%).
    usdhkd = np.linspace(5.0, 10.0, n)
    provider = _SyntheticProvider(
        {
            "0700.HK": _make_df(dates, local_prices),
            "SHY": _make_df(dates, np.full(n, 100.0)),
            "USDHKD=X": _make_df(dates, usdhkd),
        }
    )
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    for sym in ("0700.HK", "SHY", "USDHKD=X"):
        cache_mgr.refresh_equity(sym, force=True)

    market, _ = _align(
        cache_mgr,
        ["0700.HK", "SHY"],
        dates[40].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=20,
        fx_enabled=True,
        base_currency="USD",
    )
    hk_frame = market.symbols["0700.HK"]
    # Signals rely on adj_close & ohlcv_frames, which remain in local HKD.
    assert float(hk_frame.adj_close.iloc[-1]) == pytest.approx(120.0)
    assert float(market.ohlcv_frames["0700.HK"]["Close"].iloc[-1]) == pytest.approx(120.0)
    # Trade & NAV close is converted to USD (120 / 10 = 12.0).
    assert float(hk_frame.close.iloc[-1]) == pytest.approx(12.0)

    # Local signal (0700.HK > SMA(20)) must stay True after index >= 41 even though USD-converted price fell.
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="0700.HK", indicator="price"),
                operator=">",
                right=IndicatorOperand(symbol="0700.HK", indicator="sma", window=20),
            )
        ],
        then_branch=AssetNode(symbol="0700.HK"),
        else_branch=AssetNode(symbol="SHY"),
    )
    cfg = _base_config(
        dates[40].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        fx_enabled=True,
        base_currency="USD",
    )
    sim = run_simulation(tree, cfg, market)
    # On dates[40], local price == SMA(20) == 100 so condition is False (holds SHY); on dates[41] it switches to 0700.HK.
    assert sim.weights_history["0700.HK"][0] == pytest.approx(0.0)
    assert sim.weights_history["0700.HK"][1] == pytest.approx(1.0)
    assert sim.weights_history["0700.HK"][-1] == pytest.approx(1.0)
    fx_entry = 1.0 / usdhkd[41]
    fx_end = 1.0 / usdhkd[-1]
    expected_ratio = (120.0 / local_prices[41]) * (fx_end / fx_entry)
    assert sim.nav_nominal[-1] / sim.nav_nominal[1] == pytest.approx(expected_ratio, rel=1e-4)

    # Base currency HKD converts plain SPY from USD -> HKD and supports symbol_currencies overrides.
    provider_eur = _SyntheticProvider(
        {
            "SPY": _make_df(dates, np.full(n, 200.0)),
            "VWRA": _make_df(dates, np.full(n, 100.0)),
            "USDHKD=X": _make_df(dates, np.full(n, 8.0)),
            "EURUSD=X": _make_df(dates, np.full(n, 1.25)),
        }
    )
    cache_eur = ParquetCacheManager(cache_dir=tmp_path / "cache_eur", provider=provider_eur, fred=_offline_fred())
    for sym in ("SPY", "VWRA", "USDHKD=X", "EURUSD=X"):
        cache_eur.refresh_equity(sym, force=True)
    market_hkd, _ = _align(
        cache_eur,
        ["SPY", "VWRA"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="HKD",
        symbol_currencies={"VWRA": "EUR"},
    )
    assert float(market_hkd.symbols["SPY"].close.iloc[-1]) == pytest.approx(200.0 * 8.0)
    assert float(market_hkd.symbols["VWRA"].close.iloc[-1]) == pytest.approx(100.0 * 1.25 * 8.0)


def test_fx_spread_fallback_and_provenance(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2021-04-30")
    n = len(dates)
    divs = np.zeros(n)
    divs[15] = 2.0
    provider = _SyntheticProvider(
        {
            "SPY": _make_df(dates, np.full(n, 100.0), dividends=divs),
            "0700.HK": _make_df(dates, np.full(n, 100.0), dividends=divs),
            "USDHKD=X": _make_df(dates, np.full(n, 7.80)),
        }
    )
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    cache_mgr.refresh_equity("SPY", force=True)
    cache_mgr.refresh_equity("0700.HK", force=True)
    # Cache DTB3 so only the FX fallback contributes to the notice message.
    cache_mgr.get_macro("DTB3", offline_only=False)
    # Leave USDHKD=X uncached first to verify offline_only fallback notice.
    m_fb, notice_fb = _align(
        cache_mgr,
        ["0700.HK"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="USD",
    )
    assert notice_fb.message == (
        "Macro series used bundled offline fallback snapshot. "
        "Macro fallback series: DTB3. "
        "FX rates used offline fallback constants for uncached pairs."
    )
    assert float(m_fb.symbols["0700.HK"].close.iloc[-1]) == pytest.approx(100.0 / 7.80)

    # Now cache USDHKD=X and test fx_spread_bps on foreign vs domestic + cash_pool dividend.
    cache_mgr.refresh_equity("USDHKD=X", force=True)
    m_fx, _ = _align(
        cache_mgr,
        ["SPY", "0700.HK"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="USD",
    )
    cfg_spread = _base_config(
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        fx_enabled=True,
        base_currency="USD",
        dividend=DividendConfig(mode="cash_pool", tax_rate=0.0),
        friction=FrictionConfig(commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0, fx_spread_bps=100.0),
    )
    sim_dom = run_simulation(AssetNode(symbol="SPY"), cfg_spread, m_fx)
    sim_for = run_simulation(AssetNode(symbol="0700.HK"), cfg_spread, m_fx)
    assert sim_dom.total_fees_slippage == pytest.approx(0.0)
    dom_div = next(
        e for e in sim_dom.ledger if e.event_type == "DIVIDEND" and e.symbol == "SPY"
    )
    assert dom_div.fee_slippage == 0.0
    for_div = next(
        e for e in sim_for.ledger if e.event_type == "DIVIDEND" and e.symbol == "0700.HK"
    )
    assert for_div.fee_slippage > 0.0
    # Foreign initial buy ($100,000 * 1%) + cash_pool dividend fee > $1,000
    assert sim_for.total_fees_slippage > 1_000.0
    fp_m_fx, _ = compute_market_provenance(m_fx)
    hk_fx_frame = m_fx.symbols["0700.HK"]
    assert hk_fx_frame.fx_rate is not None
    changed_fx = {
        **m_fx.symbols,
        "0700.HK": replace(hk_fx_frame, fx_rate=hk_fx_frame.fx_rate * 1.05),
    }
    assert compute_market_provenance(replace(m_fx, symbols=changed_fx))[0] != fp_m_fx

    # Provenance: USD-only unchanged when fx_enabled=False; sensitive to base_currency / fx_rate changes.
    m_usd_off, _ = _align(
        cache_mgr,
        ["SPY"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=False,
    )
    m_usd_on, _ = _align(
        cache_mgr,
        ["SPY"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="USD",
    )
    assert compute_market_provenance(m_usd_off)[0] == compute_market_provenance(m_usd_on)[0]
    m_hkd_on, _ = _align(
        cache_mgr,
        ["SPY"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="HKD",
    )
    assert compute_market_provenance(m_hkd_on)[0] != compute_market_provenance(m_usd_off)[0]


def test_fx_exposure_report_and_attribution(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2021-05-28")
    n = len(dates)
    # Both assets stay flat in local terms (100); HKD appreciates against USD (USDHKD 8.0 -> 6.4 => fx_rate +25%)
    usdhkd = np.linspace(8.0, 6.4, n)
    provider = _SyntheticProvider(
        {
            "SPY": _make_df(dates, np.full(n, 100.0)),
            "0700.HK": _make_df(dates, np.full(n, 100.0)),
            "USDHKD=X": _make_df(dates, usdhkd),
        }
    )
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    for sym in ("SPY", "0700.HK", "USDHKD=X"):
        cache_mgr.refresh_equity(sym, force=True)

    market, _ = _align(
        cache_mgr,
        ["SPY", "0700.HK"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
        fx_enabled=True,
        base_currency="USD",
    )
    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="SPY"), AssetNode(symbol="0700.HK")],
    )
    cfg = _base_config(
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        fx_enabled=True,
        base_currency="USD",
        rebalance=RebalanceConfig(calendar="monthly", min_trade_threshold=0.0),
    )
    sim = run_simulation(tree, cfg, market)
    report = compute_fx_exposure_report(sim, market)
    assert report.base_currency == "USD"
    assert sum(e.ending_weight for e in report.exposures) == pytest.approx(1.0, abs=1e-6)
    assert sum(e.average_weight for e in report.exposures) == pytest.approx(1.0, abs=1e-6)
    assert report.exposures[0].ending_weight >= report.exposures[-1].ending_weight

    hkd_entry = next(e for e in report.exposures if e.currency == "HKD")
    expected_fx_ret = (1.0 / usdhkd[-1]) / (1.0 / usdhkd[5]) - 1.0
    assert hkd_entry.fx_return_total == pytest.approx(expected_fx_ret, rel=1e-4)
    # Local prices were flat, so local return ~ 0% and total return comes from FX.
    assert report.estimated_fx_contribution > 0.05
    assert report.estimated_local_return == pytest.approx(0.0, abs=0.015)
    assert (1.0 + report.total_return_base) == pytest.approx(
        (1.0 + report.estimated_local_return) * (1.0 + report.estimated_fx_contribution), rel=1e-5
    )


def test_risk_var_three_methods_cov_and_edges(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2022-01-04")
    rng = np.random.default_rng(7)
    r_a = rng.normal(0.0005, 0.015, len(dates))
    r_b = rng.normal(0.0003, 0.010, len(dates))
    p_a = 100.0 * np.cumprod(1.0 + r_a)
    p_b = 100.0 * np.cumprod(1.0 + r_b)
    provider = _SyntheticProvider({"AAA": _make_df(dates, p_a), "BBB": _make_df(dates, p_b)})
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    for sym in ("AAA", "BBB"):
        cache_mgr.refresh_equity(sym, force=True)

    market, _ = _align(
        cache_mgr,
        ["AAA", "BBB"],
        dates[5].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
    )
    tree = WeightNode(
        method="specified",
        weights=[0.6, 0.4],
        children=[AssetNode(symbol="AAA"), AssetNode(symbol="BBB")],
    )
    cfg = _base_config(dates[5].strftime("%Y-%m-%d"), dates[-1].strftime("%Y-%m-%d"))
    sim = run_simulation(tree, cfg, market)

    report_1 = compute_risk_var_report(sim, market, mc_simulations=5_000, seed=123)
    report_2 = compute_risk_var_report(sim, market, mc_simulations=5_000, seed=123)
    assert report_1.monte_carlo == report_2.monte_carlo
    assert report_1.sample_size == len(sim.twr_daily_returns)

    for est in (report_1.historical, report_1.parametric_cov, report_1.monte_carlo):
        for val in (est.var_95, est.cvar_95, est.var_99, est.cvar_99):
            assert math.isfinite(val)
        assert est.cvar_95 <= est.var_95 < 0.0
        assert est.cvar_99 <= est.var_99 < 0.0
        assert est.var_99 <= est.var_95

    # Lagged-weight portfolio return std using total-return adjusted closes
    start = max(int(market.effective_start_idx), 0)
    active_len = len(sim.dates)
    port_ret = np.zeros(active_len - 1, dtype=float)
    for sym in ("AAA", "BBB"):
        prices = np.asarray(
            market.symbols[sym].adj_close.iloc[start : start + active_len], dtype=float
        )
        asset_ret = prices[1:] / prices[:-1] - 1.0
        w_prev = np.asarray(sim.weights_history[sym][: active_len - 1], dtype=float)
        port_ret += w_prev * asset_ret
    expected_cov_vol = float(np.std(port_ret, ddof=1))
    cov_vol, _, _, _ = compute_portfolio_cov_vol(sim, market)
    assert cov_vol == pytest.approx(expected_cov_vol, rel=1e-9)
    assert report_1.cov_vol_daily == pytest.approx(expected_cov_vol, rel=1e-9)

    # Edge cases: empty / 1-bar / flat zero-vol series
    empty_market = MarketFrame(
        dates=pd.DatetimeIndex([]),
        effective_start_idx=0,
        symbols={},
        cpi_index=pd.Series(dtype=float),
        tbill_rate=pd.Series(dtype=float),
    )
    rep_0 = compute_risk_var_report(_empty_sim([], [], []), empty_market)
    rep_1 = compute_risk_var_report(_empty_sim(["2021-01-04"], [100_000.0], [0.0]), empty_market)
    assert rep_0.sample_size == 0 and rep_0.cov_vol_daily == 0.0
    assert rep_1.sample_size == 1 and rep_1.historical.var_95 == 0.0

    flat_dates = pd.bdate_range("2021-01-04", periods=10)
    flat_s = pd.Series(np.full(10, 100.0), index=flat_dates)
    flat_market = MarketFrame(
        dates=flat_dates,
        effective_start_idx=0,
        symbols={"FLAT": SymbolFrame(open=flat_s, close=flat_s, adj_close=flat_s, dividend=flat_s * 0.0)},
        cpi_index=pd.Series(1.0, index=flat_dates),
        tbill_rate=pd.Series(0.0, index=flat_dates),
    )
    flat_sim = _empty_sim(
        [d.strftime("%Y-%m-%d") for d in flat_dates],
        [100_000.0] * 10,
        [0.0] * 10,
    )
    rep_flat = compute_risk_var_report(flat_sim, flat_market)
    assert rep_flat.cov_vol_daily == 0.0
    assert rep_flat.cov_vol_annual == 0.0
    for method_name, est in (
        ("historical", rep_flat.historical),
        ("parametric_cov", rep_flat.parametric_cov),
        ("monte_carlo", rep_flat.monte_carlo),
    ):
        for val in (est.var_95, est.cvar_95, est.var_99, est.cvar_99):
            assert math.isfinite(val)
            bound = 1e-4 if method_name == "monte_carlo" else 1e-15
            assert abs(val) <= bound
        assert est.cvar_95 <= est.var_95
        assert est.cvar_99 <= est.var_99
        assert est.var_99 <= est.var_95


def test_risk_var_cov_uses_adj_close_for_ex_dividend_drop(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", periods=30)
    n = len(dates)
    close = np.full(n, 100.0)
    close[15:] = 90.0
    dividends = np.zeros(n)
    dividends[15] = 10.0
    df = _make_df(dates, close, dividends=dividends)
    df["Adj Close"] = 100.0
    provider = _SyntheticProvider({"DIV": df})
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    cache_mgr.refresh_equity("DIV", force=True)

    market, _ = _align(
        cache_mgr,
        ["DIV"],
        dates[2].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
    )
    cfg = _base_config(dates[2].strftime("%Y-%m-%d"), dates[-1].strftime("%Y-%m-%d"))
    sim = run_simulation(AssetNode(symbol="DIV"), cfg, market)

    cov_vol, _, _, _ = compute_portfolio_cov_vol(sim, market)
    report = compute_risk_var_report(sim, market)
    assert cov_vol == 0.0
    assert report.cov_vol_daily == 0.0
    assert report.cov_vol_annual == 0.0


def test_risk_var_dynamic_switch_to_flat_preserves_risk(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", periods=80)
    n = len(dates)
    returns = np.array([0.03 if i % 2 == 0 else -0.01 for i in range(n - 1)])
    returns[-1] = -0.06
    vol_prices = 100.0 * np.cumprod(1.0 + returns)
    provider = _SyntheticProvider(
        {
            "VOL": _make_df(dates, np.concatenate([[100.0], vol_prices])),
            "DEF": _make_df(dates, np.full(n, 50.0)),
        }
    )
    cache_mgr = ParquetCacheManager(cache_dir=tmp_path / "cache", provider=provider, fred=_offline_fred())
    for sym in ("VOL", "DEF"):
        cache_mgr.refresh_equity(sym, force=True)

    market, _ = _align(
        cache_mgr,
        ["VOL", "DEF"],
        dates[2].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        warmup_days=2,
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="VOL", indicator="price"),
                operator=">",
                right=IndicatorOperand(symbol="VOL", indicator="sma", window=3),
            )
        ],
        then_branch=AssetNode(symbol="VOL"),
        else_branch=AssetNode(symbol="DEF"),
    )
    cfg = _base_config(dates[2].strftime("%Y-%m-%d"), dates[-1].strftime("%Y-%m-%d"))
    sim = run_simulation(tree, cfg, market)
    assert sim.weights_history["VOL"][-2] == pytest.approx(1.0)
    assert sim.weights_history["VOL"][-1] == pytest.approx(0.0)
    assert sim.weights_history["DEF"][-1] == pytest.approx(1.0)

    report = compute_risk_var_report(sim, market, mc_simulations=5_000, seed=7)
    assert report.cov_vol_daily > 0.0
    assert report.historical.cvar_99 < 0.0
    assert report.parametric_cov.cvar_99 < 0.0
    assert report.monte_carlo.cvar_99 < 0.0


def test_api_end_to_end_fx_enabled_hkd(tmp_path: Path) -> None:
    dates = pd.bdate_range("2021-01-04", "2021-08-31")
    rng = np.random.default_rng(11)
    spy_close = 300.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.012, len(dates)))
    provider = _SyntheticProvider(
        {
            "SPY": _make_df(dates, spy_close),
            "USDHKD=X": _make_df(dates, np.linspace(7.75, 7.90, len(dates))),
        }
    )
    app = create_app(data_dir=tmp_path / "app_hkd", provider=provider, fred=_offline_fred(), offline_only=False)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "SPY in HKD", "tree": {"type": "asset", "symbol": "SPY"}}],
            "config": {
                "start_date": "2021-02-01",
                "end_date": "2021-08-31",
                "initial_capital": 100000.0,
                "cash_yield_mode": "zero",
                "inflation_mode": "none",
                "fx_enabled": True,
                "base_currency": "HKD",
            },
        },
    )
    assert resp.status_code == 200
    strat = resp.json()["strategies"][0]
    assert strat["risk_var"] is not None
    assert strat["risk_var"]["sample_size"] > 50
    assert strat["fx_exposure"] is not None
    assert strat["fx_exposure"]["base_currency"] == "HKD"
    assert strat["fx_exposure"]["exposures"][0]["currency"] == "USD"
