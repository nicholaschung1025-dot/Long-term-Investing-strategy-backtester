"""Offline security invariant tests: headers, rate limit, log sanitization, export, XSS/CSP."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend.api.app import create_app, sanitize_log_path
from backend.data.provider import DataProvider, FredProvider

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


def _make_equity(dates: pd.DatetimeIndex, start_price: float, annual_drift: float) -> pd.DataFrame:
    n = len(dates)
    t = np.arange(n, dtype=float)
    close = start_price * ((1.0 + annual_drift) ** (t / 252.0))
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


def _create_client(
    tmp_path: Path, rate_limit_per_min: int = 120, offline_only: bool = True
) -> TestClient:
    dates = pd.bdate_range("2020-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {
            "SPY": _make_equity(dates, 300.0, 0.12),
            "VTI": _make_equity(dates, 150.0, 0.11),
            "BND": _make_equity(dates, 80.0, 0.03),
            "SHY": _make_equity(dates, 85.0, 0.02),
        }
    )
    app = create_app(
        data_dir=tmp_path,
        provider=provider,
        fred=_offline_fred(),
        offline_only=offline_only,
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


def test_security_headers_on_health(tmp_path: Path) -> None:
    client = _create_client(tmp_path)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    csp = resp.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp


def test_rate_limiter_on_data_refresh(tmp_path: Path) -> None:
    client = _create_client(tmp_path, rate_limit_per_min=2, offline_only=False)
    payload = {"symbols": ["SPY"], "include_macro": False, "force": True}
    for _ in range(2):
        resp = client.post("/api/v1/data/refresh", json=payload)
        assert resp.status_code == 200, resp.text
    blocked = client.post("/api/v1/data/refresh", json=payload)
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_sanitize_log_path_strips_query_and_fragment() -> None:
    assert sanitize_log_path("/api/v1/health?token=secret#frag") == "/api/v1/health"


def test_versioned_csv_export_headers(tmp_path: Path) -> None:
    client = _create_client(tmp_path)
    assert client.app.state.ctx.cache_mgr.refresh_equity("SPY", force=True) is not None
    res = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": "SPY Buy & Hold", "tree": {"type": "asset", "symbol": "SPY"}}
            ],
            "config": _config(),
            "save_snapshot": True,
        },
    )
    assert res.status_code == 200, res.text
    run_id = res.json()["run_id"]
    export = client.get(f"/api/v1/runs/{run_id}/export")
    assert export.status_code == 200, export.text
    assert export.headers["X-Schema-Version"] == "v1"
    assert f"folio_ledger_{run_id}_v1.csv" in export.headers["Content-Disposition"]


def test_frontend_static_xss_and_csp_scan() -> None:
    root = Path(__file__).resolve().parents[1]
    src_dir = root / "frontend" / "src"
    files = sorted(
        p for p in src_dir.rglob("*") if p.is_file() and p.suffix in {".ts", ".tsx"}
    )
    assert files, "expected frontend TypeScript sources"
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "dangerouslySetInnerHTML" not in text, f"found dangerouslySetInnerHTML in {path}"
        assert re.search(r"\.innerHTML\s*=", text) is None, f"found .innerHTML assignment in {path}"

    index_html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", index_html, flags=re.IGNORECASE | re.DOTALL)
    for attrs, body in scripts:
        assert re.search(r"\bsrc\s*=", attrs, flags=re.IGNORECASE), "script tag missing src="
        assert body.strip() == "", "inline script body found in index.html"
