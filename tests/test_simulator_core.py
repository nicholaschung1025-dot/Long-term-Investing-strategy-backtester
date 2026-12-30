"""Core simulator accounting tests (TDD for backend.engine.simulator)."""

from __future__ import annotations

import pandas as pd
import pytest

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
    DividendConfig,
    FrictionConfig,
    RebalanceConfig,
)
from backend.engine.indicators import CASH_SYMBOL
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation

ZERO_FRICTION = FrictionConfig(
    commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0
)


def _dates(start: str = "2024-01-01", periods: int = 20) -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=periods)


def _adj_close(
    dates: pd.DatetimeIndex, close: list[float], dividend: list[float]
) -> pd.Series:
    """Total-return index implied by ``close`` and per-share ``dividend``."""
    values = [float(close[0])]
    for index in range(1, len(close)):
        previous = float(close[index - 1])
        values.append(
            values[-1] * (float(close[index]) + float(dividend[index])) / previous
        )
    return pd.Series(values, index=dates, dtype=float)


def make_market(
    close_map: dict[str, list[float]],
    *,
    dates: pd.DatetimeIndex | None = None,
    open_map: dict[str, list[float]] | None = None,
    dividend_map: dict[str, list[float]] | None = None,
    tbill: float = 0.0,
    cpi: float = 1.0,
    effective_start_idx: int = 0,
) -> MarketFrame:
    if dates is None:
        dates = _dates(periods=len(next(iter(close_map.values()))))
    length = len(dates)
    symbols: dict[str, SymbolFrame] = {}
    for symbol, close in close_map.items():
        dividend = (dividend_map or {}).get(symbol, [0.0] * length)
        opens = (open_map or {}).get(symbol, close)
        symbols[symbol] = SymbolFrame(
            open=pd.Series(opens, index=dates, dtype=float),
            close=pd.Series(close, index=dates, dtype=float),
            adj_close=_adj_close(dates, close, dividend),
            dividend=pd.Series(dividend, index=dates, dtype=float),
        )
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=symbols,
        cpi_index=pd.Series(float(cpi), index=dates, dtype=float),
        tbill_rate=pd.Series(float(tbill), index=dates, dtype=float),
    )


def make_config(**overrides: object) -> BacktestConfig:
    base: dict[str, object] = {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "initial_capital": 10_000.0,
        "execution_timing": "same_close",
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": ZERO_FRICTION,
    }
    base.update(overrides)
    return BacktestConfig(**base)


def buy_and_hold(symbol: str) -> WeightNode:
    return WeightNode(
        method="specified", weights=[1.0], children=[AssetNode(symbol=symbol)]
    )


def fifty_fifty(left: str, right: str) -> WeightNode:
    return WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol=left), AssetNode(symbol=right)],
    )


def test_buy_and_hold_drip_parity_with_adj_close() -> None:
    length = 750
    dates = _dates("2020-01-01", length)
    closes: list[float] = []
    dividends: list[float] = []
    price = 100.0
    for index in range(length):
        price *= 1.0 + 0.0004 * ((index % 7) - 3)
        closes.append(price)
        dividends.append(price * 0.004 if index > 0 and index % 63 == 0 else 0.0)

    market = make_market(
        {"A": closes}, dates=dates, dividend_map={"A": dividends}
    )
    config = make_config(
        initial_capital=100_000.0,
        dividend=DividendConfig(tax_rate=0.0, mode="drip", drip_commission_free=True),
    )

    result = run_simulation(buy_and_hold("A"), config, market)

    adj = market.symbols["A"].adj_close
    expected = adj.iloc[-1] / adj.iloc[0] - 1.0
    actual = result.nav_nominal[-1] / result.nav_nominal[0] - 1.0

    assert result.gross_dividends > 0.0
    assert actual == pytest.approx(expected, rel=1e-4)
    assert result.twr_index[-1] - 1.0 == pytest.approx(expected, rel=1e-3)


