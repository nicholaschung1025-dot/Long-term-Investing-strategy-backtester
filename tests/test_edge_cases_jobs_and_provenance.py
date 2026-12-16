"""Offline edge-case tests for async jobs, cancellation, and provenance boundaries."""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.cache import compute_market_provenance
from backend.data.provider import DataProvider, FredProvider
from backend.engine.ast import AssetNode
from backend.engine.config import BacktestConfig, RebalanceConfig
from backend.engine.indicators import CASH_SYMBOL
from backend.engine.montecarlo import (
    MonteCarloCancelledError,
    MonteCarloRequest,
    _empty_result,
    run_monte_carlo,
)
from backend.engine.simulator import (
    MarketFrame,
    SimulationResult,
    SymbolFrame,
    run_simulation,
)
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


def _wait_for_job(client: TestClient, path: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(path)
        assert response.status_code == 200
        body = response.json()
        if body["status"] in {"done", "error", "cancelled"}:
            return body
        assert body["status"] == "running", body
        assert time.monotonic() < deadline, f"Timed out waiting for {path}: {body}"
        time.sleep(0.01)


def _wait_for_persisted_job(
    db: Database, job_id: str, job_type: str, timeout: float = 10.0
) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        job = db.get_job(job_id, job_type=job_type)
        if job is not None and job.get("status") in {"done", "error", "cancelled"}:
            assert job["status"] == "done", job
            return job
        assert time.monotonic() < deadline, (
            f"Timed out waiting for persisted {job_type} job {job_id}: {job}"
        )
        time.sleep(0.01)


def _symbol_frame(
    dates: pd.DatetimeIndex,
    start_price: float,
    annual_drift: float = 0.10,
    osc_amp: float = 0.05,
) -> SymbolFrame:
    t = np.arange(len(dates), dtype=float)
    close = (
        start_price
        * ((1.0 + annual_drift) ** (t / 252.0))
        * (1.0 + osc_amp * np.sin(2.0 * np.pi * t / 63.0))
    )
    series = pd.Series(close, index=dates, dtype=float)
    return SymbolFrame(
        open=series,
        close=series,
        adj_close=series,
        dividend=pd.Series(0.0, index=dates, dtype=float),
    )


def _market_from_dates(
    dates: pd.DatetimeIndex, symbols: tuple[str, ...] = ("SPY",)
) -> MarketFrame:
    t = np.arange(len(dates), dtype=float)
    return MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={
            symbol: _symbol_frame(
                dates,
                100.0 + 25.0 * index,
                annual_drift=0.08 + 0.01 * index,
            )
            for index, symbol in enumerate(symbols)
        },
        cpi_index=pd.Series((1.0 + 0.02) ** (t / 252.0), index=dates, dtype=float),
        tbill_rate=pd.Series(0.02, index=dates, dtype=float),
    )


def _direct_config(dates: pd.DatetimeIndex) -> BacktestConfig:
    return BacktestConfig(
        start_date=dates[0].strftime("%Y-%m-%d"),
        end_date=dates[-1].strftime("%Y-%m-%d"),
        initial_capital=100000.0,
        inflation_mode="fixed_rate",
        fixed_inflation_rate=0.025,
        cash_yield_mode="zero",
        rebalance=RebalanceConfig(calendar="none", signal_eval_frequency="monthly"),
    )


def _sweep_request(calendars: list[str]) -> SweepRequest:
    return SweepRequest(
        axes=[
            SweepAxis(
                target="config",
                path="rebalance.calendar",
                label="Rebalance",
                values=calendars,
            )
        ],
        metric="sharpe_ratio",
    )


def _upsert_job(
    db: Database,
    job_id: str,
    status: str,
    *,
    job_type: str = "sweep",
    max_jobs: int = 64,
    marker: str | None = None,
) -> None:
    payload: dict[str, object] = {
        "job_id": job_id,
        "status": status,
        "completed": 1 if status != "running" else 0,
        "total": 1,
    }
    if marker is not None:
        payload["marker"] = marker
    db.upsert_job(
        job_id=job_id,
        job_type=job_type,
        status=status,
        completed=1 if status != "running" else 0,
        total=1,
        payload=payload,
        max_jobs=max_jobs,
    )


