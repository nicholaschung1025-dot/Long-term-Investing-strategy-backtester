"""End-to-end FastAPI TestClient integration tests across all backend endpoints."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.provider import DataProvider, FredProvider


class _SyntheticProvider(DataProvider):
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        return self.frames[symbol].copy()


def _make_equity(
    dates: pd.DatetimeIndex,
    start_price: float,
    annual_drift: float,
    osc_amp: float = 0.0,
) -> pd.DataFrame:
    n = len(dates)
    t = np.arange(n, dtype=float)
    trend = start_price * ((1.0 + annual_drift) ** (t / 252.0))
    wave = 1.0 + osc_amp * np.sin(2.0 * np.pi * t / 63.0)
    close = trend * wave
    return pd.DataFrame(
        {
            "Open": close,
            "High": close * 1.005,
            "Low": close * 0.995,
            "Close": close,
            "Adj Close": close,
            "Volume": 1_000_000.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        index=pd.DatetimeIndex(dates, name="Date"),
    )


class _OfflineFredProvider(FredProvider):
    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        return self._fetch_bundled(series_id)


def _create_test_client(tmp_path: Path) -> TestClient:
    dates = pd.bdate_range("2020-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {
            "SPY": _make_equity(dates, 300.0, 0.12, osc_amp=0.06),
            "VTI": _make_equity(dates, 150.0, 0.11, osc_amp=0.05),
            "BND": _make_equity(dates, 80.0, 0.03, osc_amp=0.01),
            "SHY": _make_equity(dates, 85.0, 0.02, osc_amp=0.0),
        }
    )
    app = create_app(
        data_dir=tmp_path,
        provider=provider,
        fred=_OfflineFredProvider(bundled_dir=Path("data_cache/bundled")),
        offline_only=False,
    )
    return TestClient(app)


def test_health_presets_and_validate_ast(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["presets_count"] == 7

    presets = client.get("/api/v1/strategies/presets").json()
    assert len(presets) == 7

    val = client.post("/api/v1/strategies/validate", json={"tree": presets[2]["tree"]})
    assert val.status_code == 200
    assert val.json()["max_warmup_days"] == 200


def test_presets_response_is_gzip_compressed(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    response = client.get(
        "/api/v1/strategies/presets",
        headers={"Accept-Encoding": "gzip"},
    )

    assert response.status_code == 200
    assert len(response.content) > 1000
    assert response.headers.get("content-encoding") == "gzip"
    assert len(response.json()) == 7


def test_comparison_backtest_aligned_dates_and_snapshot_export(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    # Seed cache in offline-safe local synthetic provider
    payload = {
        "strategies": [
            {
                "name": "SPY 100%",
                "tree": {"type": "asset", "symbol": "SPY"},
            },
            {
                "name": "SPY 50d Trend",
                "tree": {
                    "type": "if_else",
                    "combinator": "AND",
                    "conditions": [
                        {
                            "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                            "operator": ">",
                            "right": {"kind": "indicator", "symbol": "SPY", "indicator": "sma", "window": 50},
                        }
                    ],
                    "then_branch": {"type": "asset", "symbol": "SPY"},
                    "else_branch": {"type": "asset", "symbol": "SHY"},
                },
            },
        ],
        "benchmarks": [{"kind": "preset", "value": "classic-60-40"}],
        "config": {
            "start_date": "2020-01-01",
            "end_date": "2023-12-29",
            "initial_capital": 100000.0,
            "inflation_mode": "fixed_rate",
            "fixed_inflation_rate": 0.025,
            "cash_yield_mode": "zero",
            "rebalance": {"calendar": "none", "signal_eval_frequency": "monthly"},
        },
        "save_snapshot": True,
        "title": "SPY vs Trend vs 60/40",
    }

    res = client.post("/api/v1/backtest/run", json=payload)
    assert res.status_code == 200
    data = res.json()
    run_id = data["run_id"]
    assert run_id is not None
    assert len(data["strategies"]) == 2
    assert len(data["benchmarks"]) == 1
    assert data["benchmarks"][0]["name"] == "Classic 60/40"
    # Preset benchmark kept quarterly rebalance -> has REBALANCE ledger entries even though shared config had calendar="none"
    bench_rebal = [
        e for e in data["benchmarks"][0]["simulation"]["ledger"] if e["event_type"] == "REBALANCE"
    ]
    assert len(bench_rebal) > 0
    # Shared aligned date window across all strategies and benchmark
    assert data["strategies"][0]["simulation"]["dates"] == data["benchmarks"][0]["simulation"]["dates"]
    # Active node intervals populated for cross-linking
    assert len(data["strategies"][1]["simulation"]["active_node_intervals"]) >= 1

    # Snapshot retrieval & CSV export
    runs = client.get("/api/v1/runs").json()
    assert len(runs) == 1
    fetched = client.get(f"/api/v1/runs/{run_id}")
    assert fetched.status_code == 200

    csv_resp = client.get(f"/api/v1/runs/{run_id}/export?format=csv")
    assert csv_resp.status_code == 200
    assert "event_type" in csv_resp.text
    assert "INIT" in csv_resp.text


def test_monte_carlo_and_sweep_endpoints(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    tree = {
        "id": "n0",
        "type": "if_else",
        "combinator": "AND",
        "conditions": [
            {
                "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                "operator": ">",
                "right": {"kind": "indicator", "symbol": "SPY", "indicator": "sma", "window": 50},
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }
    cfg = {
        "start_date": "2020-01-01",
        "end_date": "2023-12-29",
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
    }

    mc_resp = client.post(
        "/api/v1/backtest/monte-carlo",
        json={
            "tree": tree,
            "config": cfg,
            "monte_carlo": {"num_simulations": 50, "horizon_years": 10, "random_seed": 42},
        },
    )
    assert mc_resp.status_code == 200
    mc = mc_resp.json()["result"]
    assert len(mc["years"]) == 11
    assert 0.0 <= mc["fire_survival_rate"] <= 100.0

    sweep_resp = client.post(
        "/api/v1/backtest/sweep",
        json={
            "tree": tree,
            "config": cfg,
            "sweep": {
                "axes": [
                    {
                        "target": "ast",
                        "path": "node:n0:conditions[0].right.window",
                        "label": "SMA Window",
                        "values": [20, 50],
                    },
                    {
                        "target": "config",
                        "path": "rebalance.calendar",
                        "label": "Rebalance",
                        "values": ["monthly", "quarterly"],
                    },
                ],
                "metric": "sharpe_ratio",
            },
        },
    )
    assert sweep_resp.status_code == 200
    assert len(sweep_resp.json()["result"]["metrics"]["sharpe_ratio"]) == 2

    too_big = client.post(
        "/api/v1/backtest/sweep",
        json={
            "tree": tree,
            "config": cfg,
            "sweep": {
                "axes": [
                    {
                        "target": "ast",
                        "path": "node:n0:conditions[0].right.window",
                        "label": "SMA",
                        "values": list(range(10, 120, 1)),  # 110 > 100
                    }
                ]
            },
        },
    )
    assert too_big.status_code == 422


def test_csv_upload_lock_refresh_and_reset_flow(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    imp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": "SPY"},
        files={"file": ("spy.csv", b"Date,Close\n2024-01-02,500.0\n", "text/csv")},
    )
    assert imp.status_code == 200
    assert imp.json()["source"] == "csv"

    ref = client.post(
        "/api/v1/data/refresh",
        json={"symbols": ["SPY"], "include_macro": False, "force": True},
    )
    assert ref.status_code == 200
    assert "SPY" in ref.json()["skipped_csv"]

    res = client.delete("/api/v1/data/tickers/SPY/csv")
    assert res.status_code == 200
    assert res.json()["source"] == "yfinance"