def test_dividend_withholding_tax_and_cash_pool_tbill_interest() -> None:
    length = 60
    dates = _dates("2024-01-01", length)
    dividends = [0.0] * length
    dividends[10] = 1.0
    market = make_market(
        {"A": [100.0] * length},
        dates=dates,
        dividend_map={"A": dividends},
        tbill=0.04,
    )
    config = make_config(
        initial_capital=1_000.0,
        cash_yield_mode="tbill",
        dividend=DividendConfig(tax_rate=0.2, mode="cash_pool"),
    )

    result = run_simulation(buy_and_hold("A"), config, market)

    assert result.gross_dividends == pytest.approx(10.0)
    assert result.dividend_tax_paid == pytest.approx(2.0)
    assert result.net_dividends == pytest.approx(8.0)

    entries = [e for e in result.ledger if e.event_type == "DIVIDEND"]
    assert len(entries) == 1
    assert entries[0].tax == pytest.approx(2.0)
    assert entries[0].net_cash_impact == pytest.approx(8.0)

    interest = [e for e in result.ledger if e.event_type == "CASH_INTEREST"]
    daily_factor = (1.0 + 0.04) ** (1.0 / 252.0) - 1.0
    expected_interest = 8.0 * ((1.0 + daily_factor) ** (length - 11) - 1.0)
    # Interest only starts once the cash pool holds the net dividend.
    assert len(interest) == length - 1 - 10
    assert sum(e.gross_amount for e in interest) == pytest.approx(expected_interest)
    assert result.nav_nominal[-1] == pytest.approx(1_000.0 + 8.0 + expected_interest)


def test_anti_lookahead_next_open_mutation() -> None:
    length = 6
    dates = _dates("2024-02-01", length)
    b_prices = [100.0] * length
    a_prices = [100.0, 500.0, 500.0, 500.0, 500.0, 500.0]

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
    config = make_config(
        execution_timing="next_open", start_date="2024-02-01"
    )

    baseline = make_market(
        {"A": a_prices, "B": b_prices},
        dates=dates,
        effective_start_idx=1,
    )
    result = run_simulation(tree, config, baseline)
    assert result.weights_history["A"][0] == pytest.approx(0.0)
    assert result.weights_history["B"][0] == pytest.approx(1.0)

    # Mutating everything the simulator could see *on* day 0 must not change
    # the day-0 target, which was evaluated at index ``start - 1``.
    mutated_prices = [100.0, 5_000.0, 500.0, 500.0, 500.0, 500.0]
    mutated = make_market(
        {"A": mutated_prices, "B": b_prices},
        dates=dates,
        effective_start_idx=1,
    )
    mutated_result = run_simulation(tree, config, mutated)
    assert mutated_result.weights_history["A"][0] == pytest.approx(0.0)
    assert mutated_result.nav_nominal[0] == pytest.approx(result.nav_nominal[0])

    # Control: evaluating at an index where A already trades above 150 holds A.
    control = make_market(
        {"A": a_prices, "B": b_prices},
        dates=dates,
        effective_start_idx=2,
    )
    control_result = run_simulation(tree, config, control)
    assert control_result.weights_history["A"][0] == pytest.approx(1.0)


