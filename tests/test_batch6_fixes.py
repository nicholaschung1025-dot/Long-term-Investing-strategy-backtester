"""Regression tests for batch 6: analytics/MC remaining + contract test hygiene."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.api.app import create_app
from backend.api.routes_backtest import MonteCarloApiRequest, _prepare_montecarlo
from backend.engine.analytics import (
    compute_calendar_matrix,
    compute_crisis_breakdown,
    compute_rolling_returns,
)
from backend.engine.config import BacktestConfig, DcaConfig, DrawdownBoostTier, WithdrawalConfig
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import MarketFrame, SimulationResult, SymbolFrame
from backend.storage.db import Database


def test_crisis_max_drawdown_includes_first_day_from_one_baseline() -> None:
    dates = pd.bdate_range("2007-10-09", periods=3)
    returns = pd.Series([-0.10, 0.0, 0.0], index=dates)
    crises = compute_crisis_breakdown(returns, dates)
    gfc = next(row for row in crises if row.name == "2008 Global Financial Crisis")
    assert gfc.max_drawdown == pytest.approx(-0.10)


def test_crisis_recovery_target_uses_new_high_before_trough() -> None:
    dates = pd.bdate_range("2007-10-09", periods=5)
    returns = pd.Series([0.05, 0.05, -0.10, 0.06, 0.10], index=dates)
    crises = compute_crisis_breakdown(returns, dates)
    gfc = next(row for row in crises if row.name == "2008 Global Financial Crisis")
    assert gfc.recovery_days == 2


def test_rolling_calendar_respect_active_window() -> None:
    dates = pd.bdate_range("2020-01-02", "2021-12-30")
    returns = pd.Series(0.0004, index=dates)
    active_from = "2020-07-01"
    calendar = compute_calendar_matrix(returns, dates, active_until="2020-12-31")
    assert [row.year for row in calendar] == [2020]
    assert calendar[0].months[12] is not None
    rolling_without_trim = compute_rolling_returns(returns, dates, active_until="2021-12-30")
    assert rolling_without_trim["1Y"] != "insufficient_history"
    rolling_trimmed = compute_rolling_returns(
        returns, dates, active_until="2021-12-30", active_from=active_from
    )
    assert rolling_trimmed["1Y"] != "insufficient_history"
    rolling_short = compute_rolling_returns(returns, dates, active_from="2021-12-01")
    assert rolling_short["1Y"] == "insufficient_history"


def _symbol_frame(dates: pd.DatetimeIndex) -> SymbolFrame:
    close = pd.Series(100.0, index=dates, dtype=float)
    return SymbolFrame(
        open=close,
        close=close,
        adj_close=close,
        dividend=pd.Series(0.0, index=dates, dtype=float),
    )


def _flat_result(dates: pd.DatetimeIndex, initial: float = 100000.0) -> tuple[SimulationResult, MarketFrame]:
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
    market = MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={"SPY": _symbol_frame(dates)},
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.0, index=dates, dtype=float),
    )
    return result, market


def _mc_config(dca: DcaConfig | None = None, withdrawal: WithdrawalConfig | None = None) -> BacktestConfig:
    return BacktestConfig(
        start_date="2020-01-02",
        end_date="2020-12-31",
        dca=dca or DcaConfig(),
        withdrawal=withdrawal or WithdrawalConfig(),
    )


def test_mc_dca_frequency_and_date_windows() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)

    weekly = run_monte_carlo(
        result,
        market,
        _mc_config(DcaConfig(frequency="weekly", base_amount=1000.0)),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    # anchor Jan2 + 52 Mondays in 2020 + start-date contribution = 53 weekly buys
    assert weekly.median_terminal_nominal == pytest.approx(153000.0)

    windowed = run_monte_carlo(
        result,
        market,
        _mc_config(
            DcaConfig(
                frequency="monthly",
                base_amount=1000.0,
                start_date="2020-07-01",
                end_date="2020-12-31",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    # 6 monthly contributions (Jul-Dec) = 6000
    assert windowed.median_terminal_nominal == pytest.approx(106000.0)

    no_start = run_monte_carlo(
        result,
        market,
        _mc_config(DcaConfig(frequency="monthly", base_amount=1000.0, dca_on_start_date=False)),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    # skip month 0 => 11 contributions
    assert no_start.median_terminal_nominal == pytest.approx(111000.0)


@pytest.mark.parametrize(
    ("frequency", "expected"),
    [
        ("weekly", 153000.0),
        ("biweekly", 127000.0),
        ("monthly", 112000.0),
        ("quarterly", 104000.0),
        ("annual", 101000.0),
    ],
)
def test_mc_dca_frequency_annual_totals(frequency: str, expected: float) -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    mc = run_monte_carlo(
        result,
        market,
        _mc_config(DcaConfig(frequency=frequency, base_amount=1000.0)),  # type: ignore[arg-type]
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    assert mc.median_terminal_nominal == pytest.approx(expected)


def test_mc_weekly_dca_skips_start_date_contribution() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    mc = run_monte_carlo(
        result,
        market,
        _mc_config(
            DcaConfig(
                frequency="weekly", base_amount=1000.0, dca_on_start_date=False
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    # 52 Mondays without the anchor-day contribution
    assert mc.median_terminal_nominal == pytest.approx(152000.0)


def test_mc_withdrawal_respects_date_window() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    mc = run_monte_carlo(
        result,
        market,
        _mc_config(
            withdrawal=WithdrawalConfig(
                frequency="monthly",
                mode="fixed_amount",
                annual_amount=12000.0,
                cpi_adjusted=False,
                start_date="2020-07-01",
                end_date="2020-12-31",
            )
        ),
        MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=1),
    )
    assert mc.median_terminal_nominal == pytest.approx(94000.0)


def test_delete_missing_blob_run_returns_false_and_cleans_row(tmp_path: Path) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    rec = db.save_run(
        run_type="single",
        title="Gone",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
    )
    (db.runs_dir / f"{rec.id}.json.gz").unlink()
    assert db.delete_run(rec.id) is False
    assert db.list_runs() == []


def test_mc_resamples_only_active_returns() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    # Make first 100 days inactive zeros and last 152 active oscillating returns.
    returns = np.concatenate([np.zeros(100), np.full(152, 0.001)])
    result.twr_daily_returns = [float(v) for v in returns]
    mc = run_monte_carlo(
        result,
        market,
        _mc_config(),
        MonteCarloRequest(num_simulations=20, horizon_years=1, random_seed=7, block_size=21),
    )
    # With active returns ~0.1% monthly, paths should grow, not be diluted by 100 zero days.
    assert mc.median_terminal_nominal > 101000.0


def _write_flat_parquet(path: Path) -> None:
    dates = pd.bdate_range("2019-01-02", "2021-12-31")
    close = pd.Series(100.0, index=dates)
    frame = pd.DataFrame(
        {
            "Open": close,
            "High": close,
            "Low": close,
            "Close": close,
            "Adj Close": close,
            "Volume": 1000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path)


def test_prepare_montecarlo_applies_request_overrides(tmp_path: Path) -> None:
    _write_flat_parquet(tmp_path / "market" / "SPY.parquet")
    _write_flat_parquet(tmp_path / "market" / "QQQ.parquet")
    app = create_app(data_dir=tmp_path, offline_only=True)
    config = BacktestConfig(
        start_date="2020-01-02",
        end_date="2020-12-31",
        inflation_mode="none",
    )
    payload = MonteCarloApiRequest.model_validate(
        {
            "tree": {"type": "asset", "symbol": "SPY"},
            "config": config.model_dump(),
            "offline_only": True,
            "monte_carlo": {
                "inflation_mode": "fixed_rate",
                "fixed_inflation_rate": 0.05,
                "dca": {
                    "frequency": "monthly",
                    "base_amount": 1000.0,
                    "drawdown_boost_target": "symbol",
                    "drawdown_boost_symbol": "QQQ",
                    "drawdown_boost_tiers": [{"threshold": -0.1, "boost_pct": 0.5}],
                },
            },
        }
    )
    _, market, _ = _prepare_montecarlo(payload, app.state.ctx)
    assert "QQQ" in market.symbols
    assert float(market.cpi_index.iloc[-1]) > 1.0
