"""Cashflow tests: step-up/boost DCA, dual-cash isolation, FIRE withdrawals."""

from __future__ import annotations

import pandas as pd
import pytest

from backend.engine.ast import AssetNode, WeightNode
from backend.engine.config import (
    BacktestConfig,
    DcaConfig,
    DividendConfig,
    DrawdownBoostTier,
    FrictionConfig,
    WithdrawalConfig,
)
from backend.engine.indicators import CASH_SYMBOL
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation

ZERO_FRICTION = FrictionConfig(
    commission_flat=0.0, commission_bps=0.0, slippage_bps=0.0
)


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
    dividend_map: dict[str, list[float]] | None = None,
    cpi: pd.Series | float = 1.0,
    effective_start_idx: int = 0,
) -> MarketFrame:
    if dates is None:
        dates = pd.bdate_range(
            "2024-01-01", periods=len(next(iter(close_map.values())))
        )
    length = len(dates)
    symbols: dict[str, SymbolFrame] = {}
    for symbol, close in close_map.items():
        dividend = (dividend_map or {}).get(symbol, [0.0] * length)
        symbols[symbol] = SymbolFrame(
            open=pd.Series(close, index=dates, dtype=float),
            close=pd.Series(close, index=dates, dtype=float),
            adj_close=_adj_close(dates, close, dividend),
            dividend=pd.Series(dividend, index=dates, dtype=float),
        )
    if isinstance(cpi, pd.Series):
        cpi_series = pd.Series(cpi.to_numpy(), index=dates, dtype=float)
    else:
        cpi_series = pd.Series(float(cpi), index=dates, dtype=float)
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=symbols,
        cpi_index=cpi_series,
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )


