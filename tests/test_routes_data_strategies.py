"""Router tests for /api/v1/data, /api/v1/strategies, and /api/v1/comparison-sets."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routes_data import AppContext, router as data_router
from backend.api.routes_strategies import router as strategies_router
from backend.data.cache import ParquetCacheManager
from backend.data.provider import DataProvider, FredProvider
from backend.engine.config import BacktestConfig
from backend.storage.db import Database


class _StubProvider(DataProvider):
    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        idx = pd.bdate_range("2024-01-01", periods=5, name="Date")
        return pd.DataFrame(
            {
                "Open": 100.0,
                "High": 100.0,
                "Low": 100.0,
                "Close": 100.0,
                "Adj Close": 100.0,
                "Volume": 1000.0,
                "Dividends": 0.0,
                "Stock Splits": 0.0,
            },
            index=idx,
        )


def _client(tmp_path: Path) -> TestClient:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    cache_mgr = ParquetCacheManager(
        tmp_path,
        _StubProvider(),
        FredProvider(bundled_dir=Path("data_cache/bundled")),
        meta_reader=db.get_cache_meta,
        meta_writer=db.upsert_cache_meta,
        meta_lister=db.list_cache_meta,
    )
    app = FastAPI()
    app.state.ctx = AppContext(db=db, cache_mgr=cache_mgr, offline_only=False)
    app.include_router(data_router)
    app.include_router(strategies_router)
    return TestClient(app)


def test_presets_validate_and_strategy_comparison_crud(tmp_path: Path) -> None:
    client = _client(tmp_path)

    presets = client.get("/api/v1/strategies/presets")
    assert presets.status_code == 200
    assert len(presets.json()) == 6

    valid = client.post(
        "/api/v1/strategies/validate",
        json={"tree": {"type": "asset", "symbol": "spy"}},
    )
    assert valid.status_code == 200
    assert valid.json()["tree"]["id"] == "n0"
    assert valid.json()["symbols"] == ["SPY"]

    invalid = client.post(
        "/api/v1/strategies/validate",
        json={
            "tree": {
                "type": "weight",
                "method": "specified",
                "weights": [0.7, 0.5],
                "children": [
                    {"type": "asset", "symbol": "SPY"},
                    {"type": "asset", "symbol": "BND"},
                ],
            }
        },
    )
    assert invalid.status_code == 422

    cfg = BacktestConfig(start_date="2020-01-01", end_date="2024-12-31").model_dump()
    created = client.post(
        "/api/v1/strategies",
        json={
            "name": "Custom VTI",
            "tree": {"type": "asset", "symbol": "VTI"},
            "default_config": cfg,
        },
    )
    assert created.status_code == 201
    sid = created.json()["id"]

    comp = client.post(
        "/api/v1/comparison-sets",
        json={
            "name": "VTI vs 60/40",
            "strategy_ids": [sid, "classic-60-40"],
            "benchmarks": [{"kind": "ticker", "value": "SPY"}],
            "shared_config": cfg,
        },
    )
    assert comp.status_code == 201
    cid = comp.json()["id"]
    assert len(client.get("/api/v1/comparison-sets").json()) == 1
    assert client.delete(f"/api/v1/comparison-sets/{cid}").status_code == 200
    assert client.delete(f"/api/v1/strategies/{sid}").status_code == 200


def test_csv_import_lock_refresh_and_reset(tmp_path: Path) -> None:
    client = _client(tmp_path)
    csv_bytes = b"Date,Close\n2024-01-02,250.0\n2024-01-03,255.0\n"
    imp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": "SPY"},
        files={"file": ("spy.csv", csv_bytes, "text/csv")},
    )
    assert imp.status_code == 200
    assert imp.json()["source"] == "csv"

    ref = client.post(
        "/api/v1/data/refresh",
        json={"symbols": ["SPY"], "include_macro": False, "force": True},
    )
    assert ref.status_code == 200
    assert "SPY" in ref.json()["skipped_csv"]

    reset = client.delete("/api/v1/data/tickers/SPY/csv")
    assert reset.status_code == 200
    assert reset.json()["source"] == "yfinance"
