"""Regression tests for QA batch-4 fixes (regressions + residual validated bugs)."""

from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.data.provider import DataProvider
from backend.engine.ast import validate_strategy_tree
from backend.engine.config import DcaConfig, DrawdownBoostTier
from backend.engine.montecarlo import _dca_boost, _strength
from backend.storage.db import Database


class _CountingProvider(DataProvider):
    def __init__(self) -> None:
        self.calls = 0

    def fetch_equity_history(self, symbol: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        self.calls += 1
        raise AssertionError(f"provider must not be called for {symbol}")


def _indicator_tree(indicator: str, window: int, timeframe: str | None = None):
    operand = {"kind": "indicator", "symbol": "SPY", "indicator": indicator, "window": window}
    if timeframe:
        operand["timeframe"] = timeframe
    return {
        "type": "if_else",
        "combinator": "AND",
        "conditions": [
            {"left": operand, "operator": ">", "right": {"kind": "constant", "value": 0}}
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }


def test_constant_operand_rejects_nonfinite_values() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        tree = {
            "type": "if_else",
            "combinator": "AND",
            "conditions": [
                {
                    "left": {"kind": "indicator", "symbol": "SPY", "indicator": "price"},
                    "operator": ">",
                    "right": {"kind": "constant", "value": bad},
                }
            ],
            "then_branch": {"type": "asset", "symbol": "SPY"},
            "else_branch": {"type": "asset", "symbol": "SHY"},
        }
        with pytest.raises(ValueError):
            validate_strategy_tree(tree)


def test_drawdown_boost_tier_rejects_nonfinite_boost() -> None:
    with pytest.raises(ValueError):
        DcaConfig(
            drawdown_boost_tiers=[DrawdownBoostTier(threshold=-0.1, boost_pct=float("inf"))]
        )


def test_volatility_requires_window_at_least_two() -> None:
    with pytest.raises(ValueError):
        validate_strategy_tree(_indicator_tree("volatility", 1))
    assert validate_strategy_tree(_indicator_tree("volatility", 2)).max_warmup_days >= 3

    rank_tree = {
        "type": "filter_rank",
        "metric": "volatility",
        "window": 1,
        "select": "top",
        "count": 1,
        "candidates": [
            {"type": "asset", "symbol": "SPY"},
            {"type": "asset", "symbol": "QQQ"},
        ],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(rank_tree)


def test_weight_inverse_vol_warmup_has_extra_bar() -> None:
    tree = {
        "type": "weight",
        "method": "inverse_vol",
        "lookback_days": 2,
        "children": [
            {"type": "asset", "symbol": "SPY"},
            {"type": "asset", "symbol": "QQQ"},
        ],
    }
    assert validate_strategy_tree(tree).max_warmup_days >= 3


def test_mc_boost_strength_matches_simulator_scaling_and_first_wins_duplicates() -> None:
    assert _strength(1.5) == pytest.approx(1.5)
    assert _strength(2.0) == pytest.approx(2.0)
    assert _strength(100.0) == pytest.approx(100.0)
    assert _strength(0.25) == pytest.approx(0.25)
    assert _strength(float("inf")) == 0.0

    order_a = DcaConfig(
        drawdown_boost_tiers=[
            DrawdownBoostTier(threshold=-0.10, boost_pct=0.25),
            DrawdownBoostTier(threshold=-0.10, boost_pct=0.50),
        ]
    )
    order_b = DcaConfig(
        drawdown_boost_tiers=[
            DrawdownBoostTier(threshold=-0.10, boost_pct=0.50),
            DrawdownBoostTier(threshold=-0.10, boost_pct=0.25),
        ]
    )
    dd = np.array([-0.20])
    assert _dca_boost(order_a, dd, dd)[0] == pytest.approx(0.25)
    assert _dca_boost(order_b, dd, dd)[0] == pytest.approx(0.50)


def test_corrupt_run_blob_returns_none_and_404(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    ctx = app.state.ctx
    rec = ctx.db.save_run(
        run_type="single",
        title="Corrupt",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
    )
    blob = ctx.db.runs_dir / f"{rec.id}.json.gz"
    blob.write_bytes(b"not gzip")
    client = TestClient(app, raise_server_exceptions=False)
    assert ctx.db.get_run(rec.id) is None
    assert client.get(f"/api/v1/runs/{rec.id}").status_code == 404
    assert client.get(f"/api/v1/runs/{rec.id}/export").status_code == 404

    blob.write_bytes(__import__("gzip").compress(b"[]"))
    assert ctx.db.get_run(rec.id) is None


def test_save_run_ignores_stale_unlink_failure_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    r1 = db.save_run(
        run_type="single",
        title="Old",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
    )
    old_blob = db.runs_dir / f"{r1.id}.json.gz"
    original_unlink = Path.unlink

    def fail_old_unlink(self: Path, *args, **kwargs):
        if self.resolve() == old_blob.resolve():
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_old_unlink)
    new_rec = db.save_run(
        run_type="single",
        title="New",
        request_dict={},
        summary_dict={},
        full_result_dict={"dates": []},
        max_snapshots=1,
    )
    # DB commit/prune succeeded before best-effort blob removal; old blob may remain orphaned.
    assert [row.id for row in db.list_runs()] == [new_rec.id]
    assert (db.runs_dir / f"{new_rec.id}.json.gz").exists()
    assert old_blob.exists()
    assert db.get_run(r1.id) is None
    assert db.get_run(new_rec.id) is not None


def test_offline_reset_csv_override_rejected_without_provider(tmp_path: Path) -> None:
    provider = _CountingProvider()
    app = create_app(
        data_dir=tmp_path / "data",
        provider=provider,
        offline_only=True,
    )
    client = TestClient(app)
    imp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": "SPY"},
        files={"file": ("spy.csv", b"Date,Close\n2024-01-02,250.0\n", "text/csv")},
    )
    assert imp.status_code == 200
    reset = client.delete("/api/v1/data/tickers/SPY/csv")
    assert reset.status_code == 409
    assert provider.calls == 0


def test_offline_refresh_does_not_consume_rate_limit(tmp_path: Path) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        provider=_CountingProvider(),
        offline_only=True,
        rate_limit_per_min=1,
    )
    client = TestClient(app)
    payload = {"symbols": ["SPY"], "include_macro": False, "force": True}
    for _ in range(3):
        assert client.post("/api/v1/data/refresh", json=payload).status_code == 409


@pytest.mark.parametrize(
    "symbol",
    ["CON", "NUL", "AUX", "PRN", "COM1", "LPT9", "CON.A", "NUL.parquet", ".", "-", "="],
)
def test_symbol_validation_rejects_reserved_and_punctuation_only(tmp_path: Path, symbol: str) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    client = TestClient(app)
    resp = client.post(
        "/api/v1/data/import-csv",
        data={"symbol": symbol},
        files={"file": ("x.csv", b"Date,Close\n2024-01-02,250.0\n", "text/csv")},
    )
    assert resp.status_code == 422, f"{symbol}: {resp.status_code} {resp.text}"


def test_macro_duplicate_dates_do_not_crash_alignment() -> None:
    class _DupMacroCache:
        def get_equity(self, symbol: str, end_date: str | None = None, offline_only: bool = False):
            dates = pd.bdate_range("2024-01-02", "2024-01-15")
            close = pd.Series(100.0, index=dates)
            return pd.DataFrame(
                {
                    "Open": close,
                    "High": close,
                    "Low": close,
                    "Close": close,
                    "Adj Close": close,
                    "Volume": 0.0,
                    "Dividends": 0.0,
                    "Stock Splits": 0.0,
                }
            )

        def get_macro(self, series_id: str, offline_only: bool = False, force_refresh: bool = False):
            idx = pd.DatetimeIndex(["2024-01-01", "2024-01-01", "2024-02-01"])
            return pd.Series([1.0, 2.0, 5.0], index=idx), False

    from backend.data.cache import align_market_frame

    frame, _ = align_market_frame(
        symbols=["SPY"],
        start_date="2024-01-02",
        end_date="2024-01-15",
        warmup_days=0,
        inflation_mode="historical_cpi",
        fixed_inflation_rate=0.0,
        cash_yield_mode="tbill",
        cache_mgr=_DupMacroCache(),  # type: ignore[arg-type]
        offline_only=False,
        macro_series=[],
        fx_enabled=False,
    )
    assert len(frame.dates) > 0
    assert frame.tbill_rate.notna().all()


def test_csv_adj_close_guards_nonpositive_denominator() -> None:
    from backend.data.provider import CsvImportProvider

    frame = CsvImportProvider().parse_csv("Date,Close,Dividends\n2024-01-02,100,0\n2024-01-03,100,-100\n")
    assert np.isfinite(frame["Adj Close"].to_numpy()).all()