def make_config(**overrides: object) -> BacktestConfig:
    base: dict[str, object] = {
        "start_date": "2024-01-01",
        "end_date": "2024-12-31",
        "initial_capital": 100_000.0,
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


def _boost_market() -> MarketFrame:
    """VTI rises to 120, then crashes to 78; SPY stays flat at 100."""
    dates = pd.bdate_range("2024-01-01", "2025-02-28")
    jan_start = pd.Timestamp("2024-01-01")
    jan_end = pd.Timestamp("2024-01-31")
    feb_start = pd.Timestamp("2024-02-01")
    feb_end = pd.Timestamp("2024-02-29")
    vti: list[float] = []
    for day in dates:
        if day <= jan_end:
            fraction = (day - jan_start).days / (jan_end - jan_start).days
            vti.append(100.0 + 20.0 * fraction)
        elif day <= feb_end:
            fraction = (day - feb_start).days / (feb_end - feb_start).days
            vti.append(120.0 - 42.0 * fraction)
        else:
            vti.append(78.0)
    return make_market({"VTI": vti, "SPY": [100.0] * len(dates)}, dates=dates)


def _boost_config(target: str) -> BacktestConfig:
    return make_config(
        initial_capital=0.0,
        execution_timing="next_open",
        dca=DcaConfig(
            frequency="monthly",
            base_amount=1_000.0,
            step_up_mode="fixed_pct",
            step_up_rate=0.05,
            drawdown_boost_target=target,
            drawdown_boost_symbol="SPY",
            drawdown_boost_tiers=[
                DrawdownBoostTier(threshold=-0.10, boost_pct=0.25),
                DrawdownBoostTier(threshold=-0.20, boost_pct=0.50),
            ],
            dca_on_start_date=True,
        ),
    )


def test_step_up_dca_fixed_pct_and_drawdown_boost_tiers() -> None:
    market = _boost_market()
    result = run_simulation(buy_and_hold("VTI"), _boost_config("portfolio"), market)

    flows = dict(zip(result.dates, result.external_cashflows))
    assert result.total_contributed == pytest.approx(20_150.0)
    assert sum(result.external_cashflows) == pytest.approx(20_150.0)

    # Step-up starts on the 12-month anniversary (2025-01-01).
    assert flows["2024-01-02"] == pytest.approx(1_000.0)
    assert flows["2024-02-01"] == pytest.approx(1_000.0)
    # Feb 29 TWR drawdown is -35%: only the deepest tier (-20% -> +50%).
    assert flows["2024-03-01"] == pytest.approx(1_500.0)
    assert flows["2024-12-02"] == pytest.approx(1_500.0)
    assert flows["2025-01-01"] == pytest.approx(1_575.0)  # 1000 * 1.05 * 1.5
    assert flows["2025-02-03"] == pytest.approx(1_575.0)

    markers = [m for m in result.event_markers if m.event_type == "DCA_BOOST"]
    assert len(markers) == 12
    assert {marker.label for marker in markers} == {"DCA boost +50%"}
    assert markers[0].date == "2024-03-01"
    assert markers[-1].date == "2025-02-03"

    # The symbol target reads SPY drawdown (flat), so no boost ever fires.
    symbol_result = run_simulation(
        buy_and_hold("VTI"), _boost_config("symbol"), market
    )
    assert symbol_result.total_contributed == pytest.approx(14_100.0)
    assert not [
        marker
        for marker in symbol_result.event_markers
        if marker.event_type == "DCA_BOOST"
    ]

    # A boost symbol outside ``market.symbols`` is ignored, not fatal.
    absent_config = _boost_config("symbol")
    absent_config.dca.drawdown_boost_symbol = "QQQ"
    absent_result = run_simulation(buy_and_hold("VTI"), absent_config, market)
    assert absent_result.total_contributed == pytest.approx(14_100.0)


def test_dca_preserves_strategic_cash_and_sweeps_unallocated_pool() -> None:
    dates = pd.bdate_range("2024-01-01", "2024-02-29")
    vti = [100.0 if day < pd.Timestamp("2024-02-01") else 110.0 for day in dates]
    dividends = [
        0.125 if day == pd.Timestamp("2024-01-15") else 0.0 for day in dates
    ]
    market = make_market(
        {"VTI": vti}, dates=dates, dividend_map={"VTI": dividends}
    )
    config = make_config(
        initial_capital=100_000.0,
        dividend=DividendConfig(tax_rate=0.0, mode="cash_pool"),
        dca=DcaConfig(
            frequency="monthly",
            base_amount=1_000.0,
            dca_on_start_date=False,
        ),
    )
    tree = WeightNode(
        method="specified", weights=[0.8], children=[AssetNode(symbol="VTI")]
    )

    result = run_simulation(tree, config, market)

    # Prior dividend cash ($100) plus the $1,000 contribution are swept: $880
    # into VTI and $220 into strategic cash, on top of the existing $20,000.
    assert result.total_contributed == pytest.approx(101_000.0)
    entries = [
        entry
        for entry in result.ledger
        if entry.event_type == "DCA" and entry.date == "2024-02-01"
    ]
    vti_entry = [entry for entry in entries if entry.symbol == "VTI"][0]
    assert vti_entry.shares_delta == pytest.approx(8.0)
    assert vti_entry.gross_amount == pytest.approx(880.0)
    cash_entries = [
        entry for entry in entries if entry.symbol == CASH_SYMBOL
    ]
    assert sum(entry.gross_amount for entry in cash_entries) == pytest.approx(
        220.0
    )

    index = result.dates.index("2024-02-01")
    assert result.nav_nominal[index] == pytest.approx(109_100.0)
    assert result.weights_history[CASH_SYMBOL][index] == pytest.approx(
        20_220.0 / 109_100.0
    )


def test_fire_cpi_adjusted_withdrawal_pro_rata_and_depletion() -> None:
    dates = pd.bdate_range("2024-01-01", "2024-12-31")
    crash = pd.Timestamp("2024-06-01")
    close = [100.0 if day < crash else 1.0 for day in dates]
    cpi = pd.Series(
        [1.0 if day < crash else 1.1 for day in dates], index=dates, dtype=float
    )
    market = make_market(
        {"VTI": close, "SPY": close}, dates=dates, cpi=cpi
    )
    config = make_config(
        initial_capital=100_000.0,
        inflation_mode="fixed_rate",
        friction=FrictionConfig(
            commission_flat=1.0, commission_bps=0.0, slippage_bps=0.0
        ),
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="fixed_amount",
            annual_amount=40_000.0,
            cpi_adjusted=True,
            start_date="2024-02-01",
        ),
    )
    tree = WeightNode(
        method="specified",
        weights=[0.45, 0.50],
        children=[AssetNode(symbol="VTI"), AssetNode(symbol="SPY")],
    )

    result = run_simulation(tree, config, market)

    flows = dict(zip(result.dates, result.external_cashflows))
    monthly = 40_000.0 / 12.0
    # February is paid entirely from strategic cash (no asset sales yet).
    assert flows["2024-02-01"] == pytest.approx(-monthly)
    feb_symbols = {
        entry.symbol
        for entry in result.ledger
        if entry.event_type == "WITHDRAWAL"
        and entry.date == "2024-02-01"
        and entry.symbol != CASH_SYMBOL
    }
    assert feb_symbols == set()

    # March drains the remaining cash and sells both assets pro-rata.
    march_symbols = {
        entry.symbol
        for entry in result.ledger
        if entry.event_type == "WITHDRAWAL"
        and entry.date == "2024-03-01"
        and entry.symbol != CASH_SYMBOL
    }
    assert march_symbols == {"VTI", "SPY"}
    assert all(
        entry.shares_delta < 0.0
        for entry in result.ledger
        if entry.event_type == "WITHDRAWAL"
        and entry.date == "2024-03-01"
        and entry.symbol != CASH_SYMBOL
    )

    # June is CPI-adjusted (x1.1) and the crash makes the payout short.
    assert -monthly * 1.1 < flows["2024-06-03"] < 0.0
    assert result.depleted_date == "2024-06-03"
    assert result.active_until == result.depleted_date
    assert result.shortfall_total > 20_000.0

    # The simulation keeps running: trailing NAVs are flat zero, never negative.
    assert len(result.dates) == len(dates)
    assert result.nav_nominal[-1] == 0.0
    assert min(result.nav_nominal) >= 0.0
    assert all(
        value == 0.0
        for value in result.nav_nominal[result.dates.index("2024-06-03") :]
    )
    assert result.twr_daily_returns[-1] == 0.0


def test_lifecycle_dca_then_withdrawal_dates() -> None:
    dates = pd.bdate_range("2024-01-01", "2024-12-31")
    market = make_market({"VTI": [100.0] * len(dates)}, dates=dates)
    config = make_config(
        initial_capital=100_000.0,
        dca=DcaConfig(
            frequency="monthly",
            base_amount=1_000.0,
            end_date="2024-06-30",
        ),
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="fixed_amount",
            annual_amount=12_000.0,
            cpi_adjusted=False,
            start_date="2024-07-01",
        ),
    )

    result = run_simulation(buy_and_hold("VTI"), config, market)

    flows = dict(zip(result.dates, result.external_cashflows))
    assert flows["2024-06-03"] == pytest.approx(1_000.0)
    assert flows["2024-07-01"] == pytest.approx(-1_000.0)
    assert all(
        value == 0.0
        for day, value in flows.items()
        if day > "2024-06-03" and value > 0.0
    )
    assert all(value >= 0.0 for day, value in flows.items() if day < "2024-07-01")
    assert result.total_contributed == pytest.approx(106_000.0)
    assert result.total_withdrawn == pytest.approx(6_000.0)
    assert result.nav_nominal[-1] == pytest.approx(100_000.0)
    assert result.depleted_date is None
