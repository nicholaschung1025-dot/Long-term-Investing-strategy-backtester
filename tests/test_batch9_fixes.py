"""Minimal regression tests for validated bug-fix batches."""

from __future__ import annotations

import threading
import time

import numpy as np
import pandas as pd
import pytest

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.cache import ParquetCacheManager
from backend.data.provider import CsvImportProvider, DataProvider, FredProvider
from backend.engine.ast import (
    AssetNode,
    Condition,
    ConstantOperand,
    IfElseNode,
    IndicatorOperand,
    WeightNode,
)
from backend.engine.config import (
    BacktestConfig,
    DcaConfig,
    DividendConfig,
    DrawdownBoostTier,
    FrictionConfig,
    RebalanceConfig,
    WithdrawalConfig,
)
from backend.engine.indicators import IndicatorCache, compute_indicator
from backend.engine.metrics import _drawdown_stats, compute_monthly_returns
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation
from backend.engine.sweep import SweepAxis, SweepRequest
from backend.storage.db import Database


class _RefreshProvider(DataProvider):
    def __init__(self) -> None:
        self.calls = 0

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        self.calls += 1
        index = pd.bdate_range("2024-01-02", periods=2, name="Date")
        return pd.DataFrame(
            {
                "Open": [100.0, 100.0],
                "High": [100.0, 100.0],
                "Low": [100.0, 100.0],
                "Close": [100.0, 100.0],
                "Adj Close": [100.0, 100.0],
                "Volume": [1000.0, 1000.0],
                "Dividends": [0.0, 0.0],
                "Stock Splits": [0.0, 0.0],
            },
            index=index,
        )


def _simple_market(
    dates: pd.DatetimeIndex,
    close: list[float],
    open_: list[float] | None = None,
    *,
    effective_start_idx: int = 0,
    dividend: list[float] | None = None,
    currency: str = "USD",
) -> MarketFrame:
    close_s = pd.Series(close, index=dates, dtype=float)
    open_s = pd.Series(open_ if open_ is not None else close, index=dates, dtype=float)
    dividend_s = pd.Series(
        dividend if dividend is not None else 0.0, index=dates, dtype=float
    )
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols={
            "A": SymbolFrame(
                open=open_s,
                close=close_s,
                adj_close=close_s,
                dividend=dividend_s,
                currency=currency,
            ),
            "B": SymbolFrame(
                open=pd.Series(100.0, index=dates, dtype=float),
                close=pd.Series(100.0, index=dates, dtype=float),
                adj_close=pd.Series(100.0, index=dates, dtype=float),
                dividend=pd.Series(0.0, index=dates, dtype=float),
            ),
        },
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )


def _simple_config(**overrides: object) -> BacktestConfig:
    base: dict[str, object] = {
        "start_date": "2024-01-31",
        "end_date": "2024-12-31",
        "initial_capital": 1000.0,
        "execution_timing": "next_open",
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": FrictionConfig(commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0),
    }
    base.update(overrides)
    return BacktestConfig(**base)


def test_metrics_drawdown_includes_initial_baseline() -> None:
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-02", periods=3)]
    mdd, peak, trough, recovery, underwater, ulcer = _drawdown_stats(
        pd.Series([-0.10, 0.0, 0.0]), dates
    )
    assert mdd == pytest.approx(-0.10)
    assert peak == dates[0]
    assert trough == dates[0]
    assert recovery is None
    assert underwater == 3
    assert ulcer > 0.0


def test_next_open_evaluates_start_day_close_signal() -> None:
    dates = pd.bdate_range("2024-01-30", periods=4)
    market = _simple_market(
        dates,
        close=[100.0, 200.0, 200.0, 200.0],
        open_=[100.0, 100.0, 200.0, 200.0],
        effective_start_idx=1,
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="A", indicator="price"),
                operator=">",
                right=ConstantOperand(value=150.0),
            )
        ],
        then_branch=AssetNode(symbol="A"),
        else_branch=AssetNode(symbol="B"),
    )
    config = _simple_config(
        rebalance=RebalanceConfig(signal_eval_frequency="daily")
    )
    result = run_simulation(tree, config, market)
    assert result.weights_history["A"][0] == pytest.approx(0.0)
    assert result.weights_history["A"][1] == pytest.approx(1.0)


def test_same_close_dca_portfolio_boost_uses_today_close_drawdown() -> None:
    dates = pd.bdate_range("2024-01-30", periods=4)
    market = _simple_market(dates, close=[100.0, 100.0, 80.0, 80.0])
    tree = WeightNode(
        method="specified", weights=[1.0], children=[AssetNode(symbol="A")]
    )
    config = _simple_config(
        start_date="2024-01-30",
        execution_timing="same_close",
        dca=DcaConfig(
            frequency="monthly",
            base_amount=100.0,
            drawdown_boost_tiers=[DrawdownBoostTier(threshold=-0.10, boost_pct=0.5)],
            dca_on_start_date=False,
        ),
    )
    result = run_simulation(tree, config, market)
    dca_entries = [e for e in result.ledger if e.event_type == "DCA"]
    assert dca_entries
    assert dca_entries[0].gross_amount == pytest.approx(150.0)


