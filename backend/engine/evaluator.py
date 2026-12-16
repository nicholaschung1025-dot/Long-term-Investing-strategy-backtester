"""Traced evaluation of strategy trees into per-day portfolio weights."""

from __future__ import annotations

import math
from collections.abc import Callable

import pandas as pd

from .ast import (
    AssetNode,
    Condition,
    ConstantOperand,
    FilterRankNode,
    IfElseNode,
    IndicatorOperand,
    MacroOperand,
    StrategyNode,
    WeightNode,
)
from .indicators import CASH_SYMBOL, TRADING_DAYS, IndicatorCache

_COMPARATORS: dict[str, Callable[[float, float], bool]] = {
    ">": lambda left, right: left > right,
    ">=": lambda left, right: left >= right,
    "<": lambda left, right: left < right,
    "<=": lambda left, right: left <= right,
}

_VOL_FLOOR = 1e-4
_VOL_FLAT = 1e-8


def _add_weights(
    target: dict[str, float], source: dict[str, float], scale: float = 1.0
) -> None:
    for symbol, weight in source.items():
        target[symbol] = target.get(symbol, 0.0) + weight * scale


def _normalize(weights: dict[str, float]) -> dict[str, float]:
    total = math.fsum(weights.values())
    if total <= 0.0:
        return dict(weights)
    return {symbol: weight / total for symbol, weight in weights.items()}


def _prepend(node_id: str | None, ids: list[str]) -> list[str]:
    return ([node_id] if node_id else []) + ids


def _operand_value(
    operand: ConstantOperand | IndicatorOperand | MacroOperand,
    idx: int,
    indicator_cache: IndicatorCache,
) -> float:
    if isinstance(operand, ConstantOperand):
        return operand.value
    if isinstance(operand, MacroOperand):
        return indicator_cache.get_value(
            f"MACRO:{operand.series}",
            "price" if operand.window is None else "sma",
            operand.window,
            idx,
        )
    return indicator_cache.get_value(
        operand.symbol,
        operand.indicator,
        operand.window,
        idx,
        operand.timeframe,
    )


def _operand_value_or_none(
    operand: ConstantOperand | IndicatorOperand | MacroOperand,
    idx: int,
    indicator_cache: IndicatorCache,
) -> float | None:
    if idx < 0:
        return None
    try:
        if isinstance(operand, ConstantOperand):
            value = float(operand.value)
        elif isinstance(operand, MacroOperand):
            series = indicator_cache.get(
                f"MACRO:{operand.series}",
                "price" if operand.window is None else "sma",
                operand.window,
            )
            value = float(series.iloc[idx])
        else:
            series = indicator_cache.get(
                operand.symbol,
                operand.indicator,
                operand.window,
                operand.timeframe,
            )
            value = float(series.iloc[idx])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _condition_holds(
    condition: Condition, idx: int, indicator_cache: IndicatorCache
) -> bool:
    operator = condition.operator
    if operator in ("crosses_above", "crosses_below"):
        if idx < 1:
            return False
        prev_left = _operand_value_or_none(
            condition.left, idx - 1, indicator_cache
        )
        prev_right = _operand_value_or_none(
            condition.right, idx - 1, indicator_cache
        )
        curr_left = _operand_value_or_none(condition.left, idx, indicator_cache)
        curr_right = _operand_value_or_none(condition.right, idx, indicator_cache)
        if (
            prev_left is None
            or prev_right is None
            or curr_left is None
            or curr_right is None
        ):
            return False
        if operator == "crosses_above":
            return prev_left <= prev_right and curr_left > curr_right
        return prev_left >= prev_right and curr_left < curr_right

    left = _operand_value(condition.left, idx, indicator_cache)
    right = _operand_value(condition.right, idx, indicator_cache)
    return _COMPARATORS[operator](left, right)


def _synthetic_returns(
    weights: dict[str, float],
    idx: int,
    lookback_days: int,
    adj_close_map: dict[str, pd.Series],
) -> pd.Series:
    """Daily returns of the sub-portfolio ``weights`` ending at ``idx``."""
    start = max(idx - lookback_days, 0)
    if idx - start < 1:
        return pd.Series(dtype=float)

    combined: pd.Series | None = None
    for symbol, weight in weights.items():
        series = adj_close_map.get(symbol)
        if series is None or weight == 0.0:
            continue
        returns = series.iloc[start : idx + 1].pct_change().iloc[1:] * weight
        if combined is None:
            combined = returns
        else:
            combined = combined.add(
                returns.reindex(combined.index).fillna(0.0), fill_value=0.0
            )
    return combined if combined is not None else pd.Series(dtype=float)


def _annualized_vol(returns: pd.Series) -> float:
    if len(returns) < 2:
        return 0.0
    vol = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS))
    return vol if math.isfinite(vol) else 0.0


