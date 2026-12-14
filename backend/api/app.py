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


def create_app(
    data_dir: Path | None = None,
    provider: DataProvider | None = None,
    fred: FredProvider | None = None,
    offline_only: bool = False,
    frontend_dist: Path | None = None,
) -> FastAPI:
    root = Path(data_dir) if data_dir is not None else Path("data_cache")
    root.mkdir(parents=True, exist_ok=True)

    db = Database(root / "backtester.db", root / "runs")
    cache_mgr = ParquetCacheManager(
        root,
        provider or YFinanceProvider(),
        fred or FredProvider(bundled_dir=Path("data_cache/bundled")),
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

    app.include_router(data_router)
    app.include_router(strategies_router)
    app.include_router(backtest_router)

    dist = Path(frontend_dist) if frontend_dist is not None else Path("frontend/dist")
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