def test_ex_dividend_on_next_open_rebalance_day_follows_single_day_ordering() -> None:
    dates = _dates("2024-01-30", 5)
    a_prices = [100.0, 100.0, 50.0, 50.0, 50.0]
    dividends = [0.0, 0.0, 2.0, 0.0, 0.0]

    market = make_market(
        {"A": a_prices, "B": [100.0] * 5},
        dates=dates,
        dividend_map={"A": dividends},
    )
    config = make_config(
        initial_capital=1_010.0,
        execution_timing="next_open",
        share_granularity="integer",
        rebalance=RebalanceConfig(calendar="monthly", signal_eval_frequency="monthly"),
    )

    result = run_simulation(fifty_fifty("A", "B"), config, market)

    # Jan 31 closes the month, so the rebalance fills at the Feb 1 open where
    # A trades at 50: 7 A / 3 B after integer flooring.
    trades = [
        e
        for e in result.ledger
        if e.event_type == "REBALANCE" and e.date == result.dates[2]
    ]
    by_symbol = {e.symbol: e.shares_delta for e in trades}
    assert by_symbol["A"] == pytest.approx(2.0)
    assert by_symbol["B"] == pytest.approx(-2.0)

    dividend = [e for e in result.ledger if e.event_type == "DIVIDEND"]
    assert len(dividend) == 1
    # Prior-close holding 5 shares * $2; open-bought shares are not entitled.
    assert dividend[0].gross_amount == pytest.approx(10.0)
    assert dividend[0].tax == pytest.approx(0.0)
    # Integer drip cannot buy a share, so the whole net dividend stays pooled.
    assert dividend[0].shares_delta == pytest.approx(0.0)
    assert dividend[0].net_cash_impact == pytest.approx(10.0)

    nav_day = result.nav_nominal[2]
    expected_pool = 110.0 + 10.0
    assert result.weights_history[CASH_SYMBOL][2] == pytest.approx(
        expected_pool / nav_day
    )
    assert nav_day == pytest.approx(expected_pool + 7 * 50.0 + 3 * 100.0)

    fractional = run_simulation(
        fifty_fifty("A", "B"),
        make_config(
            initial_capital=1_010.0,
            execution_timing="next_open",
            share_granularity="fractional",
            rebalance=RebalanceConfig(
                calendar="monthly", signal_eval_frequency="monthly"
            ),
        ),
        market,
    )
    fractional_dividend = [
        e for e in fractional.ledger if e.event_type == "DIVIDEND"
    ][0]
    # Fractional mode: prior-close 5.05 shares * $2, not post-fill 7.575 shares.
    assert fractional_dividend.gross_amount == pytest.approx(5.05 * 2.0)
    assert fractional_dividend.shares_delta == pytest.approx(5.05 * 2.0 / 50.0)