def _inverse_vol_shares(vols: list[float]) -> list[float]:
    """Inverse-volatility weights, falling back to equal when every vol is flat."""
    if all(vol <= _VOL_FLAT for vol in vols):
        return [1.0 / len(vols)] * len(vols)
    inverse = [1.0 / max(vol, _VOL_FLOOR) for vol in vols]
    total = math.fsum(inverse)
    return [value / total for value in inverse]


def _eval_node(
    node: StrategyNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> tuple[dict[str, float], list[str]]:
    # 遞迴求值策略樹並歸一化權重，同時記錄當日實際採納的 active node IDs 供前端高亮追溯
    weights, ids = _eval_raw(node, idx, adj_close_map, indicator_cache)
    return _normalize(weights), ids


def _eval_raw(
    node: StrategyNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> tuple[dict[str, float], list[str]]:
    if isinstance(node, AssetNode):
        return {node.symbol: 1.0}, _prepend(node.id, [])

    if isinstance(node, WeightNode):
        return _eval_weight_node(node, idx, adj_close_map, indicator_cache)

    if isinstance(node, IfElseNode):
        checks = [
            _condition_holds(condition, idx, indicator_cache)
            for condition in node.conditions
        ]
        passed = all(checks) if node.combinator == "AND" else any(checks)
        branch = node.then_branch if passed else node.else_branch
        branch_weights, branch_ids = _eval_node(
            branch, idx, adj_close_map, indicator_cache
        )
        return branch_weights, _prepend(node.id, branch_ids)

    if isinstance(node, FilterRankNode):
        return _eval_filter_rank_node(node, idx, adj_close_map, indicator_cache)

    raise TypeError(f"Unsupported strategy node: {type(node).__name__}")


def _eval_weight_node(
    node: WeightNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> tuple[dict[str, float], list[str]]:
    merged: dict[str, float] = {}
    ids: list[str] = []

    if node.method == "inverse_vol":
        child_results = [
            _eval_node(child, idx, adj_close_map, indicator_cache)
            for child in node.children
        ]
        vols = [
            _annualized_vol(
                _synthetic_returns(child_weights, idx, node.lookback_days, adj_close_map)
            )
            for child_weights, _ in child_results
        ]
        shares = _inverse_vol_shares(vols)
        for (child_weights, child_ids), share in zip(child_results, shares):
            _add_weights(merged, child_weights, share)
            ids.extend(child_ids)
        return merged, _prepend(node.id, ids)

    if node.method == "specified":
        used = 0.0
        for child, weight in zip(node.children, node.weights or []):
            if weight == 0.0:
                continue
            child_weights, child_ids = _eval_node(
                child, idx, adj_close_map, indicator_cache
            )
            _add_weights(merged, child_weights, weight)
            used += weight
            ids.extend(child_ids)
        if used < 1.0 - 1e-6:
            merged[CASH_SYMBOL] = merged.get(CASH_SYMBOL, 0.0) + (1.0 - used)
        return merged, _prepend(node.id, ids)

    share = 1.0 / len(node.children)
    for child in node.children:
        child_weights, child_ids = _eval_node(child, idx, adj_close_map, indicator_cache)
        _add_weights(merged, child_weights, share)
        ids.extend(child_ids)
    return merged, _prepend(node.id, ids)


def _eval_filter_rank_node(
    node: FilterRankNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> tuple[dict[str, float], list[str]]:
    scored: list[tuple[int, AssetNode, float]] = []
    for position, candidate in enumerate(node.candidates):
        value = indicator_cache.get_value(
            candidate.symbol, node.metric, node.window, idx
        )
        scored.append((position, candidate, value))

    scored.sort(
        key=lambda item: item[2], reverse=node.select == "top"
    )  # stable: ties keep candidate order
    selected = scored[: node.count]

    if node.weight_method == "inverse_vol":
        vols = [
            _annualized_vol(
                _synthetic_returns(
                    {candidate.symbol: 1.0}, idx, node.vol_lookback_days, adj_close_map
                )
            )
            for _, candidate, _ in selected
        ]
        shares = _inverse_vol_shares(vols)
    else:
        shares = [1.0 / len(selected)] * len(selected)

    merged: dict[str, float] = {}
    ids: list[str] = []
    for (_, candidate, _), share in zip(selected, shares):
        merged[candidate.symbol] = merged.get(candidate.symbol, 0.0) + share
        ids.extend(_prepend(candidate.id, []))
    return merged, _prepend(node.id, ids)


def evaluate_tree_with_trace(
    node: StrategyNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> tuple[dict[str, float], list[str]]:
    """Evaluate ``node`` at bar ``idx``; return (normalized weights, visited node ids)."""
    return _eval_node(node, idx, adj_close_map, indicator_cache)


def evaluate_tree(
    node: StrategyNode,
    idx: int,
    adj_close_map: dict[str, pd.Series],
    indicator_cache: IndicatorCache,
) -> dict[str, float]:
    weights, _ = evaluate_tree_with_trace(node, idx, adj_close_map, indicator_cache)
    return weights
