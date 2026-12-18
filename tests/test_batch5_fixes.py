"""Regression tests for batch 5: remaining QA findings + next validated bugs."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.data.provider import CsvImportProvider
from backend.engine.ast import validate_strategy_tree
from backend.engine.config import BacktestConfig, WithdrawalConfig
from backend.engine.indicators import compute_indicator
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import MarketFrame, SimulationResult, SymbolFrame
from backend.storage.db import Database


def _indicator_tree(indicator: str, window: int | None = None):
    operand: dict[str, object] = {"kind": "indicator", "symbol": "SPY", "indicator": indicator}
    if window is not None:
        operand["window"] = window
    return {
        "type": "if_else",
        "combinator": "AND",
        "conditions": [
            {"left": operand, "operator": ">", "right": {"kind": "constant", "value": 0}}
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }


def test_anchored_drawdown_and_vwap_have_previous_bar_value() -> None:
    from backend.engine.indicators import IndicatorCache

    dates = pd.bdate_range("2024-01-02", periods=10)
    prices = pd.Series(np.linspace(100.0, 120.0, len(dates)), index=dates, dtype=float)
    drawdown = compute_indicator(prices, "drawdown", None, effective_start_idx=5)
    vwap = compute_indicator(prices, "vwap", None, effective_start_idx=5)
    assert pd.isna(drawdown.iloc[4])
    assert pd.isna(vwap.iloc[4])
    # Active-period values remain anchored at effective_start_idx.
    assert drawdown.iloc[5] == pytest.approx(0.0)
    assert vwap.iloc[5] == pytest.approx(prices.iloc[5])
    # Simulator next_open evaluates at start-1; anchored indicators provide a neutral prior bar.
    cache = IndicatorCache({"SPY": prices}, effective_start_idx=5)
    assert cache.get_value("SPY", "drawdown", None, 4) == pytest.approx(0.0)
    assert cache.get_value("SPY", "vwap", None, 4) == pytest.approx(prices.iloc[4])


@pytest.mark.parametrize(
    "csv_text",
    [
        "Date,Close\n2024-01-02,-100\n2024-01-03,50\n",
        "Date,Close\n2024-01-02,100\n2024-01-03,0\n",
        "Date,Close\n2024-01-02,inf\n",
        "Date,Close\n2024-01-02,nan\n",
    ],
)
def test_csv_rejects_nonpositive_or_nonfinite_close(csv_text: str) -> None:
    with pytest.raises(ValueError):
        CsvImportProvider().parse_csv(csv_text)


def test_list_runs_hides_missing_blob_snapshots(tmp_path: Path) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    rec = db.save_run(
        run_type="single",
        title="Gone",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
    )
    blob = db.runs_dir / f"{rec.id}.json.gz"
    blob.unlink()
    assert db.list_runs() == []


def test_filter_rank_vol_lookback_days_requires_at_least_two() -> None:
    tree = {
        "type": "filter_rank",
        "metric": "cum_return",
        "window": 20,
        "select": "top",
        "count": 1,
        "weight_method": "inverse_vol",
        "vol_lookback_days": 1,
        "candidates": [
            {"type": "asset", "symbol": "SPY"},
            {"type": "asset", "symbol": "QQQ"},
        ],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(tree)


def test_adx_and_stoch_d_default_warmups_cover_first_valid_bar() -> None:
    assert validate_strategy_tree(_indicator_tree("adx")).max_warmup_days >= 27
    assert validate_strategy_tree(_indicator_tree("stoch_d")).max_warmup_days >= 16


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


def test_mc_bootstrap_works_for_non_divisor_block_size() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    config = BacktestConfig(start_date="2020-01-02", end_date="2020-12-31")
    mc = run_monte_carlo(
        result,
        market,
        config,
        MonteCarloRequest(
            num_simulations=10,
            horizon_years=1,
            block_size=20,
            random_seed=7,
        ),
    )
    assert len(mc.years) == 2
    assert mc.median_terminal_nominal == pytest.approx(100000.0)


def test_mc_withdrawal_frequency_is_respected() -> None:
    dates = pd.bdate_range("2020-01-02", periods=252)
    result, market = _flat_result(dates)
    config = BacktestConfig(
        start_date="2020-01-02",
        end_date="2020-12-31",
        withdrawal=WithdrawalConfig(frequency="annual", mode="fixed_amount", annual_amount=12000.0),
    )
    # Simulator withdrawal starts on the first period boundary after the anchor date.
    expected = {
        "monthly": 89000.0,
        "quarterly": 91000.0,
        "annual": 100000.0,
    }
    for frequency, terminal in expected.items():
        config = config.model_copy(
            update={
                "withdrawal": WithdrawalConfig(
                    frequency=frequency, mode="fixed_amount", annual_amount=12000.0
                )
            }
        )
        mc = run_monte_carlo(
            result,
            market,
            config,
            MonteCarloRequest(num_simulations=4, horizon_years=1, random_seed=7, block_size=21),
        )
        assert mc.median_terminal_nominal == pytest.approx(terminal)
