"""Strategy library, AST validation, presets, and comparison-set endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.engine.ast import (
    StrategyPreset,
    ValidationResult,
    get_builtin_presets,
    validate_strategy_tree,
)
from backend.storage.db import ComparisonSetRecord, StrategyRecord

from .routes_backtest import BenchmarkSpec
from .routes_data import get_ctx

router = APIRouter(prefix="/api/v1", tags=["strategies"])


class StrategyCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""
    tree: dict[str, Any]
    default_config: dict[str, Any]
    tags: list[str] = Field(default_factory=list)


class StrategyUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    tree: dict[str, Any] | None = None
    default_config: dict[str, Any] | None = None
    tags: list[str] | None = None


class ValidateTreeRequest(BaseModel):
    tree: dict[str, Any]


class ComparisonSetCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    strategy_ids: list[str] = Field(min_length=1, max_length=4)
    benchmarks: list[BenchmarkSpec] = Field(default_factory=list, max_length=2)
    shared_config: dict[str, Any]


class ComparisonSetUpdateRequest(BaseModel):
    name: str | None = None
    strategy_ids: list[str] | None = Field(default=None, min_length=1, max_length=4)
    benchmarks: list[BenchmarkSpec] | None = Field(default=None, max_length=2)
    shared_config: dict[str, Any] | None = None


@router.get("/strategies/presets", response_model=list[StrategyPreset])
def list_presets() -> list[StrategyPreset]:
    return get_builtin_presets()


@router.post("/strategies/validate", response_model=ValidationResult)
def validate_strategy(payload: ValidateTreeRequest) -> ValidationResult:
    # 驗證策略 AST 結構、自動補齊節點 id，並回傳所需標的與最大 warmup 天數
    try:
        return validate_strategy_tree(payload.tree)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/strategies", response_model=list[StrategyRecord])
def list_strategies(request: Request) -> list[StrategyRecord]:
    return get_ctx(request).db.list_strategies()


@router.post("/strategies", response_model=StrategyRecord, status_code=201)
def create_strategy(payload: StrategyCreateRequest, request: Request) -> StrategyRecord:
    try:
        return get_ctx(request).db.create_strategy(
            name=payload.name,
            description=payload.description,
            tree=payload.tree,
            default_config=payload.default_config,
            tags=payload.tags,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/strategies/{strategy_id}", response_model=StrategyRecord)
def get_strategy(strategy_id: str, request: Request) -> StrategyRecord:
    rec = get_ctx(request).db.get_strategy(strategy_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return rec


@router.put("/strategies/{strategy_id}", response_model=StrategyRecord)
def update_strategy(
    strategy_id: str, payload: StrategyUpdateRequest, request: Request
) -> StrategyRecord:
    # 內建 preset 受資料庫層保護，不可直接修改或刪除
    try:
        rec = get_ctx(request).db.update_strategy(
            strategy_id,
            name=payload.name,
            description=payload.description,
            tree=payload.tree,
            default_config=payload.default_config,
            tags=payload.tags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return rec


@router.delete("/strategies/{strategy_id}")
def delete_strategy(strategy_id: str, request: Request) -> dict[str, bool]:
    try:
        deleted = get_ctx(request).db.delete_strategy(strategy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return {"deleted": True}


@router.get("/comparison-sets", response_model=list[ComparisonSetRecord])
def list_comparison_sets(request: Request) -> list[ComparisonSetRecord]:
    return get_ctx(request).db.list_comparison_sets()


@router.post("/comparison-sets", response_model=ComparisonSetRecord, status_code=201)
def create_comparison_set(
    payload: ComparisonSetCreateRequest, request: Request
) -> ComparisonSetRecord:
    try:
        return get_ctx(request).db.create_comparison_set(
            name=payload.name,
            strategy_ids=payload.strategy_ids,
            benchmarks=[b.model_dump(exclude_none=True) for b in payload.benchmarks],
            shared_config=payload.shared_config,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/comparison-sets/{set_id}", response_model=ComparisonSetRecord)
def get_comparison_set(set_id: str, request: Request) -> ComparisonSetRecord:
    rec = get_ctx(request).db.get_comparison_set(set_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Comparison set not found")
    return rec


@router.put("/comparison-sets/{set_id}", response_model=ComparisonSetRecord)
def update_comparison_set(
    set_id: str, payload: ComparisonSetUpdateRequest, request: Request
) -> ComparisonSetRecord:
    try:
        rec = get_ctx(request).db.update_comparison_set(
            set_id,
            name=payload.name,
            strategy_ids=payload.strategy_ids,
            benchmarks=(
                [b.model_dump(exclude_none=True) for b in payload.benchmarks]
                if payload.benchmarks is not None
                else None
            ),
            shared_config=payload.shared_config,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail="Comparison set not found")
    return rec


@router.delete("/comparison-sets/{set_id}")
def delete_comparison_set(set_id: str, request: Request) -> dict[str, bool]:
    deleted = get_ctx(request).db.delete_comparison_set(set_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Comparison set not found")
    return {"deleted": True}
