from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from backend.engine.analytics import compute_rolling_returns
from backend.engine.ast import (
    AssetNode,
    Condition,
    ConstantOperand,
    FilterRankNode,
    IfElseNode,
    IndicatorOperand,
    MacroOperand,
    WeightNode,
    validate_strategy_tree,
)
from backend.engine.config import (
    BacktestConfig,
    FrictionConfig,
    RebalanceConfig,
    WithdrawalConfig,
)
from backend.engine.metrics import MetricsSummary, compute_metrics
from backend.engine.montecarlo import MonteCarloRequest, run_monte_carlo
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation
from backend.engine.sweep import SweepAxis, SweepRequest, run_parameter_sweep


def _dates(count: int, start: str = "2024-01-02") -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=count)


def _series(values: object, dates: pd.DatetimeIndex) -> pd.Series:
    if np.isscalar(values):
        values = [float(values)] * len(dates)
    return pd.Series([float(value) for value in values], index=dates, dtype=float)


def _market(
    dates: pd.DatetimeIndex,
    closes: dict[str, object],
    *,
    opens: dict[str, object] | None = None,
    dividends: dict[str, object] | None = None,
    effective_start_idx: int = 0,
    cpi: float = 1.0,
    tbill: float = 0.0,
    macros: dict[str, object] | None = None,
) -> MarketFrame:
    dates = pd.DatetimeIndex(dates)
    opens = opens or {}
    dividends = dividends or {}
    macros = macros or {}
    frames: dict[str, SymbolFrame] = {}
    for symbol, values in closes.items():
        close = _series(values, dates)
        open_ = _series(opens.get(symbol, values), dates)
        div = _series(dividends.get(symbol, 0.0), dates)
        frames[symbol.upper()] = SymbolFrame(
            open=open_,
            close=close,
            adj_close=close.copy(),
            dividend=div,
        )
    return MarketFrame(
        dates=dates,
        effective_start_idx=effective_start_idx,
        symbols=frames,
        cpi_index=_series(cpi, dates),
        tbill_rate=_series(tbill, dates),
        macro_series={
            name.upper(): _series(values, dates) for name, values in macros.items()
        },
    )


def _config(dates: pd.DatetimeIndex, **overrides: object) -> BacktestConfig:
    dates = pd.DatetimeIndex(dates)
    params: dict[str, object] = {
        "start_date": dates[0].strftime("%Y-%m-%d"),
        "end_date": dates[-1].strftime("%Y-%m-%d"),
        "initial_capital": 1000.0,
        "cash_yield_mode": "zero",
        "inflation_mode": "none",
        "friction": FrictionConfig(slippage_bps=0.0),
    }
    params.update(overrides)
    return BacktestConfig(**params)


def _assert_metrics_finite(metrics: MetricsSummary) -> None:
    for name in MetricsSummary.model_fields:
        value = getattr(metrics, name)
        if isinstance(value, float):
            assert math.isfinite(value), name
        elif isinstance(value, tuple):
            for item in value:
                if isinstance(item, float):
                    assert math.isfinite(item), name


def test_zero_initial_capital_all_metrics_finite() -> None:
    dates = _dates(10)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 110.0, len(dates))},
        cpi=1.1,
        tbill=0.02,
    )
    config = _config(dates, initial_capital=0.0)

    result = run_simulation(AssetNode(symbol="SPY"), config, market)
    metrics = compute_metrics(result, market, initial_capital=0.0)

    assert len(result.dates) == len(dates)
    assert all(nav == 0.0 for nav in result.nav_nominal)
    assert metrics.ending_value_nominal == 0.0
    assert metrics.xirr_nominal is None
    assert metrics.daily_pnl_variance == 0.0
    assert metrics.cvar_95 == 0.0
    assert metrics.return_skewness is None
    _assert_metrics_finite(metrics)


def test_immediate_fire_depletion_never_negative_nav() -> None:
    dates = _dates(10, start="2024-01-30")
    market = _market(dates, {"SPY": np.linspace(100.0, 104.0, len(dates))})
    config = _config(
        dates,
        initial_capital=1000.0,
        withdrawal=WithdrawalConfig(
            frequency="monthly",
            mode="fixed_amount",
            annual_amount=500_000.0,
            cpi_adjusted=False,
        ),
    )

    result = run_simulation(AssetNode(symbol="SPY"), config, market)
    metrics = compute_metrics(result, market, initial_capital=1000.0)

    assert result.depleted_date is not None
    assert result.shortfall_total > 0.0
    assert metrics.depleted_date == result.depleted_date
    assert all(nav >= 0.0 for nav in result.nav_nominal)
    assert all(nav >= 0.0 for nav in result.nav_real)
    _assert_metrics_finite(metrics)


