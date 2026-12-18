"""Regression tests for follow-up audit fixes."""

from __future__ import annotations

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.engine.ast import (
    AssetNode,
    Condition,
    ConstantOperand,
    IfElseNode,
    IndicatorOperand,
    WeightNode,
    validate_strategy_tree,
)
from backend.engine.config import BacktestConfig, FrictionConfig, RebalanceConfig
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation


def _market(
    dates: pd.DatetimeIndex,
    closes: dict[str, object],
) -> MarketFrame:
    symbols: dict[str, SymbolFrame] = {}
    zero = pd.Series(0.0, index=dates, dtype=float)
    for symbol, values in closes.items():
        close = pd.Series(values, index=dates, dtype=float)
        symbols[symbol] = SymbolFrame(
            open=close,
            close=close,
            adj_close=close,
            dividend=zero,
        )
    return MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols=symbols,
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )


def _config(
    start_date: str,
    end_date: str,
    **overrides: object,
) -> BacktestConfig:
    base: dict[str, object] = {
        "start_date": start_date,
        "end_date": end_date,
        "initial_capital": 100.0,
        "execution_timing": "same_close",
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": FrictionConfig(slippage_bps=0.0),
        "rebalance": RebalanceConfig(calendar="none"),
    }
    base.update(overrides)
    return BacktestConfig(**base)


@pytest.mark.parametrize("indicator", ["price", "obv"])
def test_weekly_price_and_obv_require_completed_week_warmup(indicator: str) -> None:
    dates = pd.bdate_range("2024-01-01", periods=10)
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(
                    symbol="A", indicator=indicator, timeframe="weekly"
                ),
                operator=">",
                right=ConstantOperand(value=-1.0),
            )
        ],
        then_branch=AssetNode(symbol="A"),
        else_branch=AssetNode(symbol="B"),
    )

    validation = validate_strategy_tree(tree)
    assert validation.max_warmup_days >= 5

    market = _market(dates, {"A": range(100, 110), "B": [100.0] * 10})
    market.effective_start_idx = validation.max_warmup_days
    config = _config(
        dates[validation.max_warmup_days].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
    )
    result = run_simulation(validation.tree, config, market)
    assert len(result.dates) == len(dates) - validation.max_warmup_days


def test_all_cash_strategy_api_succeeds(tmp_path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app)
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": "All Cash", "tree": {"type": "asset", "symbol": "CASH"}}
            ],
            "config": {
                "start_date": "2024-01-02",
                "end_date": "2024-03-29",
                "initial_capital": 1000.0,
                "cash_yield_mode": "zero",
                "inflation_mode": "none",
            },
        },
    )
    assert response.status_code == 200, response.text
    simulation = response.json()["strategies"][0]["simulation"]
    assert simulation["nav_nominal"][0] == pytest.approx(1000.0)
    assert all(value == pytest.approx(1000.0) for value in simulation["nav_nominal"])


def test_rebalance_scales_buys_proportionally_when_fees_exceed_cash() -> None:
    dates = pd.bdate_range("2024-01-02", periods=2)
    market = _market(dates, {"AAA": [100.0] * 2, "BBB": [100.0] * 2})
    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="AAA"), AssetNode(symbol="BBB")],
    )
    config = _config(
        dates[0].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        initial_capital=100.0,
        friction=FrictionConfig(
            commission_flat=10.0,
            slippage_bps=0.0,
            commission_bps=0.0,
        ),
    )
    result = run_simulation(tree, config, market)
    assert result.total_fees_slippage == pytest.approx(20.0)
    assert result.nav_nominal[0] == pytest.approx(80.0)
    assert result.weights_history["AAA"][0] == pytest.approx(0.5)
    assert result.weights_history["BBB"][0] == pytest.approx(0.5)


def test_integer_withdrawal_liquidates_holdings_pro_rata() -> None:
    dates = pd.bdate_range("2024-01-01", "2024-03-31")
    market = _market(dates, {"AAA": [100.0] * len(dates), "BBB": [100.0] * len(dates)})
    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="AAA"), AssetNode(symbol="BBB")],
    )
    config = _config(
        dates[0].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        initial_capital=20000.0,
        share_granularity="integer",
        withdrawal={
            "frequency": "monthly",
            "mode": "fixed_amount",
            "annual_amount": 12000.0,
            "cpi_adjusted": False,
            "start_date": "2024-02-01",
        },
    )
    result = run_simulation(tree, config, market)
    sales = [
        entry
        for entry in result.ledger
        if entry.event_type == "WITHDRAWAL" and entry.date == "2024-02-01"
    ]
    assert {entry.symbol for entry in sales} == {"AAA", "BBB"}
    assert all(entry.shares_delta == pytest.approx(-5.0) for entry in sales)


def test_same_close_calendar_does_not_rebalance_on_mid_period_last_bar() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-02-15")
    a = [100.0 * (1.0 + 0.002 * i) for i in range(len(dates))]
    market = _market(dates, {"A": a, "B": [100.0] * len(dates)})
    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="A"), AssetNode(symbol="B")],
    )
    config = _config(
        dates[0].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        initial_capital=1000.0,
        rebalance=RebalanceConfig(
            calendar="quarterly", signal_eval_frequency="monthly"
        ),
    )
    result = run_simulation(tree, config, market)
    assert not [e for e in result.ledger if e.event_type == "REBALANCE"]


def test_same_close_monthly_signal_does_not_fire_on_mid_month_last_bar() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-02-15")
    a = [100.0] * len(dates)
    a[-1] = 200.0
    market = _market(dates, {"A": a, "B": [100.0] * len(dates)})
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
    config = _config(
        dates[0].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        initial_capital=1000.0,
        rebalance=RebalanceConfig(
            calendar="none", signal_eval_frequency="monthly"
        ),
    )
    result = run_simulation(tree, config, market)
    assert all(weight == 0.0 for weight in result.weights_history["A"])
    assert not [e for e in result.ledger if e.event_type == "SIGNAL_SWITCH"]


def test_same_close_monthly_signal_still_fires_on_month_end_last_bar() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-02-29")
    a = [100.0] * len(dates)
    a[-1] = 200.0
    market = _market(dates, {"A": a, "B": [100.0] * len(dates)})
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
    config = _config(
        dates[0].strftime("%Y-%m-%d"),
        dates[-1].strftime("%Y-%m-%d"),
        initial_capital=1000.0,
        rebalance=RebalanceConfig(
            calendar="none", signal_eval_frequency="monthly"
        ),
    )
    result = run_simulation(tree, config, market)
    assert result.weights_history["A"][-1] == pytest.approx(1.0)
