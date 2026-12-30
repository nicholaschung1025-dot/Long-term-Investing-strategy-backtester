"""Backtest execution, comparison, Monte Carlo, sweep, and run snapshot endpoints."""

from __future__ import annotations

import csv
import io
import math
import threading
import uuid
from collections import OrderedDict
from typing import Any, Callable, Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from backend.data.cache import (
    AlignmentNotice,
    align_market_frame,
    parse_currency_cash_symbol,
)
from backend.engine.analytics import (
    CalendarYearRow,
    CrisisStats,
    RollingWindowStats,
    compute_calendar_matrix,
    compute_crisis_breakdown,
    compute_rolling_returns,
)
from backend.engine.ast import StrategyNode, get_builtin_presets, validate_strategy_tree
from backend.engine.config import BacktestConfig, RebalanceConfig
from backend.engine.indicators import (
    CASH_SYMBOL,
    IndicatorCache,
    build_cash_adj_close,
)
from backend.engine.metrics import MetricsSummary, compute_metrics
from backend.engine.montecarlo import (
    MonteCarloCancelledError,
    MonteCarloRequest,
    MonteCarloResult,
    run_monte_carlo,
)
from backend.engine.risk import (
    FxExposureReport,
    RiskVaRReport,
    compute_fx_exposure_report,
    compute_risk_var_report,
)
from backend.engine.simulator import MarketFrame, SimulationResult, run_simulation
from backend.engine.sweep import (
    SweepCancelledError,
    SweepRequest,
    SweepResult,
    run_parameter_sweep,
)
from backend.storage.db import RunDetailRecord, RunSummaryRecord

from .routes_data import AppContext, get_ctx

router = APIRouter(prefix="/api/v1", tags=["backtest"])

MAX_SWEEP_JOBS = 32
_JOB_STORE_LOCK = threading.Lock()


class StrategyRunSpec(BaseModel):
    name: str = Field(min_length=1)
    strategy_id: str | None = None
    tree: dict[str, Any]
    rebalance_override: RebalanceConfig | None = None


class BenchmarkSpec(BaseModel):
    kind: Literal["ticker", "preset"] = "ticker"
    value: str = Field(min_length=1)
    label: str | None = None


class BacktestRunRequest(BaseModel):
    strategies: list[StrategyRunSpec] = Field(default_factory=list, max_length=4)
    benchmarks: list[BenchmarkSpec] = Field(default_factory=list, max_length=2)
    config: BacktestConfig | None = None
    comparison_set_id: str | None = None
    offline_only: bool | None = None
    save_snapshot: bool = False
    title: str | None = None


class SingleStrategyResult(BaseModel):
    name: str
    metrics: MetricsSummary
    simulation: SimulationResult
    rolling_returns: dict[str, RollingWindowStats | Literal["insufficient_history"]]
    calendar_matrix: list[CalendarYearRow]
    crisis_breakdown: list[CrisisStats]
    risk_var: RiskVaRReport | None = None
    fx_exposure: FxExposureReport | None = None


class BacktestRunResponse(BaseModel):
    run_id: str | None = None
    alignment_notice: AlignmentNotice
    dates: list[str]
    strategies: list[SingleStrategyResult]
    benchmarks: list[SingleStrategyResult]


class MonteCarloApiRequest(BaseModel):
    tree: dict[str, Any]
    config: BacktestConfig
    monte_carlo: MonteCarloRequest = Field(default_factory=MonteCarloRequest)
    offline_only: bool | None = None


class MonteCarloApiResponse(BaseModel):
    alignment_notice: AlignmentNotice
    result: MonteCarloResult


class SweepApiRequest(BaseModel):
    tree: dict[str, Any]
    config: BacktestConfig
    sweep: SweepRequest
    offline_only: bool | None = None


class SweepApiResponse(BaseModel):
    alignment_notice: AlignmentNotice
    result: SweepResult


class SweepJobStatus(BaseModel):
    job_id: str
    status: Literal["running", "done", "error", "cancelled"]
    completed: int
    total: int
    alignment_notice: AlignmentNotice | None = None
    result: SweepResult | None = None
    error: str | None = None


class MonteCarloJobStatus(BaseModel):
    job_id: str
    status: Literal["running", "done", "error", "cancelled"]
    completed: int
    total: int
    alignment_notice: AlignmentNotice | None = None
    result: MonteCarloResult | None = None
    error: str | None = None


