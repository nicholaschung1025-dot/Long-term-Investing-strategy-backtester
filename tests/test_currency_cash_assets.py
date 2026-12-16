"""Offline tests for currency cash assets (CASH_<CCY>) and FX handling."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.cache import (
    ParquetCacheManager,
    align_market_frame,
    infer_symbol_currency,
    parse_currency_cash_symbol,
)
from backend.data.provider import DataProvider, FredProvider
from backend.engine.ast import (
    AssetNode,
    Condition,
    IfElseNode,
    IndicatorOperand,
    WeightNode,
)
from backend.engine.config import (
    BacktestConfig,
    FrictionConfig,
    RebalanceConfig,
)
from backend.engine.risk import compute_fx_exposure_report
from backend.engine.simulator import run_simulation

START = "2020-01-01"
END = "2021-12-31"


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


def _frame(dates: pd.DatetimeIndex, close: np.ndarray) -> pd.DataFrame:
    close_arr = np.asarray(close, dtype=float)
    idx = pd.DatetimeIndex(dates, name="Date")
    return pd.DataFrame(
        {
            "Open": close_arr,
            "High": close_arr * 1.001,
            "Low": close_arr * 0.999,
            "Close": close_arr,
            "Adj Close": close_arr,
            "Volume": 1_000_000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=idx,
    )


def _make_equity(
    dates: pd.DatetimeIndex,
    start_price: float,
    annual_drift: float,
    osc_amp: float = 0.0,
) -> pd.DataFrame:
    t = np.arange(len(dates), dtype=float)
    trend = start_price * ((1.0 + annual_drift) ** (t / 252.0))
    wave = 1.0 + osc_amp * np.sin(2.0 * np.pi * t / 63.0)
    return _frame(dates, trend * wave)


def _make_fx(
    dates: pd.DatetimeIndex,
    base: float,
    amp: float = 0.05,
    period: float = 63.0,
) -> pd.DataFrame:
    t = np.arange(len(dates), dtype=float)
    close = base * (1.0 + amp * np.sin(2.0 * np.pi * t / period))
    return _frame(dates, close)


def _make_cache(
    tmp_path: Path,
    frames: dict[str, pd.DataFrame],
    cached_symbols: list[str],
) -> ParquetCacheManager:
    cache_mgr = ParquetCacheManager(
        cache_dir=tmp_path / "cache",
        provider=_SyntheticProvider(frames),
        fred=_offline_fred(),
    )
    for symbol in cached_symbols:
        assert cache_mgr.refresh_equity(symbol, force=True) is not None
    return cache_mgr


def _align(
    cache_mgr: ParquetCacheManager,
    symbols: list[str],
    **overrides: object,
) -> tuple[object, object]:
    kwargs: dict[str, object] = {
        "symbols": symbols,
        "start_date": START,
        "end_date": END,
        "warmup_days": 20,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "cache_mgr": cache_mgr,
        "offline_only": True,
    }
    kwargs.update(overrides)
    return align_market_frame(**kwargs)


def _config(**overrides: object) -> BacktestConfig:
    cfg: dict[str, object] = {
        "start_date": START,
        "end_date": END,
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "rebalance": RebalanceConfig(
            calendar="none", signal_eval_frequency="monthly"
        ),
        "friction": FrictionConfig(slippage_bps=0.0),
    }
    cfg.update(overrides)
    return BacktestConfig(**cfg)


def _api_config(**overrides: object) -> dict[str, object]:
    cfg: dict[str, object] = {
        "start_date": START,
        "end_date": END,
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "rebalance": {
            "calendar": "none",
            "signal_eval_frequency": "monthly",
        },
        "friction": {"slippage_bps": 0.0},
    }
    cfg.update(overrides)
    return cfg


def _create_client(
    data_dir: Path, frames: dict[str, pd.DataFrame]
) -> TestClient:
    app = create_app(
        data_dir=data_dir,
        provider=_SyntheticProvider(frames),
        fred=_offline_fred(),
        offline_only=False,
    )
    return TestClient(app)


def test_parse_currency_cash_symbol_and_inference() -> None:
    assert parse_currency_cash_symbol("CASH_JPY") == "JPY"
    assert parse_currency_cash_symbol("CASH_EUR") == "EUR"
    assert parse_currency_cash_symbol("CASH_USD") == "USD"
    assert parse_currency_cash_symbol("CASH_XXX") is None
    assert infer_symbol_currency("CASH_JPY", base_currency="USD") == "JPY"


def test_hold_100pct_cash_jpy_with_fx_disabled(tmp_path: Path) -> None:
    dates = pd.bdate_range(START, END)
    n = len(dates)
    up_end = int(n * 0.55)
    usdjpy_close = np.concatenate(
        [
            np.linspace(100.0, 125.0, up_end),
            np.linspace(125.0, 100.0, n - up_end),
        ]
    )
    usdjpy = _frame(dates, usdjpy_close)
    cache_mgr = _make_cache(tmp_path, {"USDJPY=X": usdjpy}, ["USDJPY=X"])
    market, _ = _align(
        cache_mgr,
        ["CASH_JPY"],
        fx_enabled=False,
        base_currency="USD",
    )
    frame = market.symbols["CASH_JPY"]
    raw_usdjpy = usdjpy["Close"].reindex(market.dates)
    assert frame.currency == "JPY"
    assert frame.fx_rate is not None
    assert np.allclose(frame.close.to_numpy(), (1.0 / raw_usdjpy).to_numpy())
    assert np.isclose(1.0 / raw_usdjpy.iloc[0], 0.01, rtol=1e-2)
    midpoint = int(len(raw_usdjpy) * 0.55) - 1
    assert np.isclose(1.0 / raw_usdjpy.iloc[midpoint], 0.008)

    config = _config(fx_enabled=False, base_currency="USD")
    sim = run_simulation(AssetNode(symbol="CASH_JPY"), config, market)
    sim_dates = pd.DatetimeIndex(sim.dates)
    fx_on_sim_dates = (1.0 / raw_usdjpy).reindex(sim_dates)
    expected_nav = (
        config.initial_capital
        * fx_on_sim_dates.to_numpy()
        / fx_on_sim_dates.iloc[0]
    )
    assert np.allclose(sim.nav_nominal, expected_nav)

    client = _create_client(tmp_path / "api", {"USDJPY=X": usdjpy})
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {
                    "name": "JPY Cash",
                    "tree": {"type": "asset", "symbol": "CASH_JPY"},
                }
            ],
            "config": _api_config(fx_enabled=False, base_currency="USD"),
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["strategies"][0]
    fx_exposure = result["fx_exposure"]
    assert fx_exposure is not None
    by_currency = {
        entry["currency"]: entry for entry in fx_exposure["exposures"]
    }
    assert "JPY" in by_currency
    assert by_currency["JPY"]["ending_weight"] == pytest.approx(
        1.0, abs=1e-6
    )


def test_spy_plus_cash_eur_in_hkd_base_with_fx_spread(tmp_path: Path) -> None:
    dates = pd.bdate_range(START, END)
    spy = _make_equity(dates, 300.0, 0.12, osc_amp=0.05)
    usdhkd = _make_fx(dates, base=7.8, amp=0.06)
    eurusd = _make_fx(dates, base=1.1, amp=0.04)
    cache_mgr = _make_cache(
        tmp_path,
        {"SPY": spy, "USDHKD=X": usdhkd, "EURUSD=X": eurusd},
        ["SPY", "USDHKD=X", "EURUSD=X"],
    )
    market, _ = _align(
        cache_mgr,
        ["SPY", "CASH_EUR"],
        fx_enabled=True,
        base_currency="HKD",
    )
    usdhkd_aligned = usdhkd["Close"].reindex(market.dates)
    eurusd_aligned = eurusd["Close"].reindex(market.dates)
    assert market.symbols["SPY"].fx_rate is not None
    assert np.allclose(
        market.symbols["SPY"].fx_rate.to_numpy(),
        usdhkd_aligned.to_numpy(),
    )
    assert market.symbols["CASH_EUR"].fx_rate is not None
    assert np.allclose(
        market.symbols["CASH_EUR"].fx_rate.to_numpy(),
        (eurusd_aligned * usdhkd_aligned).to_numpy(),
    )

    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="SPY"), AssetNode(symbol="CASH_EUR")],
    )
    config = _config(
        fx_enabled=True,
        base_currency="HKD",
        friction=FrictionConfig(slippage_bps=0.0, fx_spread_bps=50.0),
    )
    sim = run_simulation(tree, config, market)
    assert sim.total_fees_slippage > 0.0
    report = compute_fx_exposure_report(sim, market)
    currencies = {entry.currency for entry in report.exposures}
    assert {"USD", "EUR"}.issubset(currencies)
    assert sum(
        entry.ending_weight for entry in report.exposures
    ) == pytest.approx(1.0, abs=1e-6)


def test_pure_currency_cash_portfolio_zero_equities(tmp_path: Path) -> None:
    dates = pd.bdate_range(START, END)
    usdjpy = _make_fx(dates, base=110.0, amp=0.06)
    eurusd = _make_fx(dates, base=1.1, amp=0.05)
    cache_mgr = _make_cache(
        tmp_path,
        {"USDJPY=X": usdjpy, "EURUSD=X": eurusd},
        ["USDJPY=X", "EURUSD=X"],
    )
    market, _ = _align(
        cache_mgr,
        ["CASH_JPY", "CASH_EUR"],
        fx_enabled=True,
        base_currency="USD",
    )
    assert len(market.dates) > 20
    assert market.dates.is_monotonic_increasing
    assert not market.dates.has_duplicates
    assert set(market.symbols) == {"CASH_JPY", "CASH_EUR"}
    assert market.symbols["CASH_JPY"].currency == "JPY"
    assert market.symbols["CASH_EUR"].currency == "EUR"

    tree = WeightNode(
        method="equal",
        children=[
            AssetNode(symbol="CASH_JPY"),
            AssetNode(symbol="CASH_EUR"),
        ],
    )
    sim = run_simulation(
        tree, _config(fx_enabled=True, base_currency="USD"), market
    )
    assert len(sim.dates) == len(market.dates) - market.effective_start_idx
    nav = np.asarray(sim.nav_nominal, dtype=float)
    assert np.isfinite(nav).all()
    assert nav[0] > 0.0
    assert nav[-1] > 0.0


def test_ifelse_on_cash_jpy_trend(tmp_path: Path) -> None:
    dates = pd.bdate_range(START, END)
    n = len(dates)
    peak = int(n * 0.55)
    usdjpy_close = np.concatenate(
        [
            np.linspace(100.0, 125.0, peak),
            np.linspace(125.0, 85.0, n - peak),
        ]
    )
    usdjpy = _frame(dates, usdjpy_close)
    cache_mgr = _make_cache(tmp_path, {"USDJPY=X": usdjpy}, ["USDJPY=X"])
    market, _ = _align(
        cache_mgr,
        ["CASH_JPY"],
        fx_enabled=True,
        base_currency="USD",
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(
                    symbol="CASH_JPY", indicator="price"
                ),
                operator=">",
                right=IndicatorOperand(
                    symbol="CASH_JPY", indicator="sma", window=20
                ),
            )
        ],
        then_branch=AssetNode(symbol="CASH_JPY"),
        else_branch=AssetNode(symbol="CASH"),
    )
    sim = run_simulation(
        tree, _config(fx_enabled=True, base_currency="USD"), market
    )
    assert max(sim.weights_history["CASH"]) > 0.99
    assert max(sim.weights_history["CASH_JPY"]) > 0.99
    assert sim.weights_history["CASH_JPY"][-1] > 0.99


def test_refresh_endpoint_resolves_currency_cash_tickers(
    tmp_path: Path,
) -> None:
    dates = pd.bdate_range(START, END)
    usdjpy = _make_fx(dates, base=110.0, amp=0.05)
    client = _create_client(tmp_path / "api", {"USDJPY=X": usdjpy})
    response = client.post(
        "/api/v1/data/refresh",
        json={
            "symbols": ["CASH_JPY", "CASH_USD"],
            "include_macro": False,
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "USDJPY=X" in payload["refreshed"]
    assert payload["errors"] == {}


def test_uncached_currency_cash_offline_fallback(tmp_path: Path) -> None:
    cache_mgr = _make_cache(tmp_path, {}, [])
    market, notice = _align(
        cache_mgr,
        ["CASH_JPY"],
        fx_enabled=True,
        base_currency="USD",
        offline_only=True,
    )
    assert (
        "FX rates used offline fallback constants for uncached pairs."
        in notice.message
    )
    frame = market.symbols["CASH_JPY"]
    close = frame.close.to_numpy()
    assert np.isfinite(close).all()
    assert np.allclose(close, close[0])
    assert np.allclose(close, 1.0 / 150.0)
