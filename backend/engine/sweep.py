"""Parameter sweep over AST node fields and ``BacktestConfig`` paths.

Every grid cell shares one ``MarketFrame`` loaded with the maximum warmup across
the whole grid, so cells differ only by the swept parameters.
"""

from __future__ import annotations

import copy
import itertools
import math
import os
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ast import StrategyNode, validate_strategy_tree
from .config import BacktestConfig
from .indicators import CASH_SYMBOL, IndicatorCache, build_cash_adj_close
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


class SweepCancelledError(Exception):
    pass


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
        market_fields = {
            "start_date",
            "end_date",
            "inflation_mode",
            "fixed_inflation_rate",
            "fx_enabled",
            "base_currency",
            "symbol_currencies",
        }
        for axis in self.axes:
            if axis.target != "config":
                continue
            path = axis.path.strip()
            tokens = _tokens(path)
            if tokens and tokens[0] in market_fields:
                raise ValueError(
                    f"Sweep config path {axis.path!r} changes market alignment "
                    "and is not supported"
                )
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
    *,
    on_progress: Callable[[int, int], None] | None = None,
    max_workers: int | None = None,
    cancel_event: threading.Event | None = None,
) -> SweepResult:
    def _raise_if_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise SweepCancelledError()

    _raise_if_cancelled()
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

    _raise_if_cancelled()
    market = market_loader(sorted(symbols), max_warmup)
    _raise_if_cancelled()

    cache_lock = threading.Lock()
    indicator_caches: dict[tuple[str, int], IndicatorCache] = {}

    def _get_indicator_cache(cash_yield_mode: str) -> IndicatorCache | None:
        if len(market.dates) == 0 or market.effective_start_idx >= len(market.dates):
            return None
        key = (cash_yield_mode, market.effective_start_idx)
        with cache_lock:
            cache = indicator_caches.get(key)
            if cache is None:
                dates = pd.DatetimeIndex(market.dates)
                adj_close_map = {
                    symbol: frame.adj_close
                    for symbol, frame in market.symbols.items()
                }
                adj_close_map[CASH_SYMBOL] = build_cash_adj_close(
                    dates, cash_yield_mode, market.tbill_rate
                )
                for macro_name, macro_vals in market.macro_series.items():
                    adj_close_map[f"MACRO:{macro_name}"] = macro_vals
                cache = IndicatorCache(
                    adj_close_map,
                    effective_start_idx=market.effective_start_idx,
                    ohlcv_map=getattr(market, "ohlcv_frames", None),
                )
                indicator_caches[key] = cache
            return cache

    x_axis = req.axes[0]
    y_axis = req.axes[1] if len(req.axes) > 1 else None
    rows = len(x_axis.values)
    cols = len(y_axis.values) if y_axis else 1
    matrices: dict[str, list[list[float | None]]] = {
        key: [[None] * cols for _ in range(rows)] for key in METRIC_KEYS
    }

    # 2. 逐格點執行模擬並彙整 6 項指標矩陣與最佳格點座標
    total_cells = len(cells)

    def _evaluate(flat_index: int) -> tuple[int, dict[str, float | None], float | None]:
        _raise_if_cancelled()
        cell_tree, cell_config, _symbols, _warmup = cells[flat_index]
        shared_cache = _get_indicator_cache(cell_config.cash_yield_mode)
        result = run_simulation(
            cell_tree, cell_config, market, indicator_cache=shared_cache
        )
        _raise_if_cancelled()
        summary = compute_metrics(
            result, market, initial_capital=cell_config.initial_capital
        )
        _raise_if_cancelled()
        values = {key: _metric_value(summary, key) for key in METRIC_KEYS}
        return flat_index, values, _metric_value(summary, req.metric)

    evaluated: dict[int, tuple[dict[str, float | None], float | None]] = {}
    if total_cells > 1 and max_workers is not None and max_workers > 1:
        workers = min(max_workers or (os.cpu_count() or 4), total_cells, 8)
        pool = ThreadPoolExecutor(max_workers=workers)
        futures = []
        try:
            for flat_index in range(total_cells):
                _raise_if_cancelled()
                futures.append(pool.submit(_evaluate, flat_index))
            completed = 0
            pending = set(futures)
            while pending:
                _raise_if_cancelled()
                done, pending = wait(
                    pending, timeout=0.05, return_when=FIRST_COMPLETED
                )
                _raise_if_cancelled()
                for future in done:
                    flat_index, values, score = future.result()
                    evaluated[flat_index] = (values, score)
                    completed += 1
                    if on_progress is not None:
                        on_progress(completed, total_cells)
                    _raise_if_cancelled()
        except SweepCancelledError:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        except BaseException:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)
    else:
        for flat_index in range(total_cells):
            _raise_if_cancelled()
            _, values, score = _evaluate(flat_index)
            evaluated[flat_index] = (values, score)
            if on_progress is not None:
                on_progress(flat_index + 1, total_cells)
            _raise_if_cancelled()

    best: SweepBestPoint | None = None
    for flat_index in range(total_cells):
        values, score = evaluated[flat_index]
        x_index = flat_index // cols
        y_index = flat_index % cols
        for key in METRIC_KEYS:
            matrices[key][x_index][y_index] = values[key]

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
