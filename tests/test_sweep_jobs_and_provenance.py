"""Offline tests for sweep parallelism/jobs and market provenance snapshots."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.cache import ParquetCacheManager, align_market_frame
from backend.data.provider import DataProvider, FredProvider
from backend.engine.ast import AssetNode, Condition, IfElseNode, IndicatorOperand
from backend.engine.config import BacktestConfig, RebalanceConfig
from backend.engine.montecarlo import (
    MonteCarloCancelledError,
    MonteCarloRequest,
    run_monte_carlo,
)
from backend.engine.simulator import MarketFrame, SymbolFrame, run_simulation
from backend.engine.sweep import (
    SweepAxis,
    SweepCancelledError,
    SweepRequest,
    run_parameter_sweep,
)
from backend.storage.db import Database


class _SyntheticProvider(DataProvider):
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        return self.frames[symbol].copy()


class _OfflineFredProvider(FredProvider):
    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        return self._fetch_bundled(series_id)


def _offline_fred() -> _OfflineFredProvider:
    return _OfflineFredProvider(bundled_dir=Path("data_cache/bundled"))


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


def _config(**overrides: object) -> dict[str, object]:
    cfg: dict[str, object] = {
        "start_date": "2020-01-01",
        "end_date": "2023-12-29",
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "rebalance": {"calendar": "none", "signal_eval_frequency": "monthly"},
    }
    cfg.update(overrides)
    return cfg


def _tree_payload() -> dict[str, object]:
    return {
        "id": "n0",
        "type": "if_else",
        "conditions": [
            {
                "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                "operator": ">",
                "right": {
                    "kind": "indicator",
                    "symbol": "SPY",
                    "indicator": "sma",
                    "window": 50,
                },
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }


def _create_test_client(data_dir: Path) -> TestClient:
    dates = pd.bdate_range("2020-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {
            "SPY": _make_equity(dates, 300.0, 0.12, osc_amp=0.06),
            "VTI": _make_equity(dates, 150.0, 0.11, osc_amp=0.05),
            "BND": _make_equity(dates, 80.0, 0.03, osc_amp=0.01),
            "SHY": _make_equity(dates, 85.0, 0.02),
        }
    )
    app = create_app(
        data_dir=data_dir,
        provider=provider,
        fred=_offline_fred(),
        offline_only=False,
    )
    return TestClient(app)


def test_parallel_sweep_parity_and_progress(tmp_path: Path) -> None:
    dates = pd.bdate_range("2020-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {
            "SPY": _make_equity(dates, 300.0, 0.12, osc_amp=0.06),
            "SHY": _make_equity(dates, 85.0, 0.02),
        }
    )
    cache_mgr = ParquetCacheManager(
        cache_dir=tmp_path / "cache",
        provider=provider,
        fred=_offline_fred(),
    )
    for symbol in ("SPY", "SHY"):
        assert cache_mgr.refresh_equity(symbol, force=True) is not None

    market, _ = align_market_frame(
        symbols=["SPY", "SHY"],
        start_date="2020-01-01",
        end_date="2023-12-29",
        warmup_days=50,
        inflation_mode="fixed_rate",
        fixed_inflation_rate=0.025,
        cash_yield_mode="zero",
        cache_mgr=cache_mgr,
        offline_only=True,
    )
    tree = IfElseNode(
        id="n0",
        conditions=[
            Condition(
                left=IndicatorOperand(symbol="SPY", indicator="price"),
                operator=">",
                right=IndicatorOperand(symbol="SPY", indicator="sma", window=20),
            )
        ],
        then_branch=AssetNode(symbol="SPY"),
        else_branch=AssetNode(symbol="SHY"),
    )
    config = BacktestConfig(
        start_date="2020-01-01",
        end_date="2023-12-29",
        inflation_mode="fixed_rate",
        fixed_inflation_rate=0.025,
        cash_yield_mode="zero",
        rebalance=RebalanceConfig(calendar="none", signal_eval_frequency="monthly"),
    )
    request = SweepRequest(
        axes=[
            SweepAxis(
                target="ast",
                path="node:n0:conditions[0].right.window",
                label="SMA",
                values=[20, 50],
            ),
            SweepAxis(
                target="config",
                path="rebalance.calendar",
                label="Rebalance",
                values=["none", "monthly"],
            ),
        ],
        metric="sharpe_ratio",
    )

    def run(max_workers: int):
        events: list[tuple[int, int]] = []
        result = run_parameter_sweep(
            tree,
            config,
            lambda symbols, warmup: market,
            request,
            on_progress=lambda completed, total: events.append((completed, total)),
            max_workers=max_workers,
        )
        return result, events

    serial, serial_events = run(1)
    parallel, parallel_events = run(4)

    assert set(parallel.metrics) == set(serial.metrics)
    for key, expected_matrix in serial.metrics.items():
        actual_matrix = parallel.metrics[key]
        assert len(actual_matrix) == len(expected_matrix)
        for actual_row, expected_row in zip(actual_matrix, expected_matrix):
            assert actual_row == pytest.approx(expected_row, rel=1e-9, abs=1e-9)
    assert parallel.best_point == serial.best_point
    assert parallel.best_point is not None

    total = 4
    for events in (serial_events, parallel_events):
        assert events[-1] == (total, total)
        assert len(events) == total
        assert all(total_value == total for _, total_value in events)
        completed_values = [completed for completed, _ in events]
        assert all(
            later > earlier
            for earlier, later in zip(completed_values, completed_values[1:])
        )


def test_async_sweep_job_lifecycle_and_validation(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "sweep": {
            "axes": [
                {
                    "target": "ast",
                    "path": "node:n0:conditions[0].right.window",
                    "label": "SMA",
                    "values": [20, 50],
                },
                {
                    "target": "config",
                    "path": "rebalance.calendar",
                    "label": "Rebalance",
                    "values": ["none", "monthly"],
                },
            ],
            "metric": "sharpe_ratio",
        },
    }

    created = client.post("/api/v1/backtest/sweep/jobs", json=payload)
    assert created.status_code == 200
    created_body = created.json()
    job_id = created_body["job_id"]
    assert job_id
    assert created_body["total"] == 4

    deadline = time.monotonic() + 20.0
    while True:
        poll = client.get(f"/api/v1/backtest/sweep/jobs/{job_id}")
        assert poll.status_code == 200
        job = poll.json()
        if job["status"] == "done":
            break
        assert job["status"] == "running", job
        assert time.monotonic() < deadline, f"Sweep job timed out: {job}"
        time.sleep(0.01)

    assert job["completed"] == job["total"] == 4
    assert job["result"] is not None
    assert job["result"]["best_point"] is not None

    sync = client.post("/api/v1/backtest/sweep", json=payload)
    assert sync.status_code == 200
    assert job["result"]["best_point"] == sync.json()["result"]["best_point"]

    missing = client.get("/api/v1/backtest/sweep/jobs/nonexistent-id")
    assert missing.status_code == 404

    too_big = {
        **payload,
        "sweep": {
            **payload["sweep"],
            "axes": [
                {
                    "target": "ast",
                    "path": "node:n0:conditions[0].right.window",
                    "label": "SMA",
                    "values": list(range(1, 102)),
                }
            ],
        },
    }
    assert client.post("/api/v1/backtest/sweep/jobs", json=too_big).status_code == 422

    invalid_field = {
        **payload,
        "sweep": {
            **payload["sweep"],
            "axes": [
                {
                    **payload["sweep"]["axes"][0],
                    "unexpected_grid_field": True,
                }
            ],
        },
    }
    assert (
        client.post("/api/v1/backtest/sweep/jobs", json=invalid_field).status_code
        == 422
    )


def test_market_provenance_fingerprint_and_snapshot_persistence(
    tmp_path: Path,
) -> None:
    dates = pd.bdate_range("2020-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {"SPY": _make_equity(dates, 300.0, 0.12, osc_amp=0.06)}
    )
    cache_mgr = ParquetCacheManager(
        cache_dir=tmp_path / "direct_cache",
        provider=provider,
        fred=_offline_fred(),
    )
    assert cache_mgr.refresh_equity("SPY", force=True) is not None

    align_kwargs = {
        "symbols": ["SPY"],
        "start_date": "2020-01-01",
        "end_date": "2023-12-29",
        "warmup_days": 30,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "cache_mgr": cache_mgr,
        "offline_only": True,
    }
    _, first_notice = align_market_frame(**align_kwargs)
    assert first_notice.data_fingerprint is not None
    assert re.fullmatch(r"[0-9a-f]{16}", first_notice.data_fingerprint)
    assert "SPY" in first_notice.symbol_provenance
    assert first_notice.symbol_provenance["SPY"]

    _, repeat_notice = align_market_frame(**align_kwargs)
    assert repeat_notice.data_fingerprint == first_notice.data_fingerprint

    provider.frames["SPY"].loc[dates[len(dates) // 2], "Close"] *= 1.05
    assert cache_mgr.refresh_equity("SPY", force=True) is not None
    _, mutated_notice = align_market_frame(**align_kwargs)
    assert mutated_notice.data_fingerprint != first_notice.data_fingerprint

    client = _create_test_client(tmp_path / "api")
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": "SPY Buy & Hold", "tree": {"type": "asset", "symbol": "SPY"}}
            ],
            "config": _config(),
            "save_snapshot": True,
            "title": "Provenance Snapshot",
        },
    )
    assert response.status_code == 200
    response_body = response.json()
    run_id = response_body["run_id"]
    assert run_id
    notice = response_body["alignment_notice"]
    fingerprint = notice["data_fingerprint"]
    provenance = notice["symbol_provenance"]
    assert re.fullmatch(r"[0-9a-f]{16}", fingerprint)
    assert "SPY" in provenance

    runs = client.get("/api/v1/runs")
    assert runs.status_code == 200
    summary = next(item["summary"] for item in runs.json() if item["id"] == run_id)
    assert summary["data_fingerprint"] == fingerprint
    assert summary["symbol_provenance"] == provenance

    detail = client.get(f"/api/v1/runs/{run_id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["summary"]["data_fingerprint"] == fingerprint
    assert detail_body["summary"]["symbol_provenance"] == provenance


def test_monte_carlo_progress_seed_parity_and_cancel() -> None:
    dates = pd.bdate_range("2015-01-01", periods=300)
    close = pd.Series(
        100.0 * np.cumprod(np.full(len(dates), 1.0004)), index=dates, dtype=float
    )
    frame = SymbolFrame(
        open=close,
        close=close,
        adj_close=close,
        dividend=pd.Series(0.0, index=dates, dtype=float),
    )
    market = MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={"SPY": frame},
        cpi_index=pd.Series(
            np.cumprod(np.full(len(dates), (1.0 + 0.02) ** (1.0 / 252.0))),
            index=dates,
            dtype=float,
        ),
        tbill_rate=pd.Series(0.02, index=dates, dtype=float),
    )
    config = BacktestConfig(
        start_date="2015-01-01",
        end_date=str(dates[-1].date()),
        inflation_mode="fixed_rate",
        fixed_inflation_rate=0.025,
        cash_yield_mode="zero",
        rebalance=RebalanceConfig(calendar="none", signal_eval_frequency="monthly"),
    )
    sim = run_simulation(AssetNode(symbol="SPY"), config, market)
    req = MonteCarloRequest(
        num_simulations=20,
        horizon_years=2,
        block_size=21,
        random_seed=7,
        initial_capital=100000.0,
        inflation_mode="none",
    )

    events: list[tuple[int, int]] = []
    seeded = run_monte_carlo(
        sim, market, config, req, on_progress=lambda c, t: events.append((c, t))
    )
    baseline = run_monte_carlo(sim, market, config, req)
    steps = req.horizon_years * 12
    assert events[-1] == (steps, steps)
    assert seeded.percentiles_nominal == baseline.percentiles_nominal
    assert seeded.percentiles_real == baseline.percentiles_real
    assert seeded.median_terminal_nominal == baseline.median_terminal_nominal

    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(MonteCarloCancelledError):
        run_monte_carlo(sim, market, config, req, cancel_event=cancel_event)


def test_parameter_sweep_pre_set_cancel_event_raises() -> None:
    cancel_event = threading.Event()
    cancel_event.set()
    request = SweepRequest(
        axes=[
            SweepAxis(
                target="config",
                path="rebalance.calendar",
                label="Rebalance",
                values=["none"],
            )
        ],
        metric="sharpe_ratio",
    )

    def _unexpected_loader(symbols: list[str], warmup: int) -> MarketFrame:
        pytest.fail("market loader must not run when already cancelled")

    with pytest.raises(SweepCancelledError):
        run_parameter_sweep(
            AssetNode(symbol="SPY"),
            BacktestConfig(
                start_date="2020-01-01",
                end_date="2023-12-29",
            ),
            _unexpected_loader,
            request,
            cancel_event=cancel_event,
        )


def test_monte_carlo_job_lifecycle_and_unknown_job_404(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "monte_carlo": {
            "num_simulations": 10,
            "horizon_years": 1,
            "random_seed": 42,
        },
    }

    created = client.post("/api/v1/backtest/montecarlo/jobs", json=payload)
    assert created.status_code == 200
    job_id = created.json()["job_id"]
    assert job_id

    deadline = time.monotonic() + 20.0
    while True:
        poll = client.get(f"/api/v1/backtest/montecarlo/jobs/{job_id}")
        assert poll.status_code == 200
        job = poll.json()
        if job["status"] == "done":
            break
        assert job["status"] == "running", job
        assert time.monotonic() < deadline, f"Monte Carlo job timed out: {job}"
        time.sleep(0.01)

    assert job["completed"] == job["total"] == 12
    assert job["result"] is not None
    assert job["result"]["years"] == [0, 1]
    assert job["result"]["terminal_histogram"]

    missing = client.get("/api/v1/backtest/montecarlo/jobs/nonexistent-id")
    assert missing.status_code == 404


def test_job_cancel_endpoints_and_unknown_ids(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    assert (
        client.post(
            "/api/v1/backtest/montecarlo/jobs/nonexistent-id/cancel"
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/backtest/sweep/jobs/nonexistent-id/cancel"
        ).status_code
        == 404
    )

    mc_payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "monte_carlo": {
            "num_simulations": 100,
            "horizon_years": 3,
            "random_seed": 42,
        },
    }
    mc_created = client.post("/api/v1/backtest/montecarlo/jobs", json=mc_payload)
    assert mc_created.status_code == 200
    mc_job_id = mc_created.json()["job_id"]
    mc_cancel = client.post(
        f"/api/v1/backtest/montecarlo/jobs/{mc_job_id}/cancel"
    )
    assert mc_cancel.status_code == 200
    assert mc_cancel.json()["status"] in {"running", "cancelled", "done"}

    sweep_payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "sweep": {
            "axes": [
                {
                    "target": "ast",
                    "path": "node:n0:conditions[0].right.window",
                    "label": "SMA",
                    "values": [20, 50],
                }
            ],
            "metric": "sharpe_ratio",
        },
    }
    sweep_created = client.post("/api/v1/backtest/sweep/jobs", json=sweep_payload)
    assert sweep_created.status_code == 200
    sweep_job_id = sweep_created.json()["job_id"]
    sweep_cancel = client.post(f"/api/v1/backtest/sweep/jobs/{sweep_job_id}/cancel")
    assert sweep_cancel.status_code == 200
    assert sweep_cancel.json()["status"] in {"running", "cancelled", "done"}


def test_persisted_sweep_job_survives_restart(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "sweep": {
            "axes": [
                {
                    "target": "ast",
                    "path": "node:n0:conditions[0].right.window",
                    "label": "SMA",
                    "values": [20, 50],
                }
            ],
            "metric": "sharpe_ratio",
        },
    }
    created = client.post("/api/v1/backtest/sweep/jobs", json=payload)
    assert created.status_code == 200
    job_id = created.json()["job_id"]

    deadline = time.monotonic() + 20.0
    while True:
        poll = client.get(f"/api/v1/backtest/sweep/jobs/{job_id}")
        assert poll.status_code == 200
        job = poll.json()
        if job["status"] == "done":
            break
        assert job["status"] == "running", job
        assert time.monotonic() < deadline, f"Sweep job timed out: {job}"
        time.sleep(0.01)

    restarted = _create_test_client(tmp_path)
    persisted = restarted.get(f"/api/v1/backtest/sweep/jobs/{job_id}")
    assert persisted.status_code == 200
    body = persisted.json()
    assert body["status"] == "done"
    assert body["result"] is not None
    assert body["result"]["best_point"] is not None


def test_stale_running_job_recovered_on_db_init(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    runs_dir = tmp_path / "runs"
    db = Database(db_path, runs_dir)
    db.upsert_job(
        job_id="stale-job",
        job_type="sweep",
        status="running",
        completed=0,
        total=4,
        payload={
            "job_id": "stale-job",
            "status": "running",
            "completed": 0,
            "total": 4,
        },
    )

    restarted_db = Database(db_path, runs_dir)
    recovered = restarted_db.get_job("stale-job", job_type="sweep")
    assert recovered is not None
    assert recovered["status"] == "error"
    assert "restarted" in recovered["error"].lower()
