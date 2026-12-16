"""Parameter sweep over AST node fields and ``BacktestConfig`` paths.

Every grid cell shares one ``MarketFrame`` loaded with the maximum warmup across
the whole grid, so cells differ only by the swept parameters.
"""

from __future__ import annotations

import copy
import itertools
import math
import re
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ast import StrategyNode, validate_strategy_tree
from .config import BacktestConfig
from .metrics import MetricsSummary, compute_metrics
from .simulator import MarketFrame, run_simulation

MAX_COMBINATIONS = 100
METRIC_KEYS = (
    "twr_cagr_nominal",
    "sharpe_ratio",
    "max_drawdown",
    "calmar_ratio",
    "xirr_nominal",
    "twr_cagr_real",
)
SweepValue = int | float | str


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SweepAxis(_Model):
    target: Literal["ast", "config"]
    path: str
    label: str
    values: list[SweepValue] = Field(min_length=1)


class SweepRequest(_Model):
    axes: list[SweepAxis] = Field(min_length=1, max_length=2)
    metric: Literal[
        "twr_cagr_nominal",
        "sharpe_ratio",
        "max_drawdown",
        "calmar_ratio",
        "xirr_nominal",
    ] = "sharpe_ratio"

    @model_validator(mode="after")
    def _check_size(self) -> "SweepRequest":
        total = math.prod(len(axis.values) for axis in self.axes)
        if total > MAX_COMBINATIONS:
            raise ValueError("100")
        return self


class SweepBestPoint(_Model):
    x_index: int
    y_index: int
    x_value: SweepValue
    y_value: SweepValue | None
    value: float


class SweepResult(_Model):
    axes: list[SweepAxis]
    effective_start_date: str
    effective_end_date: str
    metrics: dict[str, list[list[float | None]]]
    best_point: SweepBestPoint | None


_TOKEN = re.compile(r"([^\[\]]+)|\[(\d+)\]")


def _tokens(path: str) -> list[str | int]:
    tokens: list[str | int] = []
    for chunk in path.split("."):
        for name, index in _TOKEN.findall(chunk):
            tokens.append(name if name else int(index))
    if not tokens:
        raise ValueError(f"empty sweep path: {path!r}")
    return tokens


def _parse_path(path: str) -> tuple[str | None, list[str | int]]:
    """Split ``node:<id>:<field path>`` into a node selector plus tokens."""
    if not path.startswith("node:"):
        return None, _tokens(path)
    node_id, _, remainder = path[len("node:") :].partition(":")
    if not node_id or not remainder:
        raise ValueError(f"invalid node sweep path: {path!r}")
    return node_id, _tokens(remainder)


def _find_node(payload: object, node_id: str) -> dict:
    if isinstance(payload, dict):
        if payload.get("id") == node_id:
            return payload
        for value in payload.values():
            found = _find_node(value, node_id)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_node(item, node_id)
            if found is not None:
                return found
    return None


def _assign(payload: object, tokens: list[str | int], value: SweepValue) -> None:
    cursor = payload
    for token in tokens[:-1]:
        cursor = cursor[token]
    cursor[tokens[-1]] = value


def _sweep_tree(payload: dict, axis: SweepAxis, value: SweepValue) -> dict:
    node_id, tokens = _parse_path(axis.path)
    target = payload if node_id is None else _find_node(payload, node_id)
    if target is None:
        raise ValueError(f"node id not found for sweep path: {axis.path!r}")
    _assign(target, tokens, value)
    return payload


def _sweep_config(payload: dict, axis: SweepAxis, value: SweepValue) -> dict:
    _assign(payload, _tokens(axis.path), value)
    return payload


def _build_grid(
    tree_dict: dict, config: BacktestConfig, req: SweepRequest
) -> list[tuple[StrategyNode, BacktestConfig, list[str], int]]:
    cells: list[tuple[StrategyNode, BacktestConfig, list[str], int]] = []
    for combo in itertools.product(*(axis.values for axis in req.axes)):
        tree_payload = copy.deepcopy(tree_dict)
        config_payload = config.model_dump()
        for axis, value in zip(req.axes, combo):
            if axis.target == "ast":
                _sweep_tree(tree_payload, axis, value)
            else:
                _sweep_config(config_payload, axis, value)
        validated = validate_strategy_tree(tree_payload)
        cells.append(
            (
                validated.tree,
                BacktestConfig.model_validate(config_payload),
                validated.symbols,
                validated.max_warmup_days,
            )
        )
    return cells


def _metric_value(metrics: MetricsSummary, key: str) -> float | None:
    value = getattr(metrics, key)
    return None if value is None else float(value)


def run_parameter_sweep(
    tree: StrategyNode,
    config: BacktestConfig,
    market_loader: Callable[[list[str], int], MarketFrame],
    req: SweepRequest,
) -> SweepResult:
    # 1. 先展開所有格點組合並求出所需之全部股票與最大指標 warmup 天數，一次載入共用 MarketFrame
    base = validate_strategy_tree(tree)
    cells = _build_grid(base.tree.model_dump(), config, req)

    symbols: set[str] = set()
    max_warmup = 0
    for _cell_tree, cell_config, cell_symbols, warmup in cells:
        symbols.update(cell_symbols)
        if cell_config.dca.drawdown_boost_symbol:
            symbols.add(cell_config.dca.drawdown_boost_symbol)
        max_warmup = max(max_warmup, warmup)

    market = market_loader(sorted(symbols), max_warmup)

    x_axis = req.axes[0]
    y_axis = req.axes[1] if len(req.axes) > 1 else None
    rows = len(x_axis.values)
    cols = len(y_axis.values) if y_axis else 1
    matrices: dict[str, list[list[float | None]]] = {
        key: [[None] * cols for _ in range(rows)] for key in METRIC_KEYS
    }

    # 2. 逐格點執行模擬並彙整 6 項指標矩陣與最佳格點座標
    best: SweepBestPoint | None = None
    for flat_index, (cell_tree, cell_config, _symbols, _warmup) in enumerate(cells):
        result = run_simulation(cell_tree, cell_config, market)
        summary = compute_metrics(
            result, market, initial_capital=cell_config.initial_capital
        )
        x_index = flat_index // cols
        y_index = flat_index % cols
        for key in METRIC_KEYS:
            matrices[key][x_index][y_index] = _metric_value(summary, key)

        score = _metric_value(summary, req.metric)
        if score is not None and (best is None or score > best.value):
            best = SweepBestPoint(
                x_index=x_index,
                y_index=y_index,
                x_value=x_axis.values[x_index],
                y_value=y_axis.values[y_index] if y_axis else None,
                value=score,
            )

    start = market.effective_start_idx
    return SweepResult(
        axes=req.axes,
        effective_start_date=market.dates[start].strftime("%Y-%m-%d"),
        effective_end_date=market.dates[-1].strftime("%Y-%m-%d"),
        metrics=matrices,
        best_point=best,
    )