def test_start_zero_next_open_defers_initial_target_and_day0_dca() -> None:
    dates = pd.bdate_range("2024-01-02", periods=3)
    market = _simple_market(
        dates,
        close=[200.0, 200.0, 200.0],
        open_=[100.0, 100.0, 100.0],
        effective_start_idx=0,
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="A", indicator="price"),
                operator=">",
                right=ConstantOperand(value=150.0),
            )
        ],
        then_branch=AssetNode(symbol="A"),
        else_branch=AssetNode(symbol="B"),
    )
    config = _simple_config(
        start_date=dates[0].strftime("%Y-%m-%d"),
        dca=DcaConfig(frequency="monthly", base_amount=100.0, dca_on_start_date=True),
    )
    result = run_simulation(tree, config, market)
    assert result.weights_history["A"][0] == pytest.approx(0.0)
    assert [e.date for e in result.ledger if e.event_type == "INIT"] == [
        dates[1].strftime("%Y-%m-%d")
    ]
    assert [e.date for e in result.ledger if e.event_type == "DCA"] == [
        dates[1].strftime("%Y-%m-%d")
    ]
    assert result.weights_history["A"][1] == pytest.approx(1.0)


def test_config_validators_reject_nonfinite_and_reversed_windows() -> None:
    with pytest.raises(ValueError):
        BacktestConfig(
            start_date="2024-01-01", end_date="2024-12-31", fixed_inflation_rate=-2.0
        )
    with pytest.raises(ValueError):
        BacktestConfig(
            start_date="2024-12-31", end_date="2024-01-01"
        )
    with pytest.raises(ValueError):
        DcaConfig(step_up_rate=float("nan"))
    with pytest.raises(ValueError):
        DcaConfig(start_date="2024-02-01", end_date="2024-01-01")
    with pytest.raises(ValueError):
        WithdrawalConfig(annual_amount=float("inf"))


def test_weekly_anchored_drawdown_and_vwap_are_neutral_before_first_weekly_bar() -> None:
    dates = pd.bdate_range("2024-01-01", periods=20)
    prices = pd.Series(range(100, 120), index=dates, dtype=float)
    eff = 2  # Wednesday
    for indicator in ("drawdown", "vwap"):
        series = compute_indicator(
            prices, indicator, None, effective_start_idx=eff, timeframe="weekly"
        )
        assert pd.notna(series.iloc[eff])
        cache = IndicatorCache({"SPY": prices}, effective_start_idx=eff)
        assert cache.get_value("SPY", indicator, None, eff, "weekly") == pytest.approx(
            float(series.iloc[eff])
        )


def test_sweep_rejects_market_alignment_config_paths() -> None:
    for path in (
        "inflation_mode",
        "symbol_currencies",
        "symbol_currencies[SPY]",
        "symbol_currencies.SPY",
        "base_currency",
    ):
        with pytest.raises(ValueError):
            SweepRequest(
                axes=[
                    SweepAxis(
                        target="config",
                        path=path,
                        label="market",
                        values=["USD"],
                    )
                ]
            )


def test_comparison_set_rejects_invalid_benchmarks_and_csrf_origin(tmp_path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app, raise_server_exceptions=False)
    bad_set = client.post(
        "/api/v1/comparison-sets",
        json={
            "name": "bad",
            "strategy_ids": ["classic-60-40"],
            "benchmarks": [{"foo": "bar"}],
            "shared_config": {"start_date": "2020-01-01", "end_date": "2020-12-31"},
        },
    )
    assert bad_set.status_code == 422
    csrf = client.post(
        "/api/v1/data/import-csv",
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        data={"symbol": "SPY"},
        files={"file": ("spy.csv", b"Date,Close\n2024-01-02,100\n", "text/csv")},
    )
    assert csrf.status_code == 403
    too_many = client.post(
        "/api/v1/data/refresh",
        json={"symbols": [f"S{i}" for i in range(101)]},
    )
    assert too_many.status_code == 422


def test_monthly_returns_use_twr_when_supplied() -> None:
    dates = pd.DatetimeIndex(["2024-01-02", "2024-01-31", "2024-02-29"])
    nav = pd.Series([90.0, 90.0, 90.0])
    twr = pd.Series([-0.10, 0.0, 0.0])
    entries = compute_monthly_returns(dates, nav, twr_returns=twr)
    assert [(e.year, e.month) for e in entries] == [(2024, 1), (2024, 2)]
    assert entries[0].return_pct == pytest.approx(-10.0)
    assert entries[1].return_pct == pytest.approx(0.0)


