"""Regression tests for the 4 core security fixes (#1-#4)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.provider import DataProvider, FredProvider
from backend.engine.config import BacktestConfig


class _CountingFailProvider(DataProvider):
    def __init__(self) -> None:
        self.calls = 0

    def fetch_equity_history(
        self, symbol: str, start: str | None = None, end: str | None = None
    ) -> pd.DataFrame:
        self.calls += 1
        raise AssertionError(f"provider must not be called for {symbol}")


class _OfflineFredProvider(FredProvider):
    def fetch_series(self, series_id: str) -> tuple[pd.Series, str]:
        return self._fetch_bundled(series_id)


def _write_spy(path: Path) -> None:
    dates = pd.bdate_range("2020-01-02", "2021-12-31", name="Date")
    t = np.arange(len(dates), dtype=float)
    close = 100.0 * (1.08 ** (t / 252.0))
    frame = pd.DataFrame(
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
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path)


def _config() -> dict[str, object]:
    return {
        "start_date": "2020-01-02",
        "end_date": "2021-12-31",
        "initial_capital": 100000.0,
        "inflation_mode": "fixed_rate",
        "fixed_inflation_rate": 0.0,
        "cash_yield_mode": "zero",
        "rebalance": {"calendar": "none", "signal_eval_frequency": "monthly"},
    }


def _offline_client(tmp_path: Path, provider: DataProvider | None = None) -> tuple[TestClient, DataProvider]:
    prov = provider or _CountingFailProvider()
    app = create_app(
        data_dir=tmp_path / "data",
        provider=prov,
        fred=_OfflineFredProvider(bundled_dir=Path("data_cache/bundled")),
        offline_only=True,
    )
    return TestClient(app, raise_server_exceptions=False), prov


def test_spa_fallback_rejects_path_traversal(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>FOLIO index</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-OUTSIDE-DIST", encoding="utf-8")

    app = create_app(data_dir=tmp_path / "data", offline_only=True, frontend_dist=dist)
    client = TestClient(app)

    for path in ("/..%2Fsecret.txt", "/%2e%2e%2fsecret.txt", "/assets/..%2F..%2Fsecret.txt"):
        resp = client.get(path)
        assert "TOP-SECRET-OUTSIDE-DIST" not in resp.text, path

    assert client.get("/").status_code == 200
    assert "FOLIO index" in client.get("/").text
    assert client.get("/assets/app.js").status_code == 200
    assert "FOLIO index" in client.get("/deep/link").text


@pytest.mark.parametrize(
    "symbol",
    ["../escape", "..\\escape", "/tmp/escape", "C:\\escape", "a/b", "a\\b", "..", "NUL\x00X", "X" * 64],
)
def test_import_csv_rejects_path_traversal_symbols(tmp_path: Path, symbol: str) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": symbol},
        files={"file": ("x.csv", b"Date,Close\n2024-01-02,250.0\n", "text/csv")},
    )
    assert resp.status_code == 422, resp.text
    assert list((tmp_path / "data").rglob("*.parquet")) == []


@pytest.mark.parametrize("symbol", ["BRK.B", "^VIX", "BTC-USD", "GC=F", "9988.HK", "USDHKD=X"])
def test_import_csv_accepts_common_ticker_symbols(tmp_path: Path, symbol: str) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": symbol},
        files={"file": ("x.csv", b"Date,Close\n2024-01-02,250.0\n", "text/csv")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["symbol"] == symbol.upper()
    assert (tmp_path / "data" / "market" / f"{symbol.upper()}.parquet").is_file()


def test_server_offline_only_cannot_be_disabled_by_payload(tmp_path: Path) -> None:
    _write_spy(tmp_path / "data" / "market" / "SPY.parquet")
    client, provider = _offline_client(tmp_path)
    resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "SPY", "tree": {"type": "asset", "symbol": "SPY"}}],
            "config": _config(),
            "offline_only": False,
        },
    )
    assert resp.status_code == 200, resp.text
    assert provider.calls == 0

    mc = client.post(
        "/api/v1/backtest/monte-carlo",
        json={
            "tree": {"type": "asset", "symbol": "SPY"},
            "config": _config(),
            "offline_only": False,
            "monte_carlo": {"num_simulations": 10, "horizon_years": 1, "random_seed": 7},
        },
    )
    assert mc.status_code == 200, mc.text
    assert provider.calls == 0


def test_offline_refresh_is_rejected_without_provider_call(tmp_path: Path) -> None:
    _write_spy(tmp_path / "data" / "market" / "SPY.parquet")
    client, provider = _offline_client(tmp_path)
    resp = client.post(
        "/api/v1/data/refresh",
        json={"symbols": ["SPY"], "include_macro": False, "force": True},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Data refresh is disabled in offline mode"
    assert provider.calls == 0
