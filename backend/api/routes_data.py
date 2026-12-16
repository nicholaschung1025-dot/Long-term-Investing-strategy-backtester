"""Data cache inspection, refresh, and custom CSV override endpoints."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from backend.data.cache import CacheMeta, ParquetCacheManager
from backend.storage.db import Database


@dataclass
class AppContext:
    # 全域共享執行上下文，注入 DB、Parquet 快取管理器與離線開關
    db: Database
    cache_mgr: ParquetCacheManager
    offline_only: bool = False


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


router = APIRouter(prefix="/api/v1/data", tags=["data"])


class RefreshRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    include_macro: bool = True
    force: bool = True


class RefreshResponse(BaseModel):
    refreshed: list[str]
    skipped_csv: list[str]
    errors: dict[str, str]


@router.get("/tickers", response_model=list[CacheMeta])
def list_cached_tickers(request: Request) -> list[CacheMeta]:
    ctx = get_ctx(request)
    return ctx.db.list_cache_meta()


@router.get("/tickers/{symbol}/meta", response_model=CacheMeta)
def get_ticker_meta(symbol: str, request: Request) -> CacheMeta:
    ctx = get_ctx(request)
    meta = ctx.cache_mgr.get_meta(symbol)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"Ticker {symbol.upper()} is not cached")
    return meta


@router.post("/refresh", response_model=RefreshResponse)
def refresh_data(payload: RefreshRequest, request: Request) -> RefreshResponse:
    # 逐檔更新快取；手動匯入的 CSV 標的會被鎖定並跳過自動覆寫
    ctx = get_ctx(request)
    refreshed: list[str] = []
    skipped_csv: list[str] = []
    errors: dict[str, str] = {}

    for raw_sym in payload.symbols:
        sym = raw_sym.strip().upper()
        if not sym or sym == "CASH":
            continue
        try:
            meta = ctx.cache_mgr.get_meta(sym)
            if meta is not None and meta.source == "csv":
                skipped_csv.append(sym)
                continue
            ctx.cache_mgr.refresh_equity(sym, force=payload.force)
            refreshed.append(sym)
        except Exception as exc:  # noqa: BLE001
            errors[sym] = str(exc)

    if payload.include_macro:
        for sid in ("CPIAUCSL", "DTB3"):
            try:
                ctx.cache_mgr.get_macro(sid, force_refresh=payload.force)
                refreshed.append(sid)
            except Exception as exc:  # noqa: BLE001
                errors[sid] = str(exc)

    return RefreshResponse(refreshed=refreshed, skipped_csv=skipped_csv, errors=errors)


@router.post("/import-csv", response_model=CacheMeta)
async def import_csv(
    request: Request,
    symbol: str = Form(...),
    file: UploadFile = File(...),
) -> CacheMeta:
    # 上傳使用者自訂 CSV 並鎖定該 symbol（source="csv"），直到執行 reset_csv_override 才解除
    ctx = get_ctx(request)
    content = await file.read()
    try:
        return ctx.cache_mgr.import_csv(symbol, content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/tickers/{symbol}/csv", response_model=CacheMeta)
def reset_csv_override(symbol: str, request: Request) -> CacheMeta:
    ctx = get_ctx(request)
    try:
        return ctx.cache_mgr.reset_csv_override(symbol)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