def test_async_jobs_pruning_preserves_running_and_keeps_latest_terminal(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "jobs.db", tmp_path / "runs")
    _upsert_job(db, "active-running", "running", max_jobs=3)
    terminal_rows = [
        ("terminal-1", "done"),
        ("terminal-2", "error"),
        ("terminal-3", "cancelled"),
        ("terminal-4", "done"),
        ("terminal-5", "error"),
    ]
    for job_id, status in terminal_rows:
        _upsert_job(db, job_id, status, max_jobs=3)

    active = db.get_job("active-running", job_type="sweep")
    assert active is not None
    assert active["status"] == "running"

    assert db.get_job("terminal-1", job_type="sweep") is None
    assert db.get_job("terminal-2", job_type="sweep") is None
    for job_id, status in terminal_rows[2:]:
        job = db.get_job(job_id, job_type="sweep")
        assert job is not None
        assert job["status"] == status


def test_job_type_isolation_between_sweep_and_montecarlo(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "sweep": {
            "axes": [
                {
                    "target": "config",
                    "path": "rebalance.calendar",
                    "label": "Rebalance",
                    "values": ["none"],
                }
            ],
            "metric": "sharpe_ratio",
        },
    }
    created = client.post("/api/v1/backtest/sweep/jobs", json=payload)
    assert created.status_code == 200
    job_id = created.json()["job_id"]

    job = _wait_for_job(client, f"/api/v1/backtest/sweep/jobs/{job_id}")
    assert job["status"] == "done"

    db = client.app.state.ctx.db
    _wait_for_persisted_job(db, job_id, "sweep")
    assert db.get_job(job_id, job_type="montecarlo") is None
    assert db.get_job(job_id, job_type="sweep") is not None
    assert client.get(f"/api/v1/backtest/sweep/jobs/{job_id}").status_code == 200
    assert (
        client.get(f"/api/v1/backtest/montecarlo/jobs/{job_id}").status_code == 404
    )


def test_db_reinit_recovers_only_running_jobs(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    runs_dir = tmp_path / "runs"
    db = Database(db_path, runs_dir)
    _upsert_job(db, "stale-running", "running", marker="stale")
    _upsert_job(db, "finished-done", "done", marker="finished")
    _upsert_job(db, "finished-cancelled", "cancelled", marker="cancelled")

    restarted = Database(db_path, runs_dir)
    stale = restarted.get_job("stale-running", job_type="sweep")
    assert stale is not None
    assert stale["status"] == "error"
    assert "restarted" in stale["error"].lower()

    done = restarted.get_job("finished-done", job_type="sweep")
    assert done is not None
    assert done["status"] == "done"
    assert done["marker"] == "finished"
    assert "error" not in done

    cancelled = restarted.get_job("finished-cancelled", job_type="sweep")
    assert cancelled is not None
    assert cancelled["status"] == "cancelled"
    assert cancelled["marker"] == "cancelled"
    assert "error" not in cancelled


def test_restart_cancel_terminal_sweep_and_montecarlo_jobs_returns_done(
    tmp_path: Path,
) -> None:
    client = _create_test_client(tmp_path)
    sweep_payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "sweep": {
            "axes": [
                {
                    "target": "config",
                    "path": "rebalance.calendar",
                    "label": "Rebalance",
                    "values": ["none"],
                }
            ],
            "metric": "sharpe_ratio",
        },
    }
    sweep_created = client.post("/api/v1/backtest/sweep/jobs", json=sweep_payload)
    assert sweep_created.status_code == 200
    sweep_id = sweep_created.json()["job_id"]
    sweep_job = _wait_for_job(client, f"/api/v1/backtest/sweep/jobs/{sweep_id}")
    assert sweep_job["status"] == "done"

    mc_payload = {
        "tree": _tree_payload(),
        "config": _config(),
        "monte_carlo": {
            "num_simulations": 5,
            "horizon_years": 1,
            "random_seed": 42,
        },
    }
    mc_created = client.post("/api/v1/backtest/montecarlo/jobs", json=mc_payload)
    assert mc_created.status_code == 200
    mc_id = mc_created.json()["job_id"]
    mc_job = _wait_for_job(client, f"/api/v1/backtest/montecarlo/jobs/{mc_id}")
    assert mc_job["status"] == "done"

    db = client.app.state.ctx.db
    _wait_for_persisted_job(db, sweep_id, "sweep")
    _wait_for_persisted_job(db, mc_id, "montecarlo")

    restarted = _create_test_client(tmp_path)
    sweep_cancel = restarted.post(f"/api/v1/backtest/sweep/jobs/{sweep_id}/cancel")
    assert sweep_cancel.status_code == 200
    assert sweep_cancel.json()["status"] == "done"

    mc_cancel = restarted.post(
        f"/api/v1/backtest/montecarlo/jobs/{mc_id}/cancel"
    )
    assert mc_cancel.status_code == 200
    assert mc_cancel.json()["status"] == "done"


