"""Offline edge-case tests for cache, alignment, CSV import, validation, and run snapshots."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.cache import ParquetCacheManager, align_market_frame
from backend.data.provider import DataProvider, FredProvider

ALL_MACRO = ["CPI_YOY", "DTB3", "DGS10", "T10Y2Y", "FEDFUNDS", "UNRATE"]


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
        fred=_offline_fred(),
        offline_only=False,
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


def test_parquet_cache_round_trip_yahoo_index_symbols(tmp_path: Path) -> None:
    dates = pd.bdate_range("2020-01-01", "2020-06-30")
    frames = {
        "^VIX": _make_equity(dates, 20.0, 0.0, osc_amp=0.10),
        "^TNX": _make_equity(dates, 2.5, 0.02, osc_amp=0.03),
    }
    cache_dir = tmp_path / "cache"
    mgr = ParquetCacheManager(
        cache_dir=cache_dir,
        provider=_SyntheticProvider(frames),
        fred=_offline_fred(),
    )

    for symbol, lower in (("^VIX", "^vix"), ("^TNX", "^tnx")):
        meta = mgr.refresh_equity(lower, force=True)
        assert meta is not None
        assert meta.symbol == symbol
        assert meta.source == "yfinance"
        assert meta.row_count == len(dates)
        assert (cache_dir / "market" / f"{symbol}.parquet").exists()

        cached = mgr.get_equity(symbol, offline_only=True)
        assert cached.index.equals(frames[symbol].index)
        assert cached["Close"].to_list() == pytest.approx(frames[symbol]["Close"].to_list())
        assert list(cached.columns) == [
            "Open",
            "High",
            "Low",
            "Close",
            "Adj Close",
            "Volume",
            "Dividends",
            "Stock Splits",
        ]

        meta_ci = mgr.get_meta(symbol.lower())
        assert meta_ci is not None
        assert meta_ci.symbol == symbol
        assert meta_ci.row_count == len(dates)


def test_align_market_frame_all_bundled_macro_offline(tmp_path: Path) -> None:
    dates = pd.bdate_range("2015-01-01", "2023-12-29")
    provider = _SyntheticProvider(
        {
            "SPY": _make_equity(dates, 200.0, 0.10, osc_amp=0.04),
            "SHY": _make_equity(dates, 85.0, 0.01),
        }
    )
    mgr = ParquetCacheManager(
        cache_dir=tmp_path / "cache",
        provider=provider,
        fred=_offline_fred(),
    )
    for sym in ("SPY", "SHY"):
        assert mgr.refresh_equity(sym, force=True) is not None

    frame, notice = align_market_frame(
        symbols=["SPY", "SHY"],
        start_date="2018-01-01",
        end_date="2023-12-29",
        warmup_days=30,
        inflation_mode="historical_cpi",
        fixed_inflation_rate=0.025,
        cash_yield_mode="tbill",
        cache_mgr=mgr,
        offline_only=True,
        macro_series=ALL_MACRO,
    )

    assert notice.macro_fallback_used is True
    assert set(frame.macro_series) == set(ALL_MACRO)
    assert len(frame.dates) > 30
    assert np.isfinite(frame.cpi_index.to_numpy(dtype=float)).all()
    assert np.isfinite(frame.tbill_rate.to_numpy(dtype=float)).all()
    assert float(frame.cpi_index.iloc[frame.effective_start_idx]) == pytest.approx(1.0)

    for name in ALL_MACRO:
        series = frame.macro_series[name]
        assert series.index.equals(frame.dates), name
        assert len(series) == len(frame.dates), name
        values = series.to_numpy(dtype=float)
        assert np.isfinite(values).all(), f"{name} contains NaN/Inf"


def test_alignment_and_backtest_error_boundaries(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    warmup_tree = {
        "type": "if_else",
        "conditions": [
            {
                "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                "operator": ">",
                "right": {
                    "kind": "indicator",
                    "symbol": "SPY",
                    "indicator": "sma",
                    "window": 1500,
                },
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }
    warmup_resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "Too Warm", "tree": warmup_tree}],
            "config": _config(),
        },
    )
    assert warmup_resp.status_code == 422

    reversed_resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "SPY", "tree": {"type": "asset", "symbol": "SPY"}}],
            "config": _config(start_date="2023-12-29", end_date="2020-01-01"),
        },
    )
    assert reversed_resp.status_code == 422

    missing_resp = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": "Missing", "tree": {"type": "asset", "symbol": "MISSING"}}
            ],
            "config": _config(),
            "offline_only": True,
        },
    )
    assert missing_resp.status_code == 400

    # Direct align_market_frame boundaries using the cached SPY frame.
    mgr = client.app.state.ctx.cache_mgr
    with pytest.raises(ValueError):
        align_market_frame(
            symbols=["SPY"],
            start_date="2020-01-01",
            end_date="2023-12-29",
            warmup_days=1500,
            inflation_mode="fixed_rate",
            fixed_inflation_rate=0.025,
            cash_yield_mode="zero",
            cache_mgr=mgr,
            offline_only=True,
        )
    with pytest.raises(ValueError):
        align_market_frame(
            symbols=["SPY"],
            start_date="2023-12-29",
            end_date="2020-01-01",
            warmup_days=0,
            inflation_mode="fixed_rate",
            fixed_inflation_rate=0.025,
            cash_yield_mode="zero",
            cache_mgr=mgr,
            offline_only=True,
        )
    with pytest.raises(FileNotFoundError):
        align_market_frame(
            symbols=["MISSING"],
            start_date="2020-01-01",
            end_date="2023-12-29",
            warmup_days=0,
            inflation_mode="fixed_rate",
            fixed_inflation_rate=0.025,
            cash_yield_mode="zero",
            cache_mgr=mgr,
            offline_only=True,
        )


def test_csv_import_boundary_inputs(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    def upload(content: bytes, symbol: str = "EDGE"):
        return client.post(
            "/api/v1/data/import-csv",
            data={"symbol": symbol},
            files={"file": ("edge.csv", content, "text/csv")},
        )

    assert upload(b"").status_code == 422
    assert upload(b"When,Close\n2024-01-02,100\n").status_code == 422
    assert upload(b"Date,Open\n2024-01-02,100\n").status_code == 422

    csv_text = (
        "\ufeffDate,Open,High,Low,Close,Volume,Dividends,Stock Splits\n"
        "2024-01-03,105,106,104,105,1000,0,0\n"
        "2024-01-01,98,99,97,98,1000,0,0\n"
        "2024-01-02,100,101,99,100,1000,0.5,0\n"
        "2024-01-02,101,102,100,101,1500,0.5,0\n"
        "2024-01-04,110,111,109,110,1000,0,2\n"
    )
    good = upload(csv_text.encode("utf-8"), symbol="edge")
    assert good.status_code == 200
    meta = good.json()
    assert meta["symbol"] == "EDGE"
    assert meta["source"] == "csv"
    assert meta["row_count"] == 4
    assert meta["first_date"] == "2024-01-01"
    assert meta["last_date"] == "2024-01-04"

    df = client.app.state.ctx.cache_mgr.get_equity("EDGE", offline_only=True)
    assert df.index.is_monotonic_increasing
    assert df.index.is_unique
    assert [d.strftime("%Y-%m-%d") for d in df.index] == [
        "2024-01-01",
        "2024-01-02",
        "2024-01-03",
        "2024-01-04",
    ]
    assert df["Close"].to_list() == pytest.approx([98.0, 101.0, 105.0, 110.0])
    assert df["Open"].to_list() == pytest.approx([98.0, 101.0, 105.0, 110.0])
    assert df["Volume"].to_list() == pytest.approx([1000.0, 1500.0, 1000.0, 1000.0])
    assert df["Dividends"].to_list() == pytest.approx([0.0, 0.5, 0.0, 0.0])
    assert df["Stock Splits"].to_list() == pytest.approx([0.0, 0.0, 0.0, 2.0])
    assert df["Adj Close"].to_list() == pytest.approx(
        [50.5 * 98.0 / 101.5, 50.5, 52.5, 110.0], rel=0.0, abs=1e-9
    )


def test_api_request_validation_and_preset_protection(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)
    asset_spec = {"name": "SPY", "tree": {"type": "asset", "symbol": "SPY"}}

    unknown_config = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [asset_spec],
            "config": _config(unexpected_typo_field=1),
        },
    )
    assert unknown_config.status_code == 422

    bad_macro_tree = {
        "type": "if_else",
        "conditions": [
            {
                "left": {"kind": "macro", "series": "CPI_YOY", "unexpected": 1},
                "operator": ">",
                "right": {"kind": "constant", "value": 0.0},
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "BND"},
    }
    unknown_macro = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [{"name": "Bad Macro", "tree": bad_macro_tree}],
            "config": _config(),
        },
    )
    assert unknown_macro.status_code == 422

    empty_strategies = client.post(
        "/api/v1/backtest/run",
        json={"strategies": [], "config": _config()},
    )
    assert empty_strategies.status_code == 422

    five_strategies = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": f"S{i}", "tree": {"type": "asset", "symbol": "SPY"}}
                for i in range(5)
            ],
            "config": _config(),
        },
    )
    assert five_strategies.status_code == 422

    three_benchmarks = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [asset_spec],
            "benchmarks": [
                {"kind": "ticker", "value": "SPY"},
                {"kind": "ticker", "value": "BND"},
                {"kind": "ticker", "value": "SHY"},
            ],
            "config": _config(),
        },
    )
    assert three_benchmarks.status_code == 422

    put_preset = client.put(
        "/api/v1/strategies/classic-60-40",
        json={"name": "Changed 60/40"},
    )
    assert put_preset.status_code == 400

    delete_preset = client.delete("/api/v1/strategies/classic-60-40")
    assert delete_preset.status_code == 400

    presets = client.get("/api/v1/strategies").json()
    assert any(p["id"] == "classic-60-40" and p["name"] == "Classic 60/40" for p in presets)


def test_run_snapshots_missing_and_round_trip(tmp_path: Path) -> None:
    client = _create_test_client(tmp_path)

    assert client.get("/api/v1/runs/missing-id").status_code == 404
    assert client.delete("/api/v1/runs/missing-id").status_code == 404
    assert client.get("/api/v1/runs/missing-id/export?format=csv").status_code == 404
    assert client.get("/api/v1/runs/missing-id/export?format=json").status_code == 404

    res = client.post(
        "/api/v1/backtest/run",
        json={
            "strategies": [
                {"name": "SPY Buy & Hold", "tree": {"type": "asset", "symbol": "SPY"}}
            ],
            "config": _config(),
            "save_snapshot": True,
            "title": "Edge Snapshot",
        },
    )
    assert res.status_code == 200
    run_id = res.json()["run_id"]
    assert run_id is not None

    detail = client.get(f"/api/v1/runs/{run_id}")
    assert detail.status_code == 200
    body = detail.json()
    required_keys = {
        "id",
        "run_type",
        "title",
        "request",
        "summary",
        "result",
        "created_at",
    }
    assert required_keys.issubset(body.keys())
    assert body["id"] == run_id
    assert body["run_type"] == "single"
    assert body["title"] == "Edge Snapshot"
    assert body["request"]["title"] == "Edge Snapshot"
    assert body["result"]["strategies"][0]["name"] == "SPY Buy & Hold"

    export = client.get(f"/api/v1/runs/{run_id}/export?format=csv")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/csv")
    lines = export.text.splitlines()
    assert (
        lines[0]
        == "date,event_type,symbol,shares_delta,price,gross_amount,tax,fee_slippage,net_cash_impact,notes"
    )
    assert "INIT" in export.text
