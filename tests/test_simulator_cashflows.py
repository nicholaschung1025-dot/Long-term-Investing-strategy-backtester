"""Cashflow tests (Step-up DCA, Drawdown-Boost DCA, FIRE withdrawals) for simulator."""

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


def _make_market(
    close_map: dict[str, list[float]],
    *,
    dates: pd.DatetimeIndex,
    dividend_map: dict[str, list[float]] | None = None,
    cpi_values: list[float] | None = None,
    effective_start_idx: int = 0,
) -> MarketFrame:
    length = len(dates)
    symbols: dict[str, SymbolFrame] = {}
    for symbol, close in close_map.items():
        div = (dividend_map or {}).get(symbol, [0.0] * length)
        adj = [float(close[0])]
        for idx in range(1, length):
            adj.append(adj[-1] * (float(close[idx]) + float(div[idx])) / float(close[idx - 1]))
        symbols[symbol] = SymbolFrame(
            open=pd.Series(close, index=dates, dtype=float),
            close=pd.Series(close, index=dates, dtype=float),
            adj_close=pd.Series(adj, index=dates, dtype=float),
            dividend=pd.Series(div, index=dates, dtype=float),
        )
    cpi = (
        pd.Series(cpi_values, index=dates, dtype=float)
        if cpi_values is not None
        else pd.Series(1.0, index=dates, dtype=float)
    )
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=symbols,
        cpi_index=cpi,
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )


def test_step_up_dca_fixed_pct_and_drawdown_boost_tiers() -> None:
    dates = pd.bdate_range("2024-01-01", "2025-03-31")
    # Build SPY prices with controlled drawdowns:
    # 2024-01..2024-02: 100.0
    # 2024-03..2024-05: 88.0 (-12% drawdown -> +25% boost)
    # 2024-06..2024-08: 78.0 (-22% drawdown -> +50% boost, non-stacking)
    # 2024-09..2025-03: 110.0 (recovers; 2025-01+ hits 1-yr step-up -> $1,050)
    prices: list[float] = []
    for dt in dates:
        ym = (dt.year, dt.month)
        if ym <= (2024, 2):
            prices.append(100.0)
        elif ym <= (2024, 5):
            prices.append(88.0)
        elif ym <= (2024, 8):
            prices.append(78.0)
        else:
            prices.append(110.0)

    market = _make_market({"SPY": prices, "SHY": [100.0] * len(dates)}, dates=dates)
    tiers = [
        DrawdownBoostTier(threshold=-0.10, boost_pct=0.25),
        DrawdownBoostTier(threshold=-0.20, boost_pct=0.50),
    ]

    # Case A: initial_capital=0, portfolio TWR drawdown triggers despite rising NAV
    cfg_port = BacktestConfig(
        start_date="2024-01-01",
        end_date="2025-03-31",
        initial_capital=0.0,
        execution_timing="next_open",
        cash_yield_mode="zero",
        inflation_mode="none",
        friction=ZERO_FRICTION,
        dca=DcaConfig(
            frequency="monthly",
            base_amount=1000.0,
            step_up_mode="fixed_pct",
            step_up_rate=0.05,
            drawdown_boost_target="portfolio",
            drawdown_boost_tiers=tiers,
            dca_on_start_date=True,
        ),
    )
    res = run_simulation(AssetNode(symbol="SPY"), cfg_port, market)
    dca_entries = [e for e in res.ledger if e.event_type == "DCA"]
    # 15 months: 2024-01 through 2025-03
    assert len(dca_entries) == 15
    by_month = {(e.date[:7]): e.gross_amount for e in dca_entries}
    assert by_month["2024-01"] == pytest.approx(1000.0)
    assert by_month["2024-02"] == pytest.approx(1000.0)
    # 2024-03 first trading day evaluates at 2024-02-29 close (still 100.0) -> $1000
    assert by_month["2024-03"] == pytest.approx(1000.0)
    # 2024-04 evaluates at 2024-03 end (88.0 = -12%) -> $1250
    assert by_month["2024-04"] == pytest.approx(1250.0)
    # 2024-07 evaluates at 2024-06 end (78.0 = -22%) -> $1500
    assert by_month["2024-07"] == pytest.approx(1500.0)
    # 2025-01-01 anniversary: 2024-01-01 -> 2025-01-01 is 1 full year -> $1050
    assert by_month["2025-01"] == pytest.approx(1050.0)
    assert any(m.event_type == "DCA_BOOST" for m in res.event_markers)

    # Case B: symbol target monitors SPY even when portfolio holds flat SHY
    cfg_sym = cfg_port.model_copy(
        update={
            "dca": cfg_port.dca.model_copy(
                update={
                    "drawdown_boost_target": "symbol",
                    "drawdown_boost_symbol": "SPY",
                }
            )
        }
    )
    res_sym = run_simulation(AssetNode(symbol="SHY"), cfg_sym, market)
    sym_by_month = {e.date[:7]: e.gross_amount for e in res_sym.ledger if e.event_type == "DCA"}
    assert sym_by_month["2024-04"] == pytest.approx(1250.0)
    assert sym_by_month["2024-07"] == pytest.approx(1500.0)