class _JobEntry:
    def __init__(self, status: SweepJobStatus | MonteCarloJobStatus) -> None:
        self.status = status
        self.cancel_event = threading.Event()


def _prepare_sweep(
    payload: SweepApiRequest, ctx: AppContext
) -> tuple[Any, Callable[[list[str], int], MarketFrame], list[AlignmentNotice]]:
    offline = ctx.offline_only or bool(payload.offline_only)
    try:
        val = validate_strategy_tree(payload.tree)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    captured_notice: list[AlignmentNotice] = []
    all_macro = set(val.macro_series)
    for axis in payload.sweep.axes:
        if axis.target == "ast" and axis.path.endswith("series"):
            all_macro.update(v for v in axis.values if isinstance(v, str))

    def _loader(symbols: list[str], max_warmup: int) -> MarketFrame:
        frame, notice = align_market_frame(
            symbols=symbols,
            start_date=payload.config.start_date,
            end_date=payload.config.end_date,
            warmup_days=max_warmup,
            inflation_mode=payload.config.inflation_mode,
            fixed_inflation_rate=payload.config.fixed_inflation_rate,
            cash_yield_mode=payload.config.cash_yield_mode,
            cache_mgr=ctx.cache_mgr,
            offline_only=offline,
            macro_series=sorted(all_macro),
            fx_enabled=payload.config.fx_enabled,
            base_currency=payload.config.base_currency,
            symbol_currencies=payload.config.symbol_currencies,
        )
        captured_notice.append(notice)
        return frame

    return val, _loader, captured_notice


def _effective_montecarlo_config(payload: MonteCarloApiRequest) -> BacktestConfig:
    mc = payload.monte_carlo
    updates: dict[str, Any] = {}
    if mc.dca is not None:
        updates["dca"] = mc.dca
    if mc.withdrawal is not None:
        updates["withdrawal"] = mc.withdrawal
    if mc.inflation_mode is not None:
        updates["inflation_mode"] = mc.inflation_mode
    if mc.fixed_inflation_rate is not None:
        updates["fixed_inflation_rate"] = mc.fixed_inflation_rate
    return payload.config.model_copy(update=updates) if updates else payload.config


