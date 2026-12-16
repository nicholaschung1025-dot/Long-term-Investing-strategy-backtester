"""TDD coverage for backend.engine.metrics and backend.engine.analytics."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from backend.engine.analytics import (
    CalendarYearRow,
    RollingWindowStats,
    compute_calendar_matrix,
    compute_crisis_breakdown,
    compute_rolling_returns,
)
from backend.engine.metrics import (
    MetricsSummary,
    compute_metrics,
    compute_xirr,
)
from backend.engine.simulator import MarketFrame, SimulationResult

TRADING_DAYS = 252.0


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_market(
    dates: pd.DatetimeIndex,
    cpi: np.ndarray | None = None,
    tbill: float = 0.0,
) -> MarketFrame:
    cpi_values = np.ones(len(dates)) if cpi is None else np.asarray(cpi, dtype=float)
    return MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={},
        cpi_index=pd.Series(cpi_values, index=dates, dtype=float),
        tbill_rate=pd.Series(float(tbill), index=dates, dtype=float),
    )


def make_result(
    dates: pd.DatetimeIndex,
    returns: np.ndarray,
    nav: np.ndarray,
    *,
    external: list[float] | None = None,
    total_contributed: float = 0.0,
    total_withdrawn: float = 0.0,
    nav_real: np.ndarray | None = None,
    depleted_date: str | None = None,
    active_until: str | None = None,
) -> SimulationResult:
    length = len(dates)
    returns = np.asarray(returns, dtype=float)
    nav = np.asarray(nav, dtype=float)
    twr_index = np.cumprod(1.0 + returns)
    return SimulationResult(
        dates=[day.strftime("%Y-%m-%d") for day in dates],
        nav_nominal=[float(value) for value in nav],
        nav_real=[float(value) for value in (nav if nav_real is None else nav_real)],
        twr_daily_returns=[float(value) for value in returns],
        twr_index=[float(value) for value in twr_index],
        external_cashflows=list(external) if external is not None else [0.0] * length,
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=float(total_contributed),
        total_withdrawn=float(total_withdrawn),
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
        depleted_date=depleted_date,
        shortfall_total=0.0,
        active_until=active_until
        if active_until is not None
        else (depleted_date or dates[-1].strftime("%Y-%m-%d")),
    )


def build_dca_result(
    dates: pd.DatetimeIndex,
    returns: np.ndarray,
    contributions: dict[int, float],
    *,
    initial: float = 1_000.0,
) -> SimulationResult:
    n = len(dates)
    external = [0.0] * n
    nav = np.zeros(n)
    value = initial
    for index in range(n):
        cashflow = float(contributions.get(index, 0.0))
        external[index] = cashflow
        value = value * (1.0 + returns[index]) + cashflow
        nav[index] = value
    return make_result(
        dates,
        returns,
        nav,
        external=external,
        total_contributed=initial + sum(contributions.values()),
    )


# ---------------------------------------------------------------------------
# 1. TWR vs XIRR separation + brent fallback
# ---------------------------------------------------------------------------


def test_twr_vs_xirr_separation_and_brent_fallback() -> None:
    dates = pd.bdate_range("2010-01-04", periods=2520)
    calendar_years = (dates[-1] - dates[0]).days / 365.25
    daily = 1.10 ** (calendar_years / (len(dates) - 1)) - 1.0
    phase = np.sin(2.0 * math.pi * np.arange(len(dates)) / 40.0)
    returns = daily + 0.01 * phase
    returns[0] = 0.0

    # Same contribution dates, same total invested: only the *concentration*
    # between cycle troughs (200) and peaks (50) differs.
    contribution_days = list(range(10, len(dates) - 1, 20))
    low_weights = {
        day: (200.0 if ((day - 10) // 20) % 2 == 1 else 50.0)
        for day in contribution_days
    }
    high_weights = {
        day: (200.0 if ((day - 10) // 20) % 2 == 0 else 50.0)
        for day in contribution_days
    }
    market = make_market(dates)

    buy_low = compute_metrics(build_dca_result(dates, returns, low_weights), market)
    buy_high = compute_metrics(build_dca_result(dates, returns, high_weights), market)

    # TWR is cashflow-timing agnostic: both geometries see the same strategy.
    assert buy_low.twr_cagr_nominal == pytest.approx(
        buy_high.twr_cagr_nominal, rel=1e-9
    )
    assert buy_low.twr_total_nominal == pytest.approx(
        buy_high.twr_total_nominal, rel=1e-9
    )
    assert buy_low.twr_cagr_nominal == pytest.approx(0.10, abs=0.01)

    # XIRR is money-weighted and must reflect contribution timing.
    assert buy_low.xirr_nominal is not None
    assert buy_high.xirr_nominal is not None
    assert buy_low.xirr_nominal > buy_high.xirr_nominal

    # Invalid cashflow shapes must fall back to None, not raise.
    assert compute_xirr([]) is None
    assert compute_xirr([(dates[0], -100.0)]) is None
    assert compute_xirr([(dates[0], -100.0), (dates[1], -50.0)]) is None
    assert compute_xirr([(dates[0], 100.0), (dates[1], 50.0)]) is None


# ---------------------------------------------------------------------------
# 2. Fisher equation under fixed inflation
# ---------------------------------------------------------------------------


def test_fisher_equation_real_cagr_under_fixed_inflation() -> None:
    inflation = 0.025
    dates = pd.bdate_range("2010-01-04", periods=2520)
    calendar_years = (dates[-1] - dates[0]).days / 365.25
    daily = 1.10 ** (calendar_years / (len(dates) - 1)) - 1.0
    returns = np.full(len(dates), daily)
    returns[0] = 0.0

    cpi = (1.0 + inflation) ** (
        (dates - dates[0]).days.to_numpy(dtype=float) / 365.25
    )
    nav = 100_000.0 * np.cumprod(1.0 + returns)
    result = make_result(
        dates,
        returns,
        nav,
        total_contributed=100_000.0,
        nav_real=nav / cpi,
    )

    metrics = compute_metrics(result, make_market(dates, cpi=cpi))

    assert metrics.twr_cagr_nominal == pytest.approx(0.10, abs=0.002)
    fisher = (1.0 + metrics.twr_cagr_nominal) / (1.0 + inflation) - 1.0
    assert fisher == pytest.approx(metrics.twr_cagr_real, abs=1e-4)
    assert metrics.twr_total_real == pytest.approx(
        (1.0 + metrics.twr_total_nominal) / (cpi[-1] / cpi[0]) - 1.0,
        abs=1e-9,
    )


# ---------------------------------------------------------------------------
# 3. Zero initial capital + mid-run depletion truncates the active window
# ---------------------------------------------------------------------------


def test_depleted_and_zero_initial_capital_truncation() -> None:
    dates = pd.bdate_range("2015-01-05", periods=400)
    returns = np.zeros(len(dates))
    returns[51:200] = 0.0012 * np.sin(np.arange(149) * 0.7) + 0.0004
    returns[200:] = 0.08  # poison: must never leak into the active window

    first_invest_idx = 50
    depleted_idx = 200
    nav = np.zeros(len(dates))
    external = [0.0] * len(dates)

    value = 0.0
    external[first_invest_idx] = 10_000.0
    value = 10_000.0
    nav[first_invest_idx] = value
    for index in range(first_invest_idx + 1, depleted_idx):
        value *= 1.0 + returns[index]
        nav[index] = value

    withdrawal = value
    external[depleted_idx] = -withdrawal
    nav[depleted_idx:] = 0.0
    depleted_date = dates[depleted_idx].strftime("%Y-%m-%d")

    result = make_result(
        dates,
        returns,
        nav,
        external=external,
        total_contributed=10_000.0,
        total_withdrawn=withdrawal,
        depleted_date=depleted_date,
    )

    metrics: MetricsSummary = compute_metrics(result, make_market(dates))

    active_returns = returns[first_invest_idx : depleted_idx + 1]
    expected_vol = float(np.std(active_returns, ddof=1) * math.sqrt(TRADING_DAYS))
    expected_sharpe = float(
        np.mean(active_returns)
        / np.std(active_returns, ddof=1)
        * math.sqrt(TRADING_DAYS)
    )
    full_vol = float(np.std(returns, ddof=1) * math.sqrt(TRADING_DAYS))

    assert metrics.depleted_date == depleted_date
    assert metrics.active_until == depleted_date
    assert metrics.ending_value_nominal == 0.0
    assert metrics.annualized_volatility == pytest.approx(expected_vol)
    assert metrics.annualized_volatility != pytest.approx(full_vol)
    assert metrics.sharpe_ratio == pytest.approx(expected_sharpe)
    assert metrics.xirr_nominal is not None

    rolling = compute_rolling_returns(
        pd.Series(returns, index=dates),
        dates,
        active_until=depleted_date,
    )
    assert all(
        rolling[label] == "insufficient_history"
        for label in ("1Y", "3Y", "5Y", "10Y")
    )


# ---------------------------------------------------------------------------
# 4. Rolling windows, calendar matrix and crisis filtering
# ---------------------------------------------------------------------------


def test_rolling_windows_calendar_matrix_and_crisis_filter() -> None:
    dates = pd.bdate_range("2020-01-01", periods=504)
    returns = np.full(len(dates), 0.0003)
    returns[0] = 0.0
    series = pd.Series(returns, index=dates)

    rolling = compute_rolling_returns(series, dates)
    assert isinstance(rolling["1Y"], RollingWindowStats)
    assert rolling["1Y"].window_years == 1
    for label in ("3Y", "5Y", "10Y"):
        assert rolling[label] == "insufficient_history"

    benchmark = pd.Series(np.zeros(len(dates)), index=dates)
    with_bench = compute_rolling_returns(series, dates, benchmark_twr_daily=benchmark)
    assert isinstance(with_bench["1Y"], RollingWindowStats)
    assert with_bench["1Y"].beating_benchmark_pct is not None

    matrix = compute_calendar_matrix(series, dates)
    assert all(isinstance(row, CalendarYearRow) for row in matrix)
    assert [row.year for row in matrix] == [2020, 2021]
    assert all(set(row.months) == set(range(1, 13)) for row in matrix)

    crisis_dates = pd.bdate_range("2007-01-01", "2023-12-31")
    crisis_returns = 0.0002 + 0.002 * np.sin(np.arange(len(crisis_dates)) * 0.05)
    crisis_returns[0] = 0.0
    crisis_series = pd.Series(crisis_returns, index=crisis_dates)

    crises = compute_crisis_breakdown(
        crisis_series,
        crisis_dates,
        benchmark_twr_daily=pd.Series(np.zeros(len(crisis_dates)), index=crisis_dates),
    )
    names = [row.name for row in crises]
    assert "2000 Dot-Com Crash" not in names
    assert "2008 Global Financial Crisis" in names
    assert "2020 COVID-19 Crash" in names
    assert "2022 Inflation & Rate Bear" in names

    gfc = next(row for row in crises if row.name == "2008 Global Financial Crisis")
    assert gfc.start_date == "2007-10-09"
    assert gfc.end_date == "2009-03-09"
    assert gfc.overlap_start == "2007-10-09"
    assert gfc.overlap_end == "2009-03-09"
    assert gfc.benchmark_return == pytest.approx(0.0)
    assert gfc.excess_return == pytest.approx(gfc.total_return)
    assert gfc.recovery_days is None or gfc.recovery_days >= 0


# ---------------------------------------------------------------------------
# 5. Daily P/L variance excludes external cashflows
# ---------------------------------------------------------------------------


def test_daily_pnl_variance_excludes_external_cashflows() -> None:
    dates = pd.bdate_range("2022-01-03", periods=5)
    market = make_market(dates)

    # Zero market return with external DCA cashflows must still have 0 P/L variance
    flat_dca = build_dca_result(
        dates,
        np.zeros(5),
        {1: 500.0, 3: 1_000.0},
        initial=10_000.0,
    )
    flat_metrics = compute_metrics(flat_dca, market, initial_capital=10_000.0)
    assert flat_metrics.daily_pnl_variance == pytest.approx(0.0, abs=1e-12)
    assert flat_metrics.daily_pnl_std == pytest.approx(0.0, abs=1e-12)

    # Varying daily P/L with DCA cashflows and withdrawals
    nav = np.array([10_100.0, 10_400.0, 10_350.0, 10_800.0, 10_700.0])
    external = [0.0, 500.0, 0.0, 200.0, -300.0]
    expected_pnl = np.array([100.0, -200.0, -50.0, 250.0, 200.0])
    varying = make_result(
        dates,
        np.zeros(5),
        nav,
        external=external,
        total_contributed=10_700.0,
        total_withdrawn=300.0,
    )
    metrics = compute_metrics(varying, market, initial_capital=10_000.0)
    assert metrics.daily_pnl_variance == pytest.approx(float(np.var(expected_pnl, ddof=1)), rel=1e-9)
    assert metrics.daily_pnl_std == pytest.approx(float(np.std(expected_pnl, ddof=1)), rel=1e-9)


def test_return_variance_cvar95_and_skewness() -> None:
    dates = pd.bdate_range("2022-01-03", periods=40)
    market = make_market(dates)
    rng = np.random.default_rng(7)
    returns = rng.normal(0.0005, 0.01, size=40)
    returns[0] = -0.06  # left-tail shock
    returns[1] = -0.04
    nav = 10_000.0 * np.cumprod(1.0 + returns)
    sim = make_result(dates, returns, nav, total_contributed=10_000.0)
    metrics = compute_metrics(sim, market, initial_capital=10_000.0)

    expected_var = float(np.var(returns, ddof=1))
    sorted_r = np.sort(returns)
    tail_k = max(1, int(math.floor(len(returns) * 0.05)))
    expected_cvar = float(np.mean(sorted_r[:tail_k]))
    n = len(returns)
    std = float(np.std(returns, ddof=1))
    expected_skew = float((n / ((n - 1) * (n - 2))) * np.sum(((returns - np.mean(returns)) / std) ** 3))

    assert metrics.daily_return_variance == pytest.approx(expected_var, rel=1e-9)
    assert metrics.cvar_95 == pytest.approx(expected_cvar, rel=1e-9)
    assert metrics.return_skewness == pytest.approx(expected_skew, rel=1e-9)
