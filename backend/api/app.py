"""FastAPI application factory, health endpoint, CORS, and static SPA serving."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.data.cache import ParquetCacheManager
from backend.data.provider import DataProvider, FredProvider, YFinanceProvider
from backend.engine.ast import get_builtin_presets
from backend.storage.db import Database

from .routes_backtest import router as backtest_router
from .routes_data import AppContext, router as data_router
from .routes_strategies import router as strategies_router

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def create_app(
    data_dir: Path | None = None,
    provider: DataProvider | None = None,
    fred: FredProvider | None = None,
    offline_only: bool = False,
    frontend_dist: Path | None = None,
) -> FastAPI:
    # 以專案根目錄錨定預設快取與前端靜態路徑，避免從其他工作目錄啟動時找不到檔案
    root = Path(data_dir) if data_dir is not None else PROJECT_ROOT / "data_cache"
    root.mkdir(parents=True, exist_ok=True)

    # 初始化 SQLite 資料庫與 Parquet 市場／總經快取管理器
    db = Database(root / "backtester.db", root / "runs")
    cache_mgr = ParquetCacheManager(
        root,
        provider or YFinanceProvider(),
        fred or FredProvider(bundled_dir=PROJECT_ROOT / "data_cache" / "bundled"),
        meta_reader=db.get_cache_meta,
        meta_writer=db.upsert_cache_meta,
        meta_lister=db.list_cache_meta,
    )

    app = FastAPI(title="FOLIO // Long-Term Strategy Backtester", version="0.1.0")
    app.state.ctx = AppContext(db=db, cache_mgr=cache_mgr, offline_only=offline_only)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/v1/health")
    def health(request: Request) -> dict[str, object]:
        ctx: AppContext = request.app.state.ctx
        return {
            "status": "ok",
            "offline_only": ctx.offline_only,
            "cache_count": len(ctx.db.list_cache_meta()),
            "presets_count": len(get_builtin_presets()),
        }

    # 掛載資料、策略與回測 API 路由
    app.include_router(data_router)
    app.include_router(strategies_router)
    app.include_router(backtest_router)

    # 若 frontend/dist 已編譯完成，掛載靜態資源並設定 SPA fallback 路由
    dist = Path(frontend_dist) if frontend_dist is not None else PROJECT_ROOT / "frontend" / "dist"
    if dist.exists() and (dist / "index.html").exists():
        assets_dir = dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app