def test_integer_whole_shares_unaffordable_with_fees_keeps_cash_nonnegative() -> None:
    dates = _dates(5)
    market = _market(dates, {"SPY": 500.0})
    config = _config(
        dates,
        initial_capital=400.0,
        share_granularity="integer",
        friction=FrictionConfig(commission_flat=10.0, slippage_bps=50.0),
    )

    result = run_simulation(AssetNode(symbol="SPY"), config, market)

    assert len(result.dates) == len(dates)
    assert not result.ledger
    assert result.total_fees_slippage == 0.0
    assert all(nav == pytest.approx(400.0) for nav in result.nav_nominal)
    assert all(weight == pytest.approx(0.0) for weight in result.weights_history["SPY"])
    assert all(weight == pytest.approx(1.0) for weight in result.weights_history["CASH"])
    cash_values = [
        nav * weight
        for nav, weight in zip(
            result.nav_nominal, result.weights_history["CASH"], strict=True
        )
    ]
    assert all(cash >= 0.0 for cash in cash_values)


def test_cash_zero_yield_flat_nav_and_inverse_vol_zero_vol_fallback() -> None:
    dates = _dates(5)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 120.0, len(dates))},
        tbill=0.04,
    )
    config = _config(dates, initial_capital=5000.0, cash_yield_mode="zero")

    cash_result = run_simulation(AssetNode(symbol="CASH"), config, market)
    cash_metrics = compute_metrics(cash_result, market, initial_capital=5000.0)

    assert all(nav == pytest.approx(5000.0) for nav in cash_result.nav_nominal)
    assert cash_metrics.max_drawdown == 0.0
    assert cash_metrics.sharpe_ratio is None
    assert cash_metrics.calmar_ratio is None
    _assert_metrics_finite(cash_metrics)

    flat_dates = _dates(20)
    flat_market = _market(
        flat_dates,
        {"AAA": 100.0, "BBB": 200.0},
        effective_start_idx=10,
    )
    flat_config = _config(flat_dates, initial_capital=1000.0, cash_yield_mode="zero")
    inverse_vol_tree = WeightNode(
        method="inverse_vol",
        lookback_days=5,
        children=[AssetNode(symbol="AAA"), AssetNode(symbol="BBB")],
    )

    inverse_vol_result = run_simulation(inverse_vol_tree, flat_config, flat_market)

    assert all(
        weight == pytest.approx(0.5) for weight in inverse_vol_result.weights_history["AAA"]
    )
    assert all(
        weight == pytest.approx(0.5) for weight in inverse_vol_result.weights_history["BBB"]
    )
    assert all(
        nav == pytest.approx(1000.0) for nav in inverse_vol_result.nav_nominal
    )


@pytest.mark.parametrize("n_bars", [1, 2])
def test_minimal_active_histories_metrics_and_rolling_returns(n_bars: int) -> None:
    dates = _dates(n_bars)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 105.0, n_bars)},
        effective_start_idx=0,
    )
    config = _config(dates, initial_capital=1000.0)

    result = run_simulation(AssetNode(symbol="SPY"), config, market)
    metrics = compute_metrics(result, market, initial_capital=1000.0)

    assert len(result.dates) == n_bars
    assert metrics.return_skewness is None
    _assert_metrics_finite(metrics)

    idx = pd.DatetimeIndex(result.dates)
    twr_daily = pd.Series(result.twr_daily_returns, index=idx, dtype=float)
    rolling = compute_rolling_returns(twr_daily, idx)

    assert set(rolling) == {"1Y", "3Y", "5Y", "10Y"}
    assert all(value == "insufficient_history" for value in rolling.values())


def test_negative_macro_threshold_switches_risk_off() -> None:
    dates = _dates(5)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 105.0, len(dates)), "BND": 100.0},
        macros={"T10Y2Y": -0.75},
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=MacroOperand(series="T10Y2Y"),
                operator="<",
                right=ConstantOperand(value=0.0),
            )
        ],
        then_branch=AssetNode(symbol="BND"),
        else_branch=AssetNode(symbol="SPY"),
    )

    result = run_simulation(tree, _config(dates), market)

    assert result.weights_history["BND"][0] == pytest.approx(1.0)
    assert result.weights_history["SPY"][0] == pytest.approx(0.0, abs=1e-12)


def test_macro_vs_macro_condition() -> None:
    dates = _dates(5)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 105.0, len(dates)), "BND": 100.0},
        macros={"DGS10": 1.0, "DTB3": 5.0},
    )
    tree = IfElseNode(
        conditions=[
            Condition(
                left=MacroOperand(series="DGS10"),
                operator="<",
                right=MacroOperand(series="DTB3"),
            )
        ],
        then_branch=AssetNode(symbol="BND"),
        else_branch=AssetNode(symbol="SPY"),
    )

    result = run_simulation(tree, _config(dates), market)

    assert result.weights_history["BND"][0] == pytest.approx(1.0)
    assert result.weights_history["SPY"][0] == pytest.approx(0.0, abs=1e-12)