def test_eight_thread_concurrent_upsert_job_has_no_sqlite_errors(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "jobs.db", tmp_path / "runs")
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=10.0)
            for iteration in range(5):
                job_id = f"job-{index}-{iteration}"
                _upsert_job(
                    db,
                    job_id,
                    "done",
                    job_type="sweep" if iteration % 2 == 0 else "montecarlo",
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(index,), daemon=True)
        for index in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15.0)

    assert all(not thread.is_alive() for thread in threads)
    operational_errors = [
        error for error in errors if isinstance(error, sqlite3.OperationalError)
    ]
    assert not operational_errors
    assert not errors
    for index in range(8):
        for iteration in range(5):
            assert db.get_job(f"job-{index}-{iteration}") is not None


def test_sweep_1x1_with_workers_reports_single_progress() -> None:
    dates = pd.bdate_range("2020-01-01", periods=300)
    market = _market_from_dates(dates)
    config = _direct_config(dates)
    events: list[tuple[int, int]] = []

    result = run_parameter_sweep(
        AssetNode(symbol="SPY"),
        config,
        lambda symbols, warmup: market,
        _sweep_request(["none"]),
        on_progress=lambda completed, total: events.append((completed, total)),
        max_workers=4,
    )

    assert events == [(1, 1)]
    assert result.best_point is not None
    assert len(result.metrics["sharpe_ratio"]) == 1
    assert len(result.metrics["sharpe_ratio"][0]) == 1


def test_sweep_midflight_cancel_from_progress_raises() -> None:
    dates = pd.bdate_range("2020-01-01", periods=300)
    market = _market_from_dates(dates)
    config = _direct_config(dates)
    cancel_event = threading.Event()
    events: list[tuple[int, int]] = []

    def on_progress(completed: int, total: int) -> None:
        events.append((completed, total))
        cancel_event.set()

    with pytest.raises(SweepCancelledError):
        run_parameter_sweep(
            AssetNode(symbol="SPY"),
            config,
            lambda symbols, warmup: market,
            _sweep_request(["none", "monthly"]),
            on_progress=on_progress,
            max_workers=2,
            cancel_event=cancel_event,
        )

    assert events == [(1, 2)]
    assert cancel_event.is_set()


def test_monte_carlo_empty_simulation_progress_and_finite_result() -> None:
    empty_dates = pd.DatetimeIndex([])
    market = MarketFrame(
        dates=empty_dates,
        effective_start_idx=0,
        symbols={},
        cpi_index=pd.Series(dtype=float),
        tbill_rate=pd.Series(dtype=float),
    )
    sim = SimulationResult(
        dates=[],
        nav_nominal=[],
        nav_real=[],
        twr_daily_returns=[],
        twr_index=[],
        external_cashflows=[],
        weights_history={},
        ledger=[],
        active_node_intervals=[],
        event_markers=[],
        total_contributed=0.0,
        total_withdrawn=0.0,
        gross_dividends=0.0,
        dividend_tax_paid=0.0,
        net_dividends=0.0,
        total_fees_slippage=0.0,
        annualized_turnover=0.0,
    )
    config = BacktestConfig(
        start_date="2020-01-01",
        end_date="2021-01-01",
        inflation_mode="none",
    )
    request = MonteCarloRequest(
        num_simulations=10,
        horizon_years=2,
        initial_capital=12345.0,
        inflation_mode="none",
    )
    events: list[tuple[int, int]] = []

    result = run_monte_carlo(
        sim,
        market,
        config,
        request,
        on_progress=lambda completed, total: events.append((completed, total)),
    )

    assert events == [(1, 1)]
    assert result == _empty_result(request, 12345.0)
    percentile_values = [
        *result.percentiles_nominal.values(),
        *result.percentiles_real.values(),
    ]
    assert all(
        math.isfinite(value)
        for series in percentile_values
        for value in series
    )
    assert all(
        math.isfinite(value)
        for value in (
            result.fire_survival_rate,
            result.median_terminal_nominal,
            result.median_terminal_real,
            result.p10_terminal_real,
        )
    )
    assert result.p10_depletion_year is None
    assert result.median_depletion_year is None
    assert all(
        math.isfinite(bucket["bin_start"]) and math.isfinite(bucket["bin_end"])
        for bucket in result.terminal_histogram
    )


