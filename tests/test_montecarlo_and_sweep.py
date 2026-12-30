"""TDD coverage for backend.engine.montecarlo and backend.engine.sweep."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.engine import sweep as sweep_module
from backend.engine.ast import AssetNode, Condition, IfElseNode, IndicatorOperand
from backend.engine.config import (
    BacktestConfig,
    DcaConfig,
    DrawdownBoostTier,
    RebalanceConfig,
    WithdrawalConfig,
)
from backend.engine.metrics import compute_metrics
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import (
    MarketFrame,
    SimulationResult,
    SymbolFrame,
)
from backend.engine.sweep import SweepAxis, SweepRequest, run_parameter_sweep

PERCENTILE_KEYS = ("p10", "p25", "p50", "p75", "p90")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_symbol_frame(dates: pd.DatetimeIndex, drift: float) -> SymbolFrame:
    close = pd.Series(
        100.0 * np.cumprod(np.full(len(dates), 1.0 + drift)), index=dates, dtype=float
    )
    return SymbolFrame(
        open=close,
        close=close,
        adj_close=close.astype(float),
        dividend=pd.Series(0.0, index=dates, dtype=float),
    )


def make_market(dates: pd.DatetimeIndex, *, cpi_rate: float = 0.02) -> MarketFrame:
    return MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={
            "SPY": make_symbol_frame(dates, 0.0004),
            "SHY": make_symbol_frame(dates, 0.0001),
        },
        cpi_index=pd.Series(
            np.cumprod(np.full(len(dates), (1.0 + cpi_rate) ** (1.0 / 252.0))),
            index=dates,
            dtype=float,
        ),
        tbill_rate=pd.Series(0.02, index=dates, dtype=float),
    )


def make_result(
    dates: pd.DatetimeIndex, returns: np.ndarray, nav: np.ndarray
) -> SimulationResult:
    returns = np.asarray(returns, dtype=float)
    nav = np.asarray(nav, dtype=float)
    return SimulationResult(
        dates=[day.strftime("%Y-%m-%d") for day in dates],
        nav_nominal=[float(value) for value in nav],
        nav_real=[float(value) for value in nav],
        twr_daily_returns=[float(value) for value in returns],
        twr_index=[float(value) for value in np.cumprod(1.0 + returns)],
        external_cashflows=[0.0] * len(dates),
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=float(nav[0]),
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


def make_sweep_market(dates: pd.DatetimeIndex, effective_start_idx: int) -> MarketFrame:
    market = make_market(dates)
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=market.symbols,
        cpi_index=market.cpi_index,
        tbill_rate=market.tbill_rate,
    )


# ---------------------------------------------------------------------------
# 1. Monte Carlo reproducibility, survival and paired ref drawdown boost
# ---------------------------------------------------------------------------


def test_monte_carlo_seeded_reproducibility_and_paired_ref_drawdown() -> None:
    dates = pd.bdate_range("2010-01-04", periods=1260)
    returns = 0.00035 + 0.008 * np.sin(np.arange(len(dates)) * 0.11)
    returns[0] = 0.0
    nav = 100_000.0 * np.cumprod(1.0 + returns)

    market = make_market(dates)
    result = make_result(dates, returns, nav)
    boost_tiers = [
        DrawdownBoostTier(threshold=-0.05, boost_pct=0.25),
        DrawdownBoostTier(threshold=-0.15, boost_pct=0.50),
    ]
    with_dca = dict(
        frequency="monthly",
        base_amount=1000.0,
        step_up_mode="fixed_pct",
        step_up_rate=0.03,
        drawdown_boost_tiers=boost_tiers,
    )
    config = BacktestConfig(
        start_date=dates[0].strftime("%Y-%m-%d"),
        end_date=dates[-1].strftime("%Y-%m-%d"),
        dca=DcaConfig(drawdown_boost_target="symbol", drawdown_boost_symbol="SPY", **with_dca),
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="percent_of_portfolio",
            annual_rate=0.04,
            cpi_adjusted=True,
        ),
    )

    request = MonteCarloRequest(num_simulations=300, horizon_years=30, random_seed=42)
    first = run_monte_carlo(result, market, config, request)
    second = run_monte_carlo(result, market, config, request)

    assert first.years == list(range(0, 31))
    for key in PERCENTILE_KEYS:
        assert len(first.percentiles_nominal[key]) == 31
        assert len(first.percentiles_real[key]) == 31
        assert first.percentiles_nominal[key] == second.percentiles_nominal[key]
        assert first.percentiles_real[key] == second.percentiles_real[key]
        assert first.percentiles_real[key][0] == pytest.approx(float(nav[-1]))

    assert first.fire_survival_rate == second.fire_survival_rate
    assert first.median_terminal_nominal == second.median_terminal_nominal
    assert first.p10_terminal_real == second.p10_terminal_real
    assert 0.0 <= first.fire_survival_rate <= 100.0
    assert first.p10_terminal_real <= first.median_terminal_real

    different = run_monte_carlo(
        result, market, config, request.model_copy(update={"random_seed": 7})
    )
    assert different.percentiles_nominal["p50"] != first.percentiles_nominal["p50"]

    # Symbol-target drawdown boost never fires for a monotonically rising SPY,
    # so the same seed must give a different path than the portfolio target.
    portfolio_config = config.model_copy(
        update={"dca": config.dca.model_copy(update={"drawdown_boost_target": "portfolio"})}
    )
    portfolio = run_monte_carlo(result, market, portfolio_config, request)
    assert portfolio.percentiles_nominal["p50"] != first.percentiles_nominal["p50"]

    aggressive = run_monte_carlo(
        result,
        market,
        config,
        request.model_copy(
            update={
                "dca": DcaConfig(),
                "withdrawal": WithdrawalConfig(
                    frequency="monthly",
                    mode="fixed_amount",
                    annual_amount=60_000.0,
                    cpi_adjusted=True,
                ),
            }
        ),
    )
    assert aggressive.fire_survival_rate < 100.0
    assert aggressive.fire_survival_rate <= first.fire_survival_rate
    assert aggressive.median_terminal_real < first.median_terminal_real
    if aggressive.fire_survival_rate < 90.0:
        assert aggressive.p10_depletion_year is not None
        assert aggressive.p10_depletion_year <= 30.0
    else:
        assert aggressive.p10_depletion_year is None

    histogram = first.terminal_histogram
    assert histogram
    assert set(histogram[0]) == {"bin_start", "bin_end", "count"}
    assert sum(int(bucket["count"]) for bucket in histogram) == 300


# ---------------------------------------------------------------------------
# 2. Sweep grid cap + single unified market load with max warmup
# ---------------------------------------------------------------------------


def test_sweep_max_100_combos_rejected_and_unified_warmup_aligned() -> None:
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="SPY", indicator="price"),
                operator=">",
                right=IndicatorOperand(symbol="SPY", indicator="sma", window=20),
            )
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="SHY"),
    )

    with pytest.raises(ValueError, match="100"):
        SweepRequest(
            axes=[
                SweepAxis(target="ast", path="conditions[0].right.window", label="w", values=list(range(1, 12))),
                SweepAxis(
                    target="config",
                    path="rebalance.drift_threshold",
                    label="drift",
                    values=[0.01 * (index + 1) for index in range(10)],
                ),
            ]
        )
    dates = pd.bdate_range("2010-01-04", periods=800)
    load_calls: list[tuple[list[str], int]] = []

    def loader(symbols: list[str], warmup: int) -> MarketFrame:
        load_calls.append((list(symbols), warmup))
        return make_sweep_market(dates, warmup)

    request = SweepRequest(
        axes=[
            SweepAxis(
                target="ast",
                path="node:n0:conditions[0].right.window",
                label="sma window",
                values=[20, 50],
            ),
            SweepAxis(
                target="config",
                path="rebalance.calendar",
                label="rebalance",
                values=["monthly", "quarterly"],
            ),
        ],
        metric="sharpe_ratio",
    )
    config = BacktestConfig(
        start_date=dates[0].strftime("%Y-%m-%d"),
        end_date=dates[-1].strftime("%Y-%m-%d"),
        rebalance=RebalanceConfig(calendar="none"),
    )

    sweep = run_parameter_sweep(tree, config, loader, request)

    assert len(load_calls) == 1
    assert load_calls[0][1] == 50
    assert load_calls[0][0] == ["SHY", "SPY"]
    assert sweep.effective_start_date == dates[50].strftime("%Y-%m-%d")
    assert sweep.effective_end_date == dates[-1].strftime("%Y-%m-%d")

    expected_keys = {
        "twr_cagr_nominal",
        "sharpe_ratio",
        "max_drawdown",
        "calmar_ratio",
        "xirr_nominal",
        "twr_cagr_real",
    }
    assert set(sweep.metrics) == expected_keys
    for key in expected_keys:
        matrix = sweep.metrics[key]
        assert len(matrix) == 2
        assert all(len(row) == 2 for row in matrix)

    assert sweep.best_point is not None
    assert sweep.best_point.x_index in (0, 1)
    assert sweep.best_point.y_index in (0, 1)
    assert sweep.best_point.x_value == 20 or sweep.best_point.x_value == 50
    assert sweep.best_point.y_value in ("monthly", "quarterly")


# ---------------------------------------------------------------------------
# 3. Sweep shares IndicatorCache across cells with identical market alignment
# ---------------------------------------------------------------------------


def test_sweep_reuses_shared_indicator_cache_and_matches_uncached_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = IfElseNode(
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="SPY", indicator="price"),
                operator=">",
                right=IndicatorOperand(symbol="SPY", indicator="sma", window=20),
            )
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="SHY"),
    )
    dates = pd.bdate_range("2010-01-04", periods=400)
    market = make_sweep_market(dates, 20)
    thresholds = [0.0, 0.05]
    request = SweepRequest(
        axes=[
            SweepAxis(
                target="config",
                path="rebalance.min_trade_threshold",
                label="min trade threshold",
                values=thresholds,
            )
        ],
        metric="sharpe_ratio",
    )
    config = BacktestConfig(
        start_date=dates[0].strftime("%Y-%m-%d"),
        end_date=dates[-1].strftime("%Y-%m-%d"),
        rebalance=RebalanceConfig(calendar="monthly"),
    )

    original_run_simulation = sweep_module.run_simulation
    seen_caches = []

    def spy(*args, **kwargs):
        seen_caches.append(kwargs.get("indicator_cache"))
        return original_run_simulation(*args, **kwargs)

    monkeypatch.setattr(sweep_module, "run_simulation", spy)
    sweep = run_parameter_sweep(
        tree,
        config,
        lambda symbols, warmup: market,
        request,
        max_workers=2,
    )

    assert len(seen_caches) == len(thresholds)
    assert all(cache is not None for cache in seen_caches)
    assert len({id(cache) for cache in seen_caches}) == 1

    for index, threshold in enumerate(thresholds):
        independent_config = config.model_copy(
            update={
                "rebalance": config.rebalance.model_copy(
                    update={"min_trade_threshold": threshold}
                )
            }
        )
        independent_result = original_run_simulation(
            tree, independent_config, market, indicator_cache=None
        )
        summary = compute_metrics(
            independent_result,
            market,
            initial_capital=independent_config.initial_capital,
        )
        for key in sweep.metrics:
            expected = getattr(summary, key)
            actual = sweep.metrics[key][index][0]
            if expected is None:
                assert actual is None
            else:
                assert actual == pytest.approx(float(expected))
