"""FastAPI application factory, health endpoint, CORS, and static SPA serving."""

from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from backend.data.cache import ParquetCacheManager
from backend.data.provider import DataProvider, FredProvider, YFinanceProvider
from backend.engine.ast import get_builtin_presets
from backend.storage.db import Database

from .routes_backtest import router as backtest_router
from .routes_data import AppContext, router as data_router
from .routes_strategies import router as strategies_router

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # echarts-gl (claygl compositor) builds dynamic expressions via new Function().
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-eval'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; "
        "connect-src 'self' http://127.0.0.1:8000 http://localhost:8000 "
        "http://127.0.0.1:5173 http://localhost:5173"
    ),
}


def sanitize_log_path(path: str) -> str:
    """Strip query string and fragment so sensitive params never reach logs."""
    return path.split("?", 1)[0].split("#", 1)[0]


def _origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site", "").lower() != "cross-site"
    try:
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https"):
            return False
        origin_port = parsed.port or (80 if parsed.scheme == "http" else 443)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1", "testserver"):
        return True
    request_scheme = request.url.scheme.lower()
    request_port = request.url.port or (80 if request_scheme == "http" else 443)
    return (
        bool(host)
        and parsed.scheme == request_scheme
        and host == (request.url.hostname or "").lower()
        and origin_port == request_port
    )


class SlidingWindowRateLimiter:
    """Per-client-IP sliding-window limiter keyed by SHA-256 hashed host."""

    def __init__(self, max_requests: int = 120, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client_host: str) -> tuple[bool, int]:
        key = hashlib.sha256(client_host.encode("utf-8")).hexdigest()
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = max(1, math.ceil(self.window_seconds - (now - hits[0])))
                return False, retry_after
            hits.append(now)
            return True, 0


def create_app(
    data_dir: Path | None = None,
    provider: DataProvider | None = None,
    fred: FredProvider | None = None,
    offline_only: bool = False,
    frontend_dist: Path | None = None,
    rate_limit_per_min: int = 120,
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
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=1)

    limiter = SlidingWindowRateLimiter(max_requests=rate_limit_per_min) if rate_limit_per_min > 0 else None

    @app.middleware("http")
    async def security_and_rate_limit(request: Request, call_next):
        unsafe_method = request.method in {"POST", "PUT", "PATCH", "DELETE"}
        if unsafe_method and not _origin_allowed(request):
            response = JSONResponse(
                status_code=403,
                content={"detail": "Cross-origin request rejected"},
            )
        elif (
            limiter is not None
            and not request.app.state.ctx.offline_only
            and request.method == "POST"
            and sanitize_log_path(request.url.path) == "/api/v1/data/refresh"
        ):
            client_host = request.client.host if request.client else "unknown"
            allowed, retry_after = limiter.allow(client_host)
            if not allowed:
                response = JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded"},
                    headers={"Retry-After": str(retry_after)},
                )
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        for header, value in _SECURITY_HEADERS.items():
            response.headers[header] = value
        return response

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

        dist_root = dist.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            if full_path:
                try:
                    candidate = (dist_root / full_path).resolve()
                    serve = candidate.is_relative_to(dist_root) and candidate.is_file()
                except (OSError, ValueError):
                    serve = False
                if serve:
                    return FileResponse(candidate)
            return FileResponse(dist_root / "index.html")

    return app