def test_same_close_start_day_init_shares_do_not_receive_same_day_dividend() -> None:
    dates = pd.bdate_range("2024-01-02", periods=3)
    market = _simple_market(dates, close=[100.0, 100.0, 100.0], dividend=[5.0, 5.0, 0.0])
    tree = WeightNode(
        method="specified", weights=[1.0], children=[AssetNode(symbol="A")]
    )
    config = _simple_config(
        start_date="2024-01-02",
        execution_timing="same_close",
        initial_capital=1000.0,
    )
    result = run_simulation(tree, config, market)
    dividends = [e for e in result.ledger if e.event_type == "DIVIDEND"]
    assert [e.date for e in dividends] == [dates[1].strftime("%Y-%m-%d")]
    assert dividends[0].gross_amount == pytest.approx(50.0)


@pytest.mark.parametrize("mode", ["drip", "cash_pool"])
def test_dividend_fee_counted_once_in_total_fees(mode: str) -> None:
    dates = pd.bdate_range("2024-01-02", periods=3)
    market = _simple_market(
        dates,
        close=[100.0, 100.0, 100.0],
        dividend=[0.0, 5.0, 0.0],
        currency="EUR",
    )
    tree = WeightNode(
        method="specified", weights=[1.0], children=[AssetNode(symbol="A")]
    )
    config = _simple_config(
        start_date="2024-01-02",
        execution_timing="same_close",
        initial_capital=1000.0,
        fx_enabled=True,
        base_currency="USD",
        friction=FrictionConfig(
            commission_flat=0.0,
            commission_bps=0.0,
            slippage_bps=0.0,
            fx_spread_bps=200.0,
        ),
        dividend=DividendConfig(
            tax_rate=0.0,
            mode=mode,
            drip_commission_free=True,
        ),
    )
    result = run_simulation(tree, config, market)
    dividend = next(e for e in result.ledger if e.event_type == "DIVIDEND")
    assert dividend.fee_slippage > 0.0
    assert result.total_fees_slippage == pytest.approx(
        sum(e.fee_slippage for e in result.ledger)
    )


@pytest.mark.parametrize("bad", [np.nan, np.inf])
@pytest.mark.parametrize("timeframe", ["daily", "weekly"])
def test_vwap_prior_bar_rejects_nonfinite_price(bad: float, timeframe: str) -> None:
    dates = pd.bdate_range("2024-01-02", periods=3)
    prices = pd.Series([bad, 100.0, 90.0], index=dates, dtype=float)
    cache = IndicatorCache({"SPY": prices}, effective_start_idx=1)
    with pytest.raises(ValueError):
        cache.get_value("SPY", "vwap", None, 0, timeframe)


@pytest.mark.parametrize(
    ("column", "value"),
    [("Open", "inf"), ("Volume", "-inf"), ("Dividends", "inf")],
)
def test_csv_rejects_nonfinite_optional_numeric(column: str, value: str) -> None:
    with pytest.raises(ValueError, match="non-numeric"):
        CsvImportProvider().parse_csv(
            f"Date,Close,{column}\n2024-01-02,100,{value}\n"
        )


def test_csrf_origin_requires_matching_scheme_host_and_port(tmp_path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(
        app, base_url="https://app.example:8443", raise_server_exceptions=False
    )
    for origin in (
        "http://app.example:8443",
        "https://app.example:9443",
        "https://app.example",
        "https://app.example:bad",
    ):
        response = client.post(
            "/api/v1/data/refresh", json={}, headers={"Origin": origin}
        )
        assert response.status_code == 403
    allowed = client.post(
        "/api/v1/data/refresh",
        json={},
        headers={"Origin": "https://app.example:8443"},
    )
    assert allowed.status_code != 403


def test_refresh_equity_rechecks_csv_override_under_symbol_lock(tmp_path) -> None:
    provider = _RefreshProvider()
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    manager = ParquetCacheManager(
        cache_dir=tmp_path / "cache",
        provider=provider,
        fred=FredProvider(),
        meta_reader=db.get_cache_meta,
        meta_writer=db.upsert_cache_meta,
    )
    assert manager.refresh_equity("SPY", force=True) is not None
    assert provider.calls == 1

    result: dict[str, object] = {}
    lock = manager._symbol_lock("SPY")
    lock.acquire()

    def worker() -> None:
        result["meta"] = manager.refresh_equity("SPY", force=True)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        time.sleep(0.1)
        seeded = db.get_cache_meta("SPY")
        assert seeded is not None
        db.upsert_cache_meta(seeded.model_copy(update={"source": "csv"}))
    finally:
        lock.release()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert result["meta"] is None
    assert provider.calls == 1
