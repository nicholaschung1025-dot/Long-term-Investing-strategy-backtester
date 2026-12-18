"""Regression tests for batch 7: high/medium QA findings."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.engine.analytics import compute_crisis_breakdown
from backend.engine.config import BacktestConfig, DcaConfig, WithdrawalConfig
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import MarketFrame, SimulationResult, SymbolFrame
from backend.storage.db import Database


def _flat_result(
    dates: pd.DatetimeIndex, initial: float = 100000.0
) -> tuple[SimulationResult, MarketFrame]:
    nav = np.full(len(dates), initial, dtype=float)
    result = SimulationResult(
        dates=[day.strftime("%Y-%m-%d") for day in dates],
        nav_nominal=[float(v) for v in nav],
        nav_real=[float(v) for v in nav],
        twr_daily_returns=[0.0] * len(dates),
        twr_index=[1.0] * len(dates),
        external_cashflows=[0.0] * len(dates),
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=initial,
        total_withdrawn=0.0,
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
        depleted_date=None,
        shortfall_total=0.0,
        active_until=dates[-1].strftime("%Y-%m-%d"),
    )
    close = pd.Series(100.0, index=dates, dtype=float)
    market = MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={
            "SPY": SymbolFrame(
                open=close,
                close=close,
                adj_close=close,
                dividend=pd.Series(0.0, index=dates, dtype=float),
            )
        },
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )
    return result, market


def _config(
    dca: DcaConfig | None = None, withdrawal: WithdrawalConfig | None = None
) -> BacktestConfig:
    return BacktestConfig(
        start_date="2020-01-02",
        end_date="2020-12-31",
        dca=dca or DcaConfig(),
        withdrawal=withdrawal or WithdrawalConfig(),
    )


def test_crisis_recovery_requires_recovering_initial_baseline() -> None:
    dates = pd.bdate_range("2007-10-09", periods=3)
    returns = pd.Series([-0.10, 0.0, 0.0], index=dates)
    gfc = next(
        row
        for row in compute_crisis_breakdown(returns, dates)
        if row.name == "2008 Global Financial Crisis"
    )
    assert gfc.max_drawdown == pytest.approx(-0.10)
    assert gfc.recovery_days is None

    recovered_dates = pd.bdate_range("2007-10-09", periods=4)
    recovered_returns = pd.Series([-0.10, 0.0, 0.05, 0.10], index=recovered_dates)
    recovered = next(
        row
        for row in compute_crisis_breakdown(recovered_returns, recovered_dates)
        if row.name == "2008 Global Financial Crisis"
    )
    assert recovered.recovery_days == 3


def test_mc_monthly_window_uses_first_weekday_boundaries() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    req = MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1)

    end_on_weekend = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="monthly",
                base_amount=1000.0,
                end_date="2020-02-01",
            )
        ),
        req,
    )
    assert end_on_weekend.median_terminal_nominal == pytest.approx(101000.0)

    start_on_weekend = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="monthly",
                base_amount=1000.0,
                start_date="2020-02-02",
            )
        ),
        req,
    )
    assert start_on_weekend.median_terminal_nominal == pytest.approx(111000.0)

    withdrawal_window = run_monte_carlo(
        result,
        market,
        _config(
            withdrawal=WithdrawalConfig(
                frequency="monthly",
                mode="fixed_amount",
                annual_amount=12000.0,
                cpi_adjusted=False,
                start_date="2020-01-15",
                end_date="2020-02-01",
            )
        ),
        req,
    )
    assert withdrawal_window.median_terminal_nominal == pytest.approx(100000.0)


def test_mc_quarterly_and_annual_cadence_uses_calendar_boundaries() -> None:
    dates = pd.bdate_range("2020-02-03", periods=252)
    result, market = _flat_result(dates)

    quarterly_dca = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="quarterly",
                base_amount=1000.0,
                start_date="2020-04-01",
                end_date="2020-10-01",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    assert quarterly_dca.median_terminal_nominal == pytest.approx(103000.0)

    annual_dca = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="annual",
                base_amount=1000.0,
                start_date="2021-01-01",
                end_date="2021-01-31",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=2, random_seed=1),
    )
    assert annual_dca.median_terminal_nominal == pytest.approx(101000.0)

    quarterly_withdrawal = run_monte_carlo(
        result,
        market,
        _config(
            withdrawal=WithdrawalConfig(
                frequency="quarterly",
                mode="fixed_amount",
                annual_amount=12000.0,
                cpi_adjusted=False,
                start_date="2020-04-01",
                end_date="2020-10-01",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    assert quarterly_withdrawal.median_terminal_nominal == pytest.approx(91000.0)

    annual_withdrawal = run_monte_carlo(
        result,
        market,
        _config(
            withdrawal=WithdrawalConfig(
                frequency="annual",
                mode="fixed_amount",
                annual_amount=12000.0,
                cpi_adjusted=False,
                start_date="2021-01-01",
                end_date="2021-01-31",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=2, random_seed=1),
    )
    assert annual_withdrawal.median_terminal_nominal == pytest.approx(88000.0)


def test_mc_weekly_and_biweekly_partial_month_windows() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    req = MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1)

    weekly = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="weekly",
                base_amount=1000.0,
                end_date="2020-01-15",
            )
        ),
        req,
    )
    assert weekly.median_terminal_nominal == pytest.approx(103000.0)

    biweekly = run_monte_carlo(
        result,
        market,
        _config(
            DcaConfig(
                frequency="biweekly",
                base_amount=1000.0,
                end_date="2020-01-15",
            )
        ),
        req,
    )
    assert biweekly.median_terminal_nominal == pytest.approx(101000.0)


def test_mc_dca_runs_before_withdrawal_in_same_month() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    req = MonteCarloRequest(num_simulations=1, horizon_years=1, random_seed=1)

    fixed_result, fixed_market = _flat_result(dates, initial=100.0)
    fixed = run_monte_carlo(
        fixed_result,
        fixed_market,
        _config(
            dca=DcaConfig(frequency="monthly", base_amount=50.0),
            withdrawal=WithdrawalConfig(
                frequency="monthly",
                mode="fixed_amount",
                annual_amount=3600.0,
                cpi_adjusted=False,
                start_date="2020-02-01",
                end_date="2020-02-29",
            ),
        ),
        req,
    )
    assert fixed.median_terminal_nominal == pytest.approx(500.0)

    pct_result, pct_market = _flat_result(dates, initial=1000.0)
    percent = run_monte_carlo(
        pct_result,
        pct_market,
        _config(
            dca=DcaConfig(frequency="monthly", base_amount=1000.0),
            withdrawal=WithdrawalConfig(
                frequency="monthly",
                mode="percent_of_portfolio",
                annual_rate=0.12,
                start_date="2020-02-01",
                end_date="2020-02-29",
            ),
        ),
        req,
    )
    assert percent.median_terminal_nominal == pytest.approx(12970.0)


def test_list_runs_filters_corrupt_blobs_before_limit(tmp_path: Path) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    old = db.save_run(
        run_type="single",
        title="Old Valid",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": ["2024-01-02"]},
    )
    corrupt = db.save_run(
        run_type="single",
        title="New Corrupt",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": ["2024-01-03"]},
    )
    (db.runs_dir / f"{corrupt.id}.json.gz").write_bytes(b"not gzip")

    assert [row.id for row in db.list_runs(limit=1)] == [old.id]
    assert db.get_run(corrupt.id) is None

    missing = db.save_run(
        run_type="single",
        title="Newest Missing",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": ["2024-01-04"]},
    )
    (db.runs_dir / f"{missing.id}.json.gz").unlink()
    assert [row.id for row in db.list_runs(limit=1)] == [old.id]
    assert db.list_runs(limit=0) == []
