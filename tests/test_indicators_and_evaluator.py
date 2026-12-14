import math

import pandas as pd
import pytest

from backend.engine.ast import (
    AssetNode,
    Condition,
    ConstantOperand,
    FilterRankNode,
    IfElseNode,
    IndicatorOperand,
    WeightNode,
)
from backend.engine.evaluator import evaluate_tree, evaluate_tree_with_trace
from backend.engine.indicators import (
    IndicatorCache,
    build_cash_adj_close,
    compute_indicator,
)


def series(values, start="2024-01-01"):
    return pd.Series(
        values, index=pd.bdate_range(start, periods=len(values)), dtype=float
    )


def test_rsi_is_neutral_on_flat_series():
    rsi = compute_indicator(series([1.0] * 30), "rsi", 14)

    assert pd.isna(rsi.iloc[10])
    assert rsi.iloc[-1] == pytest.approx(50.0)


def test_rsi_is_hundred_on_strictly_rising_series():
    rsi = compute_indicator(series(range(1, 31)), "rsi", 14)

    assert rsi.iloc[-1] == pytest.approx(100.0)


def test_drawdown_without_window_uses_peak_after_effective_start():
    prices = series([200.0, 100.0, 120.0, 60.0, 90.0])

    drawdown = compute_indicator(prices, "drawdown", None, effective_start_idx=2)

    assert pd.isna(drawdown.iloc[1])
    assert drawdown.iloc[2] == pytest.approx(0.0)
    assert drawdown.iloc[3] == pytest.approx(-0.5)
    assert drawdown.iloc[4] == pytest.approx(-0.25)


def test_drawdown_with_window_uses_rolling_peak():
    prices = series([200.0, 100.0, 120.0])

    drawdown = compute_indicator(prices, "drawdown", 2)

    assert drawdown.iloc[2] == pytest.approx(0.0)


def test_sma_and_ema_exact_values():
    prices = series([1.0, 2.0, 3.0, 4.0, 5.0])

    sma = compute_indicator(prices, "sma", 2)
    ema = compute_indicator(prices, "ema", 2)

    assert pd.isna(sma.iloc[0])
    assert list(sma.iloc[1:]) == pytest.approx([1.5, 2.5, 3.5, 4.5])
    assert pd.isna(ema.iloc[0])
    assert ema.iloc[1] == pytest.approx(5.0 / 3.0)
    assert ema.iloc[4] == pytest.approx(4.506172839506173)


def test_cum_return_exact_values():
    prices = series([1.0, 2.0, 3.0, 4.0, 5.0])

    cum_return = compute_indicator(prices, "cum_return", 2)

    assert pd.isna(cum_return.iloc[1])
    assert cum_return.iloc[2] == pytest.approx(2.0)
    assert cum_return.iloc[3] == pytest.approx(1.0)
    assert cum_return.iloc[4] == pytest.approx(2.0 / 3.0)


def test_volatility_matches_annualized_sample_stdev():
    prices = series([100.0, 110.0, 99.0, 108.9])

    volatility = compute_indicator(prices, "volatility", 3)

    assert pd.isna(volatility.iloc[2])
    assert volatility.iloc[3] == pytest.approx(1.8330303, rel=1e-6)
    expected = pd.Series([0.1, -0.1, 0.1]).std(ddof=1) * math.sqrt(252.0)
    assert volatility.iloc[3] == pytest.approx(expected)


def test_build_cash_adj_close_zero_mode_is_flat():
    dates = pd.bdate_range("2024-01-01", periods=3)

    cash = build_cash_adj_close(dates, "zero", pd.Series([0.05] * 3, index=dates))
    fallback = build_cash_adj_close(dates, "tbill", None)

    assert list(cash) == [1.0, 1.0, 1.0]
    assert list(fallback) == [1.0, 1.0, 1.0]
    assert isinstance(cash.index, pd.DatetimeIndex)