def test_dca_preserves_strategic_cash_and_sweeps_unallocated_pool() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-02-15")
    vti = [100.0] * len(dates)
    divs = [0.0] * len(dates)
    divs[4] = 1.25  # 80 shares * $1.25 = $100 net dividend into unallocated_cash_pool

    market = _make_market({"VTI": vti}, dates=dates, dividend_map={"VTI": divs})
    tree = WeightNode(
        method="specified",
        weights=[0.8],
        children=[AssetNode(symbol="VTI")],
    )
    cfg = BacktestConfig(
        start_date="2024-01-02",
        end_date="2024-02-15",
        initial_capital=10_000.0,
        execution_timing="next_open",
        cash_yield_mode="zero",
        inflation_mode="none",
        friction=ZERO_FRICTION,
        dividend=DividendConfig(mode="cash_pool", tax_rate=0.0),
        dca=DcaConfig(
            frequency="monthly",
            base_amount=1000.0,
            dca_on_start_date=False,
        ),
    )
    res = run_simulation(tree, cfg, market)

    # Initial: $8,000 VTI (80 sh), $2,000 strategic_cash.
    # Day 4 div: +$100 unallocated_cash_pool.
    # Feb 1 DCA: deployable = $1,000 + $100 = $1,100 -> 80% ($880 = 8.8 sh) VTI, 20% ($220) strategic_cash.
    # Total strategic_cash = $2,220; VTI = 88.8 sh ($8,880); total NAV = $11,100.
    assert res.nav_nominal[-1] == pytest.approx(11_100.0)
    assert res.weights_history["VTI"][-1] == pytest.approx(8_880.0 / 11_100.0)
    assert res.weights_history[CASH_SYMBOL][-1] == pytest.approx(2_220.0 / 11_100.0)


def test_fire_cpi_adjusted_withdrawal_pro_rata_and_depletion() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-08-30")
    vti: list[float] = []
    bnd: list[float] = []
    cpi: list[float] = []
    for dt in dates:
        if dt.month <= 2:
            vti.append(100.0)
            bnd.append(100.0)
            cpi.append(1.0)
        elif dt.month == 3:
            vti.append(100.0)
            bnd.append(100.0)
            cpi.append(1.10)  # +10% CPI jump -> withdrawal becomes $1,100/mo
        else:
            vti.append(10.0)  # 90% crash -> triggers full depletion
            bnd.append(10.0)
            cpi.append(1.10)

    market = _make_market({"VTI": vti, "BND": bnd}, dates=dates, cpi_values=cpi)
    tree = WeightNode(
        method="specified",
        weights=[0.5, 0.5],
        children=[AssetNode(symbol="VTI"), AssetNode(symbol="BND")],
    )
    cfg = BacktestConfig(
        start_date="2024-01-02",
        end_date="2024-08-30",
        initial_capital=12_000.0,
        execution_timing="next_open",
        cash_yield_mode="zero",
        inflation_mode="historical_cpi",
        friction=ZERO_FRICTION,
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="fixed_amount",
            annual_amount=12_000.0,  # $1,000/month annualized
            cpi_adjusted=True,
        ),
    )
    res = run_simulation(tree, cfg, market)
    wd_entries = [e for e in res.ledger if e.event_type == "WITHDRAWAL"]
    feb_wd = math_sum = sum(abs(e.net_cash_impact) for e in wd_entries if e.date.startswith("2024-02"))
    # Month 2 (Feb) withdraws $1,000 ($500 VTI + $500 BND); Month 4 (Apr) evaluates Mar CPI 1.10 -> tries $1,100
    assert feb_wd == pytest.approx(1000.0)
    assert res.depleted_date is not None
    assert res.shortfall_total > 0.0
    assert res.active_until == res.depleted_date
    assert len(res.nav_nominal) == len(dates)
    assert all(v >= 0.0 for v in res.nav_nominal)
    assert res.nav_nominal[-1] == pytest.approx(0.0)

    # Also test percent_of_portfolio annualized / 12
    flat_market = _make_market(
        {"VTI": [100.0] * len(dates), "BND": [100.0] * len(dates)},
        dates=dates,
    )
    pct_cfg = cfg.model_copy(
        update={
            "inflation_mode": "none",
            "withdrawal": WithdrawalConfig(
                frequency="monthly",
                mode="percent_of_portfolio",
                annual_rate=0.12,  # 1% per month
            ),
        }
    )
    res_pct = run_simulation(tree, pct_cfg, flat_market)
    feb_pct_wd = sum(
        abs(e.net_cash_impact)
        for e in res_pct.ledger
        if e.event_type == "WITHDRAWAL" and e.date.startswith("2024-02")
    )
    assert feb_pct_wd == pytest.approx(120.0)


def test_lifecycle_dca_then_withdrawal_dates() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-06-28")
    market = _make_market({"VTI": [100.0] * len(dates)}, dates=dates)
    cfg = BacktestConfig(
        start_date="2024-01-02",
        end_date="2024-06-28",
        initial_capital=1_000.0,
        execution_timing="next_open",
        cash_yield_mode="zero",
        inflation_mode="none",
        friction=ZERO_FRICTION,
        dca=DcaConfig(
            frequency="monthly",
            base_amount=500.0,
            dca_on_start_date=True,
            start_date="2024-01-02",
            end_date="2024-03-31",
        ),
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="fixed_amount",
            annual_amount=2_400.0,  # $200/month
            cpi_adjusted=False,
            start_date="2024-04-01",
            end_date="2024-06-28",
        ),
    )
    res = run_simulation(AssetNode(symbol="VTI"), cfg, market)
    dca_dates = [e.date for e in res.ledger if e.event_type == "DCA"]
    wd_dates = [e.date for e in res.ledger if e.event_type == "WITHDRAWAL"]
    assert len(dca_dates) == 3
    assert all(d <= "2024-03-31" for d in dca_dates)
    assert len(wd_dates) == 3
    assert all(d >= "2024-04-01" for d in wd_dates)
    assert res.total_contributed == pytest.approx(1000.0 + 3 * 500.0)
    assert res.total_withdrawn == pytest.approx(3 * 200.0)