def test_macro_window_one_equals_raw_macro() -> None:
    dates = _dates(8)
    macro_values = [0.5, -0.75, 0.2, -0.4, 0.6, -0.1, 0.3, -0.9]
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 108.0, len(dates)), "BND": 100.0},
        effective_start_idx=2,
        macros={"T10Y2Y": macro_values},
    )
    config = _config(
        dates,
        initial_capital=1000.0,
        rebalance=RebalanceConfig(
            signal_eval_frequency="daily",
            min_trade_threshold=0.0,
        ),
    )

    def tree_for_window(window: int | None) -> IfElseNode:
        return IfElseNode(
            conditions=[
                Condition(
                    left=MacroOperand(series="T10Y2Y", window=window),
                    operator="<",
                    right=ConstantOperand(value=0.0),
                )
            ],
            then_branch=AssetNode(symbol="BND"),
            else_branch=AssetNode(symbol="SPY"),
        )

    raw_result = run_simulation(tree_for_window(None), config, market)
    window_one_result = run_simulation(tree_for_window(1), config, market)

    assert raw_result.nav_nominal == pytest.approx(window_one_result.nav_nominal)
    for symbol in ("SPY", "BND"):
        assert raw_result.weights_history[symbol] == pytest.approx(
            window_one_result.weights_history[symbol]
        )


def test_yahoo_index_operands_normalize_and_simulate() -> None:
    dates = _dates(8)
    market = _market(
        dates,
        {
            "^VIX": 20.0,
            "^TNX": 10.0,
            "SPY": np.linspace(100.0, 107.0, len(dates)),
            "BND": 100.0,
        },
        effective_start_idx=3,
    )
    tree_dict = {
        "type": "if_else",
        "conditions": [
            {
                "left": {
                    "kind": "indicator",
                    "symbol": " ^vix ",
                    "indicator": "price",
                },
                "operator": ">",
                "right": {
                    "kind": "indicator",
                    "symbol": "^tnx",
                    "indicator": "sma",
                    "window": 2,
                },
            }
        ],
        "then_branch": {"type": "asset", "symbol": " spy "},
        "else_branch": {"type": "asset", "symbol": "bnd"},
    }

    validated = validate_strategy_tree(tree_dict)
    result = run_simulation(validated.tree, _config(dates), market)

    assert "^VIX" in validated.symbols
    assert "^TNX" in validated.symbols
    assert "SPY" in validated.symbols
    assert "BND" in validated.symbols
    assert validated.max_warmup_days >= 2
    assert result.weights_history["SPY"][0] == pytest.approx(1.0)


def test_nested_if_else_or_and_combinators() -> None:
    dates = _dates(5)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 104.0, len(dates)), "BND": 100.0, "GLD": 100.0},
        macros={"T10Y2Y": 0.5, "DGS10": 1.0, "DTB3": 5.0},
    )
    inner = IfElseNode(
        id="inner",
        combinator="AND",
        conditions=[
            Condition(
                left=MacroOperand(series="DGS10"),
                operator="<",
                right=ConstantOperand(value=5.0),
            ),
            Condition(
                left=MacroOperand(series="DTB3"),
                operator=">",
                right=ConstantOperand(value=10.0),
            ),
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="BND"),
    )
    outer = IfElseNode(
        id="outer",
        combinator="OR",
        conditions=[
            Condition(
                left=MacroOperand(series="T10Y2Y"),
                operator="<",
                right=ConstantOperand(value=0.0),
            ),
            Condition(
                left=MacroOperand(series="DGS10"),
                operator="<",
                right=MacroOperand(series="DTB3"),
            ),
        ],
        then_branch=inner,
        else_branch=AssetNode(symbol="GLD"),
    )

    result = run_simulation(outer, _config(dates), market)

    assert result.weights_history["BND"][0] == pytest.approx(1.0)
    assert result.weights_history["SPY"][0] == pytest.approx(0.0, abs=1e-12)
    assert result.weights_history["GLD"][0] == pytest.approx(0.0, abs=1e-12)


def test_filter_rank_count_equals_candidates_with_tied_returns_is_deterministic() -> None:
    dates = _dates(8)
    prices = np.linspace(100.0, 107.0, len(dates))
    market = _market(
        dates,
        {"AAA": prices, "BBB": prices, "CCC": prices},
        effective_start_idx=4,
    )
    tree = FilterRankNode(
        metric="cum_return",
        window=3,
        select="top",
        count=3,
        candidates=[
            AssetNode(symbol="AAA"),
            AssetNode(symbol="BBB"),
            AssetNode(symbol="CCC"),
        ],
    )
    config = _config(dates, initial_capital=1000.0)

    first = run_simulation(tree, config, market)
    second = run_simulation(tree, config, market)

    assert first.nav_nominal == second.nav_nominal
    assert first.weights_history == second.weights_history
    for symbol in ("AAA", "BBB", "CCC"):
        assert first.weights_history[symbol][0] == pytest.approx(1.0 / 3.0)