def test_build_cash_adj_close_tbill_compounds_daily():
    dates = pd.bdate_range("2024-01-01", periods=3)
    rates = pd.Series([0.05, 0.05, 0.05], index=dates)

    cash = build_cash_adj_close(dates, "tbill", rates)

    step = 1.05 ** (1.0 / 252.0)
    assert cash.iloc[0] == pytest.approx(1.0)
    assert cash.iloc[1] == pytest.approx(step)
    assert cash.iloc[2] == pytest.approx(step**2)


def test_indicator_cache_memoizes_and_rejects_nan():
    prices = series([1.0, 2.0, 3.0, 4.0])
    cache = IndicatorCache({"SPY": prices})

    first = cache.get("SPY", "sma", 2)
    second = cache.get("SPY", "sma", 2)

    assert first is second
    assert cache.get_value("SPY", "sma", 2, 3) == pytest.approx(3.5)
    with pytest.raises(ValueError, match="NaN"):
        cache.get_value("SPY", "sma", 2, 0)


def test_if_else_with_inverse_vol_mixes_cash_and_only_traces_taken_branch():
    # SPY alternates +/-1% daily so its vol is meaningful; CASH is flat.
    closes = [100.0]
    for day in range(89):
        closes.append(closes[-1] * (1.01 if day % 2 == 0 else 0.99))
    spy = series(closes)
    cash = series([1.0] * 90)
    adj_close_map = {"SPY": spy, "CASH": cash}

    tree = IfElseNode(
        id="tree",
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="SPY", indicator="price"),
                operator=">",
                right=ConstantOperand(value=0.0),
            )
        ],
        then_branch=WeightNode(
            id="then",
            method="inverse_vol",
            lookback_days=63,
            children=[
                AssetNode(id="spy", symbol="SPY"),
                AssetNode(id="cash", symbol="CASH"),
            ],
        ),
        else_branch=AssetNode(id="else", symbol="BND"),
    )

    weights, active_ids = evaluate_tree_with_trace(
        tree, 89, adj_close_map, IndicatorCache(adj_close_map)
    )

    assert math.fsum(weights.values()) == pytest.approx(1.0)
    assert set(weights) == {"SPY", "CASH"}
    assert weights["CASH"] > weights["SPY"]
    assert weights["CASH"] > 0.99  # 1e-4 epsilon floor dominates a 15% SPY vol
    assert active_ids[0] == "tree"
    assert {"tree", "then", "spy", "cash"} <= set(active_ids)
    assert "else" not in active_ids


def _ranking_fixture():
    adj_close_map = {
        "AAA": series([100.0] * 10),
        "BBB": series([100.0] * 9 + [120.0]),
        "CCC": series([100.0] * 9 + [120.0]),
        "DDD": series([100.0] * 9 + [95.0]),
    }
    return adj_close_map


def _ranking_node(select: str, count: int) -> FilterRankNode:
    return FilterRankNode(
        id="rank",
        metric="cum_return",
        window=5,
        select=select,
        count=count,
        candidates=[
            AssetNode(id="c-a", symbol="AAA"),
            AssetNode(id="c-b", symbol="BBB"),
            AssetNode(id="c-c", symbol="CCC"),
            AssetNode(id="c-d", symbol="DDD"),
        ],
    )


def test_filter_rank_top_keeps_candidate_order_on_ties():
    adj_close_map = _ranking_fixture()

    weights, active_ids = evaluate_tree_with_trace(
        _ranking_node("top", 2), 9, adj_close_map, IndicatorCache(adj_close_map)
    )

    assert weights == pytest.approx({"BBB": 0.5, "CCC": 0.5})
    assert active_ids == ["rank", "c-b", "c-c"]


def test_filter_rank_bottom_selects_weakest_and_traces_ids():
    adj_close_map = _ranking_fixture()

    tree = _ranking_node("bottom", 2)
    weights = evaluate_tree(tree, 9, adj_close_map, IndicatorCache(adj_close_map))
    _, active_ids = evaluate_tree_with_trace(
        tree, 9, adj_close_map, IndicatorCache(adj_close_map)
    )

    assert weights == pytest.approx({"DDD": 0.5, "AAA": 0.5})
    assert active_ids == ["rank", "c-d", "c-a"]
