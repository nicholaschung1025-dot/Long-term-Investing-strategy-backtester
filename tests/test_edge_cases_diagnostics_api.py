"""Offline edge-case tests for execution diagnostics, monthly returns, rate limiting, and API boundaries."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import backend.api.app as app_module
from backend.api.app import (
    SlidingWindowRateLimiter,
    create_app,
    sanitize_log_path,
)
from backend.data.provider import DataProvider, FredProvider
from backend.engine.config import BacktestConfig
from backend.engine.metrics import compute_monthly_returns
from backend.engine.simulator import _PortfolioState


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


def _offline_fred() -> _OfflineFredProvider:
    return _OfflineFredProvider(bundled_dir=Path("data_cache/bundled"))


def _create_test_client(
    tmp_path: Path, rate_limit_per_min: int = 120
) -> TestClient:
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
        fred=_offline_fred(),
        offline_only=False,
        rate_limit_per_min=rate_limit_per_min,
    )
    return TestClient(app)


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


def _sim_config(**overrides: object) -> BacktestConfig:
    cfg: dict[str, object] = {
        "start_date": "2020-01-01",
        "end_date": "2020-01-31",
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.025,
        "cash_yield_mode": "zero",
        "share_granularity": "fractional",
        "friction": {
            "slippage_bps": 0.0,
            "commission_flat": 0.0,
            "commission_bps": 0.0,
        },
        "rebalance": {"calendar": "none", "signal_eval_frequency": "monthly"},
    }
    cfg.update(overrides)
    return BacktestConfig.model_validate(cfg)


def _rebalance_state(config: BacktestConfig) -> _PortfolioState:
    state = _PortfolioState(config=config)
    state.strategic_cash = config.initial_capital
    return state


# ---------------------------------------------------------------------------
# ExecutionDiagnostics boundaries
# ---------------------------------------------------------------------------


def test_fractional_tiny_capital_never_records_blocked_entry() -> None:
    config = _sim_config(
        share_granularity="fractional",
        initial_capital=1.0,
    )
    state = _rebalance_state(config)
    state.execute_rebalance({"SPY": 1.0}, {"SPY": 500.0}, "2020-01-02", "INIT")

    assert state.diagnostics.blocked_entries == 0
    assert state.diagnostics.min_required_capital is None
    assert state.diagnostics.blocked_symbols == []


def test_integer_zero_capital_and_exact_threshold_boundary() -> None:
    zero_config = _sim_config(
        share_granularity="integer",
        initial_capital=0.0,
    )
    zero_state = _rebalance_state(zero_config)
    zero_state.execute_rebalance({"SPY": 1.0}, {"SPY": 100.0}, "2020-01-02", "INIT")
    assert zero_state.diagnostics.blocked_entries == 0
    assert zero_state.diagnostics.min_required_capital is None
    assert zero_state.diagnostics.blocked_symbols == []

    friction = {
        "slippage_bps": 100.0,
        "commission_flat": 1.0,
        "commission_bps": 0.0,
    }
    short_config = _sim_config(
        share_granularity="integer",
        initial_capital=101.99,
        friction=friction,
    )
    short_state = _rebalance_state(short_config)
    short_state.execute_rebalance({"SPY": 1.0}, {"SPY": 100.0}, "2020-01-02", "INIT")
    assert short_state.diagnostics.blocked_entries == 1
    assert short_state.diagnostics.min_required_capital == pytest.approx(102.0)
    assert short_state.diagnostics.blocked_symbols == ["SPY"]
    assert short_state.shares.get("SPY", 0.0) == 0.0

    exact_config = _sim_config(
        share_granularity="integer",
        initial_capital=102.0,
        friction=friction,
    )
    exact_state = _rebalance_state(exact_config)
    exact_state.execute_rebalance({"SPY": 1.0}, {"SPY": 100.0}, "2020-01-02", "INIT")
    assert exact_state.diagnostics.blocked_entries == 0
    assert exact_state.diagnostics.min_required_capital is None
    assert exact_state.diagnostics.blocked_symbols == []
    assert exact_state.shares["SPY"] == pytest.approx(1.0)


def test_multi_symbol_integer_blocking_dedupes_and_reports_minimum_cost() -> None:
    config = _sim_config(
        share_granularity="integer",
        initial_capital=300.0,
        friction={
            "slippage_bps": 0.0,
            "commission_flat": 0.0,
            "commission_bps": 0.0,
        },
    )
    state = _rebalance_state(config)
    prices = {"AAA": 600.0, "BBB": 400.0}
    weights = {"AAA": 0.5, "BBB": 0.5}

    state.execute_rebalance(weights, prices, "2020-01-02", "INIT")
    state.execute_rebalance(weights, prices, "2020-01-03", "REBALANCE")

    assert state.diagnostics.blocked_symbols == ["AAA", "BBB"]
    assert state.diagnostics.blocked_entries == 4
    assert state.diagnostics.min_required_capital == pytest.approx(400.0)


# ---------------------------------------------------------------------------
# compute_monthly_returns boundaries
# ---------------------------------------------------------------------------


def test_compute_monthly_returns_empty_boundaries() -> None:
    assert compute_monthly_returns(pd.DatetimeIndex([]), pd.Series(dtype=float)) == []
    assert (
        compute_monthly_returns(
            pd.DatetimeIndex(["2020-01-02"]),
            pd.Series([float("nan")]),
        )
        == []
    )


def test_compute_monthly_returns_single_bar_and_all_zero_nav() -> None:
    one_bar = compute_monthly_returns(
        pd.DatetimeIndex(["2020-01-02"]),
        pd.Series([123.45]),
    )
    assert len(one_bar) == 1
    assert one_bar[0].year == 2020
    assert one_bar[0].month == 1
    assert one_bar[0].return_pct == pytest.approx(0.0)

    zero_dates = pd.DatetimeIndex(["2020-01-02", "2020-01-31", "2020-02-28"])
    zero_entries = compute_monthly_returns(zero_dates, pd.Series([0.0, 0.0, 0.0]))
    assert zero_entries == []


def test_compute_monthly_returns_depletion_and_zero_base_months() -> None:
    dates = pd.DatetimeIndex(
        [
            "2020-01-02",
            "2020-01-15",
            "2020-01-31",
            "2020-02-28",
            "2020-03-31",
        ]
    )
    nav = pd.Series([100.0, 0.0, 0.0, 0.0, 0.0])
    entries = compute_monthly_returns(dates, nav)

    assert len(entries) == 1
    assert entries[0].year == 2020
    assert entries[0].month == 1
    assert entries[0].return_pct == pytest.approx(-100.0)
    assert all(np.isfinite(e.return_pct) for e in entries)


def test_compute_monthly_returns_year_boundary_and_nan_skips() -> None:
    dates = pd.DatetimeIndex(
        [
            "2023-12-01",
            "2023-12-15",
            "2023-12-29",
            "2024-01-02",
            "2024-01-31",
        ]
    )
    nav = pd.Series([100.0, float("nan"), 110.0, 110.0, 121.0])
    entries = compute_monthly_returns(dates, nav)

    assert [(e.year, e.month) for e in entries] == [(2023, 12), (2024, 1)]
    assert [e.return_pct for e in entries] == pytest.approx([10.0, 10.0], abs=1e-9)
    assert all(np.isfinite(e.return_pct) for e in entries)


# ---------------------------------------------------------------------------
# SlidingWindowRateLimiter & sanitize_log_path boundaries
# ---------------------------------------------------------------------------


def test_rate_limiter_hashes_ips_isolates_buckets_and_resets_after_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: clock[0])

    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0)

    assert limiter.allow("1.1.1.1") == (True, 0)
    clock[0] = 1.0
    assert limiter.allow("1.1.1.1") == (True, 0)
    clock[0] = 2.0
    allowed, retry_after = limiter.allow("1.1.1.1")
    assert allowed is False
    assert retry_after >= 1

    clock[0] = 3.0
    assert limiter.allow("2.2.2.2") == (True, 0)

    keys = set(limiter._hits)
    assert hashlib.sha256(b"1.1.1.1").hexdigest() in keys
    assert hashlib.sha256(b"2.2.2.2").hexdigest() in keys
    assert "1.1.1.1" not in keys
    assert "2.2.2.2" not in keys
    assert all(len(key) == 64 for key in keys)

    clock[0] = 61.0
    assert limiter.allow("1.1.1.1") == (True, 0)


def test_sanitize_log_path_boundaries() -> None:
    assert sanitize_log_path("") == ""
    assert sanitize_log_path("/") == "/"
    assert sanitize_log_path("/api/v1/runs?a=1&b=2#top") == "/api/v1/runs"
    assert sanitize_log_path("/path#onlyfrag") == "/path"
    assert sanitize_log_path("/path?a=1?b=2") == "/path"


def test_create_app_zero_rate_limit_disables_refresh_limiting(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path, rate_limit_per_min=0)
    for _ in range(3):
        response = client.post("/api/v1/data/refresh", json={})
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# API edge cases
# ---------------------------------------------------------------------------


_SECURITY_HEADER_KEYS = (
    "X-Content-Type-Options",
    "X-Frame-Options",
    "Referrer-Policy",
    "Content-Security-Policy",
)


def test_security_headers_on_success_and_error_responses(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path, rate_limit_per_min=120)

    ok = client.get("/api/v1/health")
    assert ok.status_code == 200

    not_found = client.get("/api/v1/runs/missing-id")
    assert not_found.status_code == 404

    unprocessable = client.post(
        "/api/v1/backtest/run",
        json={"strategies": [], "config": _config()},
    )
    assert unprocessable.status_code == 422

    for response in (ok, not_found, unprocessable):
        for header in _SECURITY_HEADER_KEYS:
            assert header in response.headers

    limited_client = _create_test_client(tmp_path / "limited", rate_limit_per_min=1)
    first = limited_client.post("/api/v1/data/refresh", json={})
    assert first.status_code == 200
    limited = limited_client.post("/api/v1/data/refresh", json={})
    assert limited.status_code == 429
    for header in _SECURITY_HEADER_KEYS:
        assert header in limited.headers


def test_removed_cross_operators_return_422(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    for operator in ("crosses_above", "crosses_below"):
        tree = {
            "type": "if_else",
            "conditions": [
                {
                    "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                    "operator": operator,
                    "right": {
                        "kind": "indicator",
                        "symbol": "SPY",
                        "indicator": "sma",
                        "window": 20,
                    },
                }
            ],
            "then_branch": {"type": "asset", "symbol": "SPY"},
            "else_branch": {"type": "asset", "symbol": "SHY"},
        }
        response = client.post(
            "/api/v1/backtest/run",
            json={
                "strategies": [{"name": f"Removed {operator}", "tree": tree}],
                "config": _config(),
            },
        )
        assert response.status_code == 422, (operator, response.text)


def test_weekly_mtf_with_extended_indicators_runs(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    def weekly_indicator(name: str, **extra: object) -> dict[str, object]:
        node: dict[str, object] = {
            "kind": "indicator",
            "symbol": "SPY",
            "indicator": name,
            "timeframe": "weekly",
        }
        node.update(extra)
        return node

    tree = {
        "type": "if_else",
        "conditions": [
            {
                "left": weekly_indicator("atr"),
                "operator": ">",
                "right": {"kind": "constant", "value": 0.0},
            },
            {
                "left": weekly_indicator("bb_upper"),
                "operator": ">",
                "right": weekly_indicator("price"),
            },
            {
                "left": weekly_indicator("macd"),
                "operator": ">",
                "right": {"kind": "constant", "value": 0.0},
            },
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }
    response = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "Weekly MTF Extended", "tree": tree}],
            "config": _config(),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    simulation = body["strategies"][0]["simulation"]

    monthly = simulation["monthly_returns"]
    assert isinstance(monthly, list)
    assert len(monthly) > 0
    assert all(np.isfinite(entry["return_pct"]) for entry in monthly)

    diagnostics = simulation["diagnostics"]
    assert isinstance(diagnostics, dict)
    assert {"blocked_entries", "min_required_capital", "blocked_symbols"}.issubset(
        diagnostics.keys()
    )