def _prepare_montecarlo(
    payload: MonteCarloApiRequest, ctx: AppContext
) -> tuple[Any, MarketFrame, AlignmentNotice]:
    offline = ctx.offline_only or bool(payload.offline_only)
    config = _effective_montecarlo_config(payload)
    try:
        val = validate_strategy_tree(payload.tree)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    symbols = set(val.symbols)
    if config.dca.drawdown_boost_symbol:
        symbols.add(config.dca.drawdown_boost_symbol)

    try:
        market, notice = align_market_frame(
            symbols=sorted(symbols),
            start_date=config.start_date,
            end_date=config.end_date,
            warmup_days=val.max_warmup_days,
            inflation_mode=config.inflation_mode,
            fixed_inflation_rate=config.fixed_inflation_rate,
            cash_yield_mode=config.cash_yield_mode,
            cache_mgr=ctx.cache_mgr,
            offline_only=offline,
            macro_series=val.macro_series,
            fx_enabled=config.fx_enabled,
            base_currency=config.base_currency,
            symbol_currencies=config.symbol_currencies,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return val, market, notice


def _job_store(request: Request, attr: str = "sweep_jobs") -> dict[str, Any]:
    store = getattr(request.app.state, attr, None)
    if store is None:
        with _JOB_STORE_LOCK:
            store = getattr(request.app.state, attr, None)
            if store is None:
                store = {"lock": threading.Lock(), "jobs": OrderedDict()}
                setattr(request.app.state, attr, store)
    return store


def _register_job(
    store: dict[str, Any],
    job_id: str,
    status: SweepJobStatus | MonteCarloJobStatus,
) -> tuple[_JobEntry, SweepJobStatus | MonteCarloJobStatus]:
    entry = _JobEntry(status)
    with store["lock"]:
        jobs: OrderedDict[str, _JobEntry] = store["jobs"]
        if len(jobs) >= MAX_SWEEP_JOBS:
            for key, existing in list(jobs.items()):
                if existing.status.status != "running":
                    del jobs[key]
                    break
            else:
                raise HTTPException(status_code=503, detail="Too many running jobs")
        jobs[job_id] = entry
        snapshot = entry.status.model_copy(deep=True)
    return entry, snapshot


def _persist_job(
    ctx: AppContext,
    job_type: str,
    status: SweepJobStatus | MonteCarloJobStatus,
) -> None:
    ctx.db.upsert_job(
        job_id=status.job_id,
        job_type=job_type,
        status=status.status,
        completed=status.completed,
        total=status.total,
        payload=status.model_dump(mode="json"),
    )


def _resolve_preset(value: str):
    key = value.strip().lower()
    if key == "preset_60_40":
        key = "classic-60-40"
    for preset in get_builtin_presets():
        if preset.id.lower() == key or preset.name.lower() == key:
            return preset
    raise HTTPException(status_code=404, detail=f"Benchmark preset not found: {value}")


def _build_single_result(
    name: str,
    sim: SimulationResult,
    market: MarketFrame,
    initial_capital: float,
    benchmark_twr: pd.Series | None,
    fx_enabled: bool = False,
) -> SingleStrategyResult:
    metrics = compute_metrics(sim, market, initial_capital=initial_capital)
    dates_idx = pd.DatetimeIndex(sim.dates)
    twr_series = pd.Series(sim.twr_daily_returns, index=dates_idx, dtype=float)
    has_currency_cash = any(
        parse_currency_cash_symbol(s) is not None for s in market.symbols
    )
    active_from: str | None = None
    for pos, nav_value in enumerate(sim.nav_nominal):
        if nav_value > 0.0 or (
            pos < len(sim.external_cashflows) and abs(sim.external_cashflows[pos]) > 0.0
        ):
            if pos > 0:
                active_from = sim.dates[pos]
            break
    return SingleStrategyResult(
        name=name,
        metrics=metrics,
        simulation=sim,
        rolling_returns=compute_rolling_returns(
            twr_series,
            dates_idx,
            benchmark_twr_daily=benchmark_twr,
            active_until=sim.active_until,
            active_from=active_from,
        ),
        calendar_matrix=compute_calendar_matrix(
            twr_series, dates_idx, active_until=sim.active_until, active_from=active_from
        ),
        crisis_breakdown=compute_crisis_breakdown(
            twr_series,
            dates_idx,
            benchmark_twr_daily=benchmark_twr,
            active_until=sim.active_until,
            active_from=active_from,
        ),
        risk_var=compute_risk_var_report(sim, market),
        fx_exposure=(
            compute_fx_exposure_report(sim, market)
            if (fx_enabled or has_currency_cash)
            else None
        ),
    )


@router.post("/backtest/run", response_model=BacktestRunResponse)
def run_backtest(payload: BacktestRunRequest, request: Request) -> BacktestRunResponse:
    # 1. 解析策略清單、基準標的（benchmark）與共用 BacktestConfig
    ctx = get_ctx(request)
    offline = ctx.offline_only or bool(payload.offline_only)

    strategies_spec = list(payload.strategies)
    benchmarks_spec = list(payload.benchmarks)
    shared_config = payload.config

    if payload.comparison_set_id is not None:
        comp = ctx.db.get_comparison_set(payload.comparison_set_id)
        if comp is None:
            raise HTTPException(status_code=404, detail="Comparison set not found")
        if not strategies_spec:
            for sid in comp.strategy_ids:
                rec = ctx.db.get_strategy(sid)
                if rec is None:
                    raise HTTPException(status_code=404, detail=f"Strategy {sid} not found")
                strategies_spec.append(
                    StrategyRunSpec(name=rec.name, strategy_id=rec.id, tree=rec.tree)
                )
        if not benchmarks_spec and comp.benchmarks:
            try:
                benchmarks_spec = [
                    BenchmarkSpec.model_validate(b) for b in comp.benchmarks
                ]
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if shared_config is None:
            shared_config = BacktestConfig.model_validate(comp.shared_config)

    if not strategies_spec:
        raise HTTPException(status_code=422, detail="At least one strategy is required")
    if shared_config is None:
        raise HTTPException(status_code=422, detail="Backtest config is required")

    # 2. 收集所有需要預先對齊的股票與現金/Drawdown 參考標的，取最大 warmup 期
    all_symbols: set[str] = set()
    all_macro: set[str] = set()
    max_warmup = 0

    validated_strategies: list[tuple[str, StrategyNode, BacktestConfig]] = []
    for spec in strategies_spec:
        try:
            val = validate_strategy_tree(spec.tree)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        all_symbols.update(val.symbols)
        all_macro.update(val.macro_series)
        max_warmup = max(max_warmup, val.max_warmup_days)
        cfg = (
            shared_config.model_copy(update={"rebalance": spec.rebalance_override})
            if spec.rebalance_override is not None
            else shared_config
        )
        validated_strategies.append((spec.name, val.tree, cfg))

    if shared_config.dca.drawdown_boost_symbol:
        all_symbols.add(shared_config.dca.drawdown_boost_symbol)

    validated_benchmarks: list[tuple[str, StrategyNode, BacktestConfig]] = []
    for b in benchmarks_spec:
        if b.kind == "preset":
            preset = _resolve_preset(b.value)
            val = validate_strategy_tree(preset.tree)
            all_symbols.update(val.symbols)
            all_macro.update(val.macro_series)
            max_warmup = max(max_warmup, val.max_warmup_days)
            # Preset benchmark preserves its own rebalance frequency while sharing cashflows/dates/costs
            b_cfg = shared_config.model_copy(
                update={"rebalance": preset.default_config.rebalance}
            )
            validated_benchmarks.append((b.label or preset.name, val.tree, b_cfg))
        else:
            sym = b.value.strip().upper()
            try:
                val = validate_strategy_tree({"type": "asset", "symbol": sym})
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            all_symbols.update(val.symbols)
            validated_benchmarks.append((b.label or sym, val.tree, shared_config))

    # 3. 統一對齊所有策略與基準的交易日曆與總經序列（CPI / T-bill），確保公平比較
    try:
        market, notice = align_market_frame(
            symbols=sorted(all_symbols),
            start_date=shared_config.start_date,
            end_date=shared_config.end_date,
            warmup_days=max_warmup,
            inflation_mode=shared_config.inflation_mode,
            fixed_inflation_rate=shared_config.fixed_inflation_rate,
            cash_yield_mode=shared_config.cash_yield_mode,
            cache_mgr=ctx.cache_mgr,
            offline_only=offline,
            macro_series=sorted(all_macro),
            fx_enabled=shared_config.fx_enabled,
            base_currency=shared_config.base_currency,
            symbol_currencies=shared_config.symbol_currencies,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 4. 執行基準與策略模擬、計算績效／滾動／危機分析，必要時壓縮寫入 SQLite 快照
    indicator_caches: dict[tuple[str, int], IndicatorCache] = {}

    def _get_shared_indicator_cache(cash_yield_mode: str) -> IndicatorCache | None:
        if len(market.dates) == 0 or market.effective_start_idx >= len(market.dates):
            return None
        key = (cash_yield_mode, market.effective_start_idx)
        cache = indicator_caches.get(key)
        if cache is None:
            dates_idx = pd.DatetimeIndex(market.dates)
            adj_close_map = {
                symbol: frame.adj_close
                for symbol, frame in market.symbols.items()
            }
            adj_close_map[CASH_SYMBOL] = build_cash_adj_close(
                dates_idx, cash_yield_mode, market.tbill_rate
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

    bench_sims: list[tuple[str, SimulationResult, BacktestConfig]] = [
        (
            name,
            run_simulation(
                tree,
                cfg,
                market,
                indicator_cache=_get_shared_indicator_cache(cfg.cash_yield_mode),
            ),
            cfg,
        )
        for name, tree, cfg in validated_benchmarks
    ]
    primary_bench_twr: pd.Series | None = None
    if bench_sims and bench_sims[0][1].dates:
        b0 = bench_sims[0][1]
        primary_bench_twr = pd.Series(
            b0.twr_daily_returns, index=pd.DatetimeIndex(b0.dates), dtype=float
        )

    strategy_results = [
        _build_single_result(
            name,
            run_simulation(
                tree,
                cfg,
                market,
                indicator_cache=_get_shared_indicator_cache(cfg.cash_yield_mode),
            ),
            market,
            cfg.initial_capital,
            primary_bench_twr,
            fx_enabled=cfg.fx_enabled,
        )
        for name, tree, cfg in validated_strategies
    ]
    benchmark_results = [
        _build_single_result(
            name,
            sim,
            market,
            cfg.initial_capital,
            None,
            fx_enabled=shared_config.fx_enabled,
        )
        for name, sim, cfg in bench_sims
    ]

    dates = strategy_results[0].simulation.dates if strategy_results else []
    response = BacktestRunResponse(
        run_id=None,
        alignment_notice=notice,
        dates=dates,
        strategies=strategy_results,
        benchmarks=benchmark_results,
    )

    if payload.save_snapshot:
        run_type = "comparison" if len(strategy_results) > 1 or benchmark_results else "single"
        title = payload.title or (
            " vs ".join(s.name for s in strategy_results)
        )
        primary_metrics = strategy_results[0].metrics.model_dump()
        rec = ctx.db.save_run(
            run_type=run_type,
            title=title,
            request_dict=payload.model_dump(),
            summary_dict={
                "alignment_notice": notice.model_dump(),
                "primary_metrics": primary_metrics,
                "strategy_names": [s.name for s in strategy_results],
                "data_fingerprint": notice.data_fingerprint,
                "symbol_provenance": notice.symbol_provenance,
            },
            full_result_dict=response.model_dump(),
            strategy_id=strategies_spec[0].strategy_id if len(strategies_spec) == 1 else None,
        )
        response.run_id = rec.id

    return response


@router.post("/backtest/monte-carlo", response_model=MonteCarloApiResponse)
@router.post("/backtest/montecarlo", response_model=MonteCarloApiResponse)
def run_monte_carlo_endpoint(
    payload: MonteCarloApiRequest, request: Request
) -> MonteCarloApiResponse:
    # 先執行歷史回測取得真實日報酬與總經對齊序列，再做 Paired Block Bootstrap
    ctx = get_ctx(request)
    val, market, notice = _prepare_montecarlo(payload, ctx)
    config = _effective_montecarlo_config(payload)
    sim = run_simulation(val.tree, config, market)
    mc = run_monte_carlo(sim, market, config, payload.monte_carlo)
    return MonteCarloApiResponse(alignment_notice=notice, result=mc)


@router.post("/backtest/montecarlo/jobs", response_model=MonteCarloJobStatus)
@router.post("/backtest/monte-carlo/jobs", response_model=MonteCarloJobStatus)
def create_monte_carlo_job(
    payload: MonteCarloApiRequest, request: Request
) -> MonteCarloJobStatus:
    ctx = get_ctx(request)
    val, market, notice = _prepare_montecarlo(payload, ctx)
    config = _effective_montecarlo_config(payload)
    job_id = uuid.uuid4().hex
    job = MonteCarloJobStatus(
        job_id=job_id,
        status="running",
        completed=0,
        total=payload.monte_carlo.horizon_years * 12,
        alignment_notice=notice,
    )
    store = _job_store(request, "mc_jobs")
    entry, snapshot = _register_job(store, job_id, job)
    try:
        _persist_job(ctx, "montecarlo", job)
    except Exception:
        with store["lock"]:
            store["jobs"].pop(job_id, None)
        raise

    def _run() -> None:
        last_persisted_pct = [0]

        def _on_progress(completed: int, total_steps: int) -> None:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is None:
                    return
                current.status.completed = completed
                current.status.total = total_steps
                pct = (completed * 100 // total_steps) if total_steps > 0 else 100
                if completed >= total_steps or pct - last_persisted_pct[0] >= 10:
                    last_persisted_pct[0] = pct
                    _persist_job(
                        ctx, "montecarlo", current.status.model_copy(deep=True)
                    )

        try:
            if entry.cancel_event.is_set():
                raise MonteCarloCancelledError()
            sim = run_simulation(val.tree, config, market)
            result = run_monte_carlo(
                sim,
                market,
                config,
                payload.monte_carlo,
                on_progress=_on_progress,
                cancel_event=entry.cancel_event,
            )
        except MonteCarloCancelledError:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    current.status.status = "cancelled"
                    _persist_job(
                        ctx, "montecarlo", current.status.model_copy(deep=True)
                    )
        except Exception as exc:  # noqa: BLE001
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    if current.status.status != "cancelled":
                        current.status.status = "error"
                        current.status.error = str(exc)
                    _persist_job(
                        ctx, "montecarlo", current.status.model_copy(deep=True)
                    )
        else:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    if current.cancel_event.is_set():
                        current.status.status = "cancelled"
                    else:
                        current.status.status = "done"
                        current.status.result = result
                        current.status.completed = current.status.total
                        current.status.alignment_notice = notice
                    _persist_job(
                        ctx, "montecarlo", current.status.model_copy(deep=True)
                    )

    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        with store["lock"]:
            store["jobs"].pop(job_id, None)
        try:
            _persist_job(
                ctx,
                "montecarlo",
                job.model_copy(
                    update={"status": "error", "error": "Failed to start job"}
                ),
            )
        except Exception:  # noqa: BLE001
            pass
        raise
    return snapshot


@router.get("/backtest/montecarlo/jobs/{job_id}", response_model=MonteCarloJobStatus)
@router.get("/backtest/monte-carlo/jobs/{job_id}", response_model=MonteCarloJobStatus)
def get_monte_carlo_job(job_id: str, request: Request) -> MonteCarloJobStatus:
    store = _job_store(request, "mc_jobs")
    with store["lock"]:
        entry = store["jobs"].get(job_id)
        if entry is not None:
            return entry.status.model_copy(deep=True)
    persisted = get_ctx(request).db.get_job(job_id, job_type="montecarlo")
    if persisted is None:
        raise HTTPException(status_code=404, detail="Monte Carlo job not found")
    return MonteCarloJobStatus.model_validate(persisted)


@router.post(
    "/backtest/montecarlo/jobs/{job_id}/cancel", response_model=MonteCarloJobStatus
)
@router.post(
    "/backtest/monte-carlo/jobs/{job_id}/cancel", response_model=MonteCarloJobStatus
)
def cancel_monte_carlo_job(job_id: str, request: Request) -> MonteCarloJobStatus:
    ctx = get_ctx(request)
    store = _job_store(request, "mc_jobs")
    snapshot: MonteCarloJobStatus | None = None
    with store["lock"]:
        entry = store["jobs"].get(job_id)
        if entry is not None:
            entry.cancel_event.set()
            if entry.status.status == "running":
                entry.status.status = "cancelled"
            snapshot = entry.status.model_copy(deep=True)
            _persist_job(ctx, "montecarlo", snapshot)
    if snapshot is not None:
        return snapshot
    persisted = ctx.db.get_job(job_id, job_type="montecarlo")
    if persisted is None:
        raise HTTPException(status_code=404, detail="Monte Carlo job not found")
    return MonteCarloJobStatus.model_validate(persisted)


@router.post("/backtest/sweep", response_model=SweepApiResponse)
def run_sweep_endpoint(payload: SweepApiRequest, request: Request) -> SweepApiResponse:
    # 網格參數掃描：共用單一最大 warmup MarketFrame，確保所有格點比較區間一致
    ctx = get_ctx(request)
    base, loader, captured_notice = _prepare_sweep(payload, ctx)

    try:
        sweep_res = run_parameter_sweep(base.tree, payload.config, loader, payload.sweep)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return SweepApiResponse(alignment_notice=captured_notice[-1], result=sweep_res)


@router.post("/backtest/sweep/jobs", response_model=SweepJobStatus)
def create_sweep_job(payload: SweepApiRequest, request: Request) -> SweepJobStatus:
    ctx = get_ctx(request)
    base, loader, captured_notice = _prepare_sweep(payload, ctx)

    preflight_symbols = set(base.symbols)
    if payload.config.dca.drawdown_boost_symbol:
        preflight_symbols.add(payload.config.dca.drawdown_boost_symbol)
    try:
        loader(sorted(preflight_symbols), base.max_warmup_days)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    total = math.prod(len(axis.values) for axis in payload.sweep.axes)
    job_id = uuid.uuid4().hex
    job = SweepJobStatus(
        job_id=job_id,
        status="running",
        completed=0,
        total=total,
        alignment_notice=captured_notice[-1] if captured_notice else None,
    )

    store = _job_store(request)
    entry, snapshot = _register_job(store, job_id, job)
    try:
        _persist_job(ctx, "sweep", job)
    except Exception:
        with store["lock"]:
            store["jobs"].pop(job_id, None)
        raise

    def _run() -> None:
        last_persisted_pct = [0]

        def _on_progress(completed: int, total_cells: int) -> None:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is None:
                    return
                current.status.completed = completed
                current.status.total = total_cells
                pct = (completed * 100 // total_cells) if total_cells > 0 else 100
                if completed >= total_cells or pct - last_persisted_pct[0] >= 10:
                    last_persisted_pct[0] = pct
                    _persist_job(ctx, "sweep", current.status.model_copy(deep=True))

        try:
            result = run_parameter_sweep(
                base.tree,
                payload.config,
                loader,
                payload.sweep,
                on_progress=_on_progress,
                cancel_event=entry.cancel_event,
            )
        except SweepCancelledError:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    current.status.status = "cancelled"
                    _persist_job(ctx, "sweep", current.status.model_copy(deep=True))
        except Exception as exc:  # noqa: BLE001
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    if current.status.status != "cancelled":
                        current.status.status = "error"
                        current.status.error = str(exc)
                    _persist_job(ctx, "sweep", current.status.model_copy(deep=True))
        else:
            with store["lock"]:
                current = store["jobs"].get(job_id)
                if current is not None:
                    if current.cancel_event.is_set():
                        current.status.status = "cancelled"
                    else:
                        current.status.status = "done"
                        current.status.result = result
                        current.status.completed = current.status.total
                        if captured_notice:
                            current.status.alignment_notice = captured_notice[-1]
                    _persist_job(ctx, "sweep", current.status.model_copy(deep=True))

    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        with store["lock"]:
            store["jobs"].pop(job_id, None)
        try:
            _persist_job(
                ctx,
                "sweep",
                job.model_copy(
                    update={"status": "error", "error": "Failed to start job"}
                ),
            )
        except Exception:  # noqa: BLE001
            pass
        raise
    return snapshot


@router.get("/backtest/sweep/jobs/{job_id}", response_model=SweepJobStatus)
def get_sweep_job(job_id: str, request: Request) -> SweepJobStatus:
    store = _job_store(request)
    with store["lock"]:
        entry = store["jobs"].get(job_id)
        if entry is not None:
            return entry.status.model_copy(deep=True)
    persisted = get_ctx(request).db.get_job(job_id, job_type="sweep")
    if persisted is None:
        raise HTTPException(status_code=404, detail="Sweep job not found")
    return SweepJobStatus.model_validate(persisted)


@router.post("/backtest/sweep/jobs/{job_id}/cancel", response_model=SweepJobStatus)
def cancel_sweep_job(job_id: str, request: Request) -> SweepJobStatus:
    ctx = get_ctx(request)
    store = _job_store(request)
    snapshot: SweepJobStatus | None = None
    with store["lock"]:
        entry = store["jobs"].get(job_id)
        if entry is not None:
            entry.cancel_event.set()
            if entry.status.status == "running":
                entry.status.status = "cancelled"
            snapshot = entry.status.model_copy(deep=True)
            _persist_job(ctx, "sweep", snapshot)
    if snapshot is not None:
        return snapshot
    persisted = ctx.db.get_job(job_id, job_type="sweep")
    if persisted is None:
        raise HTTPException(status_code=404, detail="Sweep job not found")
    return SweepJobStatus.model_validate(persisted)


@router.get("/runs", response_model=list[RunSummaryRecord])
def list_runs(request: Request, limit: int = Query(default=50, ge=1, le=200)) -> list[RunSummaryRecord]:
    return get_ctx(request).db.list_runs(limit=limit)


@router.get("/runs/{run_id}", response_model=RunDetailRecord)
def get_run(run_id: str, request: Request) -> RunDetailRecord:
    run = get_ctx(request).db.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run snapshot not found")
    return RunDetailRecord(**run)


@router.delete("/runs/{run_id}")
def delete_run(run_id: str, request: Request) -> dict[str, bool]:
    if not get_ctx(request).db.delete_run(run_id):
        raise HTTPException(status_code=404, detail="Run snapshot not found")
    return {"deleted": True}


@router.get("/runs/{run_id}/export")
def export_run(
    run_id: str,
    request: Request,
    format: Literal["csv", "json"] = Query(default="csv"),
):
    # JSON 直接匯出完整快照（含 request/summary/result）；CSV 匯出主策略的交易分類帳 ledger
    run = get_ctx(request).db.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run snapshot not found")

    if format == "json":
        return JSONResponse(
            content=run,
            headers={"Content-Disposition": f'attachment; filename="run_{run_id}.json"'},
        )

    strategies = run.get("result", {}).get("strategies", [])
    ledger = strategies[0].get("simulation", {}).get("ledger", []) if strategies else []

    buf = io.StringIO()
    fieldnames = [
        "date",
        "event_type",
        "symbol",
        "shares_delta",
        "price",
        "gross_amount",
        "tax",
        "fee_slippage",
        "net_cash_impact",
        "notes",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in ledger:
        writer.writerow({k: row.get(k, "") for k in fieldnames})

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="folio_ledger_{run_id}_v1.csv"',
            "X-Schema-Version": "v1",
        },
    )