def test_monte_carlo_midflight_cancel_from_progress_raises() -> None:
    dates = pd.bdate_range("2020-01-01", periods=300)
    market = _market_from_dates(dates)
    config = _direct_config(dates)
    sim = run_simulation(AssetNode(symbol="SPY"), config, market)
    request = MonteCarloRequest(
        num_simulations=10,
        horizon_years=1,
        block_size=21,
        random_seed=7,
        initial_capital=100000.0,
        inflation_mode="none",
    )
    cancel_event = threading.Event()
    events: list[tuple[int, int]] = []

    def on_progress(completed: int, total: int) -> None:
        events.append((completed, total))
        cancel_event.set()

    with pytest.raises(MonteCarloCancelledError):
        run_monte_carlo(
            sim,
            market,
            config,
            request,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    assert events == [(1, 12)]
    assert cancel_event.is_set()


def test_compute_provenance_empty_market() -> None:
    market = MarketFrame(
        dates=pd.DatetimeIndex([], name="Date"),
        effective_start_idx=0,
        symbols={},
        cpi_index=pd.Series(dtype=float),
        tbill_rate=pd.Series(dtype=float),
    )

    fingerprint, provenance = compute_market_provenance(market)

    assert re.fullmatch(r"[0-9a-f]{16}", fingerprint)
    assert provenance == {}


def test_compute_provenance_cash_only_excludes_cash() -> None:
    dates = pd.bdate_range("2024-01-01", periods=3)
    market = MarketFrame(
        dates=dates,
        effective_start_idx=0,
        symbols={CASH_SYMBOL: _symbol_frame(dates, 100.0)},
        cpi_index=pd.Series(1.0, index=dates, dtype=float),
        tbill_rate=pd.Series(0.02, index=dates, dtype=float),
    )

    fingerprint, provenance = compute_market_provenance(market)

    assert re.fullmatch(r"[0-9a-f]{16}", fingerprint)
    assert provenance == {}
    assert CASH_SYMBOL not in provenance


def test_compute_provenance_nonfinite_values_hash_deterministically() -> None:
    dates = pd.bdate_range("2024-01-01", periods=3)

    def build_market() -> MarketFrame:
        return MarketFrame(
            dates=dates,
            effective_start_idx=0,
            symbols={
                "SPY": SymbolFrame(
                    open=pd.Series([np.nan, np.inf, -np.inf], index=dates, dtype=float),
                    close=pd.Series([np.inf, np.nan, -np.inf], index=dates, dtype=float),
                    adj_close=pd.Series(
                        [-np.inf, np.inf, np.nan], index=dates, dtype=float
                    ),
                    dividend=pd.Series(
                        [np.nan, np.inf, -np.inf], index=dates, dtype=float
                    ),
                )
            },
            cpi_index=pd.Series([np.nan, np.inf, 1.0], index=dates, dtype=float),
            tbill_rate=pd.Series([-np.inf, np.nan, np.inf], index=dates, dtype=float),
            macro_series={
                "CPI_YOY": pd.Series(
                    [np.inf, -np.inf, np.nan], index=dates, dtype=float
                )
            },
        )

    first_fingerprint, first_provenance = compute_market_provenance(build_market())
    second_fingerprint, second_provenance = compute_market_provenance(build_market())

    assert re.fullmatch(r"[0-9a-f]{16}", first_fingerprint)
    assert first_fingerprint == second_fingerprint
    assert first_provenance == second_provenance
    assert "SPY" in first_provenance


def test_compute_provenance_symbol_insertion_order_independent() -> None:
    dates = pd.bdate_range("2024-01-01", periods=3)

    def build_market(order: list[str]) -> MarketFrame:
        return MarketFrame(
            dates=dates,
            effective_start_idx=0,
            symbols={
                symbol: _symbol_frame(
                    dates, 100.0 if symbol == "SPY" else 200.0, osc_amp=0.0
                )
                for symbol in order
            },
            cpi_index=pd.Series(1.0, index=dates, dtype=float),
            tbill_rate=pd.Series(0.02, index=dates, dtype=float),
            macro_series={
                "CPI_YOY": pd.Series([1.0, 2.0, 3.0], index=dates, dtype=float)
            },
        )

    first_market = build_market(["SPY", "TLT"])
    second_market = build_market(["TLT", "SPY"])
    assert list(first_market.symbols) != list(second_market.symbols)

    first_fingerprint, first_provenance = compute_market_provenance(first_market)
    second_fingerprint, second_provenance = compute_market_provenance(second_market)

    assert re.fullmatch(r"[0-9a-f]{16}", first_fingerprint)
    assert first_fingerprint == second_fingerprint
    assert first_provenance == second_provenance