def test_monte_carlo_single_simulation_one_year_block_one() -> None:
    dates = _dates(10)
    market = _market(dates, {"SPY": np.linspace(100.0, 110.0, len(dates))})
    config = _config(dates, initial_capital=1000.0)
    result = run_simulation(AssetNode(symbol="SPY"), config, market)
    req = MonteCarloRequest(
        num_simulations=1,
        horizon_years=1,
        block_size=1,
        random_seed=1,
        initial_capital=1000.0,
        inflation_mode="none",
    )

    mc = run_monte_carlo(result, market, config, req)

    assert mc.years == [0, 1]
    assert set(mc.percentiles_nominal) == {"p10", "p25", "p50", "p75", "p90"}
    assert set(mc.percentiles_real) == {"p10", "p25", "p50", "p75", "p90"}
    for key in mc.percentiles_nominal:
        assert len(mc.percentiles_nominal[key]) == 2
        assert all(math.isfinite(value) for value in mc.percentiles_nominal[key])
    for key in mc.percentiles_real:
        assert len(mc.percentiles_real[key]) == 2
        assert all(math.isfinite(value) for value in mc.percentiles_real[key])
    assert 0.0 <= mc.fire_survival_rate <= 100.0
    assert math.isfinite(mc.median_terminal_nominal)
    assert math.isfinite(mc.median_terminal_real)
    assert math.isfinite(mc.p10_terminal_real)
    assert len(mc.terminal_histogram) == 12
    assert sum(item["count"] for item in mc.terminal_histogram) == 1


def test_sweep_single_cell_1x1() -> None:
    dates = _dates(6)
    market = _market(dates, {"SPY": np.linspace(100.0, 110.0, len(dates))})
    config = _config(dates, initial_capital=1000.0)
    req = SweepRequest(
        axes=[
            SweepAxis(
                target="config",
                path="initial_capital",
                label="Initial capital",
                values=[1000.0],
            )
        ],
        metric="twr_cagr_nominal",
    )

    sweep = run_parameter_sweep(
        AssetNode(symbol="SPY"),
        config,
        lambda symbols, max_warmup: market,
        req,
    )

    assert sweep.effective_start_date == dates[0].strftime("%Y-%m-%d")
    assert sweep.effective_end_date == dates[-1].strftime("%Y-%m-%d")
    for key, matrix in sweep.metrics.items():
        assert len(matrix) == 1, key
        assert len(matrix[0]) == 1, key
    assert sweep.best_point is not None
    assert sweep.best_point.x_index == 0
    assert sweep.best_point.y_index == 0
    assert sweep.best_point.x_value == 1000.0
    assert sweep.best_point.y_value is None
    assert math.isfinite(sweep.best_point.value)


def test_sweep_macro_operand_constant_threshold() -> None:
    dates = _dates(8)
    market = _market(
        dates,
        {"SPY": np.linspace(100.0, 107.0, len(dates)), "BND": 100.0},
        effective_start_idx=2,
        macros={"T10Y2Y": -0.75},
    )
    config = _config(dates, initial_capital=1000.0)
    tree = IfElseNode(
        id="signal",
        conditions=[
            Condition(
                left=MacroOperand(series="T10Y2Y"),
                operator="<",
                right=ConstantOperand(value=0.0),
            )
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="BND"),
    )
    req = SweepRequest(
        axes=[
            SweepAxis(
                target="ast",
                path="node:signal:conditions[0].right.value",
                label="Macro threshold",
                values=[-1.0, 0.0],
            )
        ],
        metric="twr_cagr_nominal",
    )

    sweep = run_parameter_sweep(
        tree,
        config,
        lambda symbols, max_warmup: market,
        req,
    )

    values = sweep.metrics["twr_cagr_nominal"]
    assert len(values) == 2
    assert len(values[0]) == 1
    assert values[0][0] is not None
    assert values[1][0] is not None
    assert math.isfinite(values[0][0])
    assert math.isfinite(values[1][0])
    assert values[1][0] > values[0][0]
    assert sweep.best_point is not None
    assert sweep.best_point.x_index == 1
    assert sweep.best_point.x_value == 0.0


def test_sweep_rejects_101_grid_combinations() -> None:
    with pytest.raises(ValidationError):
        SweepRequest(
            axes=[
                SweepAxis(
                    target="config",
                    path="initial_capital",
                    label="Initial capital",
                    values=[float(value) for value in range(101)],
                )
            ]
        )
