"""Regression tests for second batch of validated bug fixes."""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.routes_backtest import (
    MAX_SWEEP_JOBS,
    _JobEntry,
    _register_job,
)
from backend.data.cache import align_market_frame
from backend.engine.indicators import compute_indicator


def _equity_frame(dates: pd.DatetimeIndex) -> pd.DataFrame:
    t = np.arange(len(dates), dtype=float)
    close = 100.0 * (1.05 ** (t / 252.0))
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
        index=dates,
    )


class _FakeCacheManager:
    def __init__(self, dtb3: pd.Series) -> None:
        self._dtb3 = dtb3

    def get_equity(self, symbol: str, end_date: str | None = None, offline_only: bool = False) -> pd.DataFrame:
        return _equity_frame(pd.bdate_range("2024-01-02", "2024-01-15"))

    def get_macro(self, series_id: str, offline_only: bool = False, force_refresh: bool = False):
        if series_id == "DTB3":
            return self._dtb3.copy(), False
        return pd.Series([1.0], index=pd.to_datetime(["2024-01-01"])), False


def test_tbill_alignment_sorts_by_date_not_rate() -> None:
    dtb3 = pd.Series(
        [1.0, 5.0],
        index=pd.to_datetime(["2024-01-01", "2024-02-01"]),
        dtype=float,
    )
    frame, _ = align_market_frame(
        symbols=["SPY"],
        start_date="2024-01-02",
        end_date="2024-01-15",
        warmup_days=0,
        inflation_mode="none",
        fixed_inflation_rate=0.0,
        cash_yield_mode="zero",
        cache_mgr=_FakeCacheManager(dtb3),  # type: ignore[arg-type]
        offline_only=False,
        macro_series=[],
        fx_enabled=False,
    )
    # Jan 2..Jan 15 must carry the last known Jan 1 rate (1.0% => 0.01), not the Feb 1 rate.
    assert frame.tbill_rate.max() == pytest.approx(0.01)
    assert frame.tbill_rate.min() == pytest.approx(0.01)


def test_weekly_volatility_annualizes_with_52_periods() -> None:
    dates = pd.date_range("2024-01-05", periods=10, freq="W-FRI")
    prices = pd.Series(np.linspace(100.0, 130.0, len(dates)), index=dates, dtype=float)
    result = compute_indicator(prices, "volatility", 3, timeframe="weekly")
    weekly_returns = prices.pct_change()
    expected = weekly_returns.rolling(3, min_periods=3).std(ddof=1).iloc[-1] * math.sqrt(52.0)
    assert result.iloc[-1] == pytest.approx(expected)
    wrong_daily_scale = weekly_returns.rolling(3, min_periods=3).std(ddof=1).iloc[-1] * math.sqrt(252.0)
    assert not math.isclose(result.iloc[-1], wrong_daily_scale, rel_tol=1e-3)


def test_import_csv_rejects_oversized_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.api.routes_data as routes_data

    monkeypatch.setattr(routes_data, "MAX_CSV_UPLOAD_BYTES", 20)
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app)
    content = b"Date,Close\n2024-01-02,250.0\n2024-01-03,255.0\n"
    assert len(content) > 20
    resp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": "SPY"},
        files={"file": ("spy.csv", content, "text/csv")},
    )
    assert resp.status_code == 413
    assert list((tmp_path / "data").rglob("*.parquet")) == []


def _dummy_status(job_id: str, status: str = "running"):
    from backend.api.routes_backtest import MonteCarloJobStatus

    return MonteCarloJobStatus(job_id=job_id, status=status, completed=0, total=1)


def test_register_job_does_not_evict_running_jobs() -> None:
    store = {"lock": threading.Lock(), "jobs": OrderedDict()}
    for i in range(MAX_SWEEP_JOBS):
        store["jobs"][f"job-{i}"] = _JobEntry(_dummy_status(f"job-{i}", "running"))
    with pytest.raises(HTTPException) as exc_info:
        _register_job(store, "new-job", _dummy_status("new-job", "running"))
    assert exc_info.value.status_code == 503
    assert len(store["jobs"]) == MAX_SWEEP_JOBS
    assert all(entry.status.job_id in store["jobs"] for entry in store["jobs"].values())

    store["jobs"]["job-0"].status.status = "done"
    entry, snapshot = _register_job(store, "new-job", _dummy_status("new-job", "running"))
    assert snapshot.job_id == "new-job"
    assert "job-0" not in store["jobs"]
    assert "new-job" in store["jobs"]


def test_whitespace_benchmark_returns_422_not_500(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "SPY", "tree": {"type": "asset", "symbol": "SPY"}}],
            "benchmarks": [{"kind": "ticker", "value": " "}],
            "config": {
                "start_date": "2020-01-02",
                "end_date": "2021-12-31",
            },
        },
    )
    assert resp.status_code == 422