def test_signal_min_trade_threshold_and_daily_drift_band() -> None:
    length = 24
    dates = _dates("2024-02-01", length)
    a_prices = [100.0] * 6 + [120.0] * (length - 6)
    b_prices = [100.0] * length

    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="A", indicator="price"),
                operator=">",
                right=ConstantOperand(value=110.0),
            )
        ],
        then_branch=WeightNode(
            method="specified",
            weights=[0.6, 0.4],
            children=[AssetNode(symbol="A"), AssetNode(symbol="B")],
        ),
        else_branch=fifty_fifty("A", "B"),
    )
    market = make_market({"A": a_prices, "B": b_prices}, dates=dates)

    def signal_run(min_trade_threshold: float):
        return run_simulation(
            tree,
            make_config(
                execution_timing="next_open",
                rebalance=RebalanceConfig(
                    calendar="none",
                    signal_eval_frequency="daily",
                    min_trade_threshold=min_trade_threshold,
                ),
            ),
            market,
        )

    # One-way turnover of 0.10 is below 0.20: the switch must be suppressed.
    blocked = signal_run(0.2)
    assert blocked.event_markers == []
    assert not [e for e in blocked.ledger if e.event_type == "SIGNAL_SWITCH"]

    allowed = signal_run(0.05)
    assert len(allowed.event_markers) == 1
    marker = allowed.event_markers[0]
    assert marker.event_type == "SIGNAL_SWITCH"
    assert marker.date == allowed.dates[6]
    switches = [e for e in allowed.ledger if e.event_type == "SIGNAL_SWITCH"]
    assert switches and all(e.date == allowed.dates[7] for e in switches)
    assert allowed.weights_history["A"][-1] == pytest.approx(0.6, abs=1e-6)

    # Drift band: a 1%/day trend breaks the 2% band, a missing band never trades.
    drift_length = 24
    drift_dates = _dates("2024-02-01", drift_length)
    trend = [100.0 * (1.01**index) for index in range(drift_length)]
    drift_market = make_market(
        {"A": trend, "B": [100.0] * drift_length}, dates=drift_dates
    )

    def drift_run(threshold: float | None):
        return run_simulation(
            fifty_fifty("A", "B"),
            make_config(
                execution_timing="next_open",
                rebalance=RebalanceConfig(
                    calendar="none",
                    drift_threshold=threshold,
                    signal_eval_frequency="monthly",
                    min_trade_threshold=0.005,
                ),
            ),
            drift_market,
        )

    unbanded = drift_run(None)
    assert not [e for e in unbanded.ledger if e.event_type == "REBALANCE"]
    assert unbanded.weights_history["A"][-1] > 0.5

    banded = drift_run(0.02)
    rebalances = [e for e in banded.ledger if e.event_type == "REBALANCE"]
    assert rebalances
    rebuilt = banded.weights_history["A"][len(banded.dates) // 2 :]
    assert min(abs(weight - 0.5) for weight in rebuilt) < 0.015


def test_active_node_intervals_run_length_compressed_and_event_markers() -> None:
    length = 20
    dates = _dates("2024-01-02", length)
    a_prices = [100.0] * 8 + [200.0] * (length - 8)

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
    market = make_market(
        {"A": a_prices, "B": [100.0] * length}, dates=dates
    )
    config = make_config(
        execution_timing="next_open",
        rebalance=RebalanceConfig(
            calendar="none", signal_eval_frequency="daily", min_trade_threshold=0.005
        ),
    )

    result = run_simulation(tree, config, market)

    intervals = result.active_node_intervals
    fill_index = next(
        index
        for index, weight in enumerate(result.weights_history["A"])
        if weight > 0.0
    )
    assert fill_index == 9
    assert len(intervals) == 2
    assert intervals[0].active_node_ids == ["n0", "n0.else"]
    assert intervals[0].start_date == result.dates[0]
    assert intervals[0].end_date == result.dates[fill_index - 1]
    assert intervals[1].active_node_ids == ["n0", "n0.then"]
    assert intervals[1].start_date == result.dates[fill_index]
    assert intervals[1].end_date == result.dates[-1]
    assert all(interval.summary_label for interval in intervals)

    assert len(result.event_markers) == 1
    assert result.event_markers[0].event_type == "SIGNAL_SWITCH"
    assert result.event_markers[0].date == result.dates[8]

    assert result.weights_history["A"][8] == pytest.approx(0.0)
    assert result.weights_history["A"][9] == pytest.approx(1.0)


def test_below_min_trade_threshold_does_not_switch_active_node_intervals() -> None:
    length = 16
    dates = _dates("2024-03-01", length)
    a_prices = [100.0] * 6 + [120.0] * (length - 6)
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="A", indicator="price"),
                operator=">",
                right=ConstantOperand(value=110.0),
            )
        ],
        then_branch=WeightNode(
            method="specified",
            weights=[0.6, 0.4],
            children=[AssetNode(symbol="A"), AssetNode(symbol="B")],
        ),
        else_branch=fifty_fifty("A", "B"),
    )
    market = make_market(
        {"A": a_prices, "B": [100.0] * length}, dates=dates
    )
    result = run_simulation(
        tree,
        make_config(
            execution_timing="next_open",
            rebalance=RebalanceConfig(
                calendar="none",
                signal_eval_frequency="daily",
                min_trade_threshold=0.2,
            ),
        ),
        market,
    )

    assert not [e for e in result.ledger if e.event_type == "SIGNAL_SWITCH"]
    assert len(result.active_node_intervals) == 1
    interval = result.active_node_intervals[0]
    assert "n0.else" in interval.active_node_ids
    assert "n0.then" not in interval.active_node_ids
    assert interval.start_date == result.dates[0]
    assert interval.end_date == result.dates[-1]


def test_end_of_data_next_open_signal_does_not_switch_last_active_interval() -> None:
    length = 10
    dates = _dates("2024-04-01", length)
    a_prices = [100.0] * (length - 1) + [200.0]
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
    market = make_market(
        {"A": a_prices, "B": [100.0] * length}, dates=dates
    )
    result = run_simulation(
        tree,
        make_config(
            execution_timing="next_open",
            rebalance=RebalanceConfig(
                calendar="none",
                signal_eval_frequency="daily",
                min_trade_threshold=0.005,
            ),
        ),
        market,
    )

    signals = [
        e for e in result.ledger if e.event_type == "SIGNAL_SWITCH"
    ]
    assert len(signals) == 1
    assert "no fill" in signals[0].notes
    assert len(result.active_node_intervals) == 1
    interval = result.active_node_intervals[0]
    assert interval.active_node_ids == ["n0", "n0.else"]
    assert interval.end_date == result.dates[-1]
    assert result.weights_history["A"][-1] == pytest.approx(0.0)
