"""Regression tests for third batch of validated bug fixes."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.api.app import create_app
from backend.data.provider import CsvImportProvider, YFinanceProvider
from backend.engine.ast import get_builtin_presets, validate_strategy_tree
from backend.engine.config import DcaConfig, DrawdownBoostTier
from backend.engine.montecarlo import _dca_boost
from backend.storage.db import Database


def test_nan_specified_weights_rejected() -> None:
    tree = {
        "type": "weight",
        "method": "specified",
        "weights": [float("nan"), 0.5],
        "children": [
            {"type": "asset", "symbol": "SPY"},
            {"type": "asset", "symbol": "SHY"},
        ],
    }
    with pytest.raises(ValueError):
        validate_strategy_tree(tree)


def test_get_run_missing_blob_returns_404(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", offline_only=True)
    ctx = app.state.ctx
    rec = ctx.db.save_run(
        run_type="single",
        title="Missing Blob",
        request_dict={},
        summary_dict={"ok": True},
        full_result_dict={"dates": ["2024-01-02"]},
    )
    blob = ctx.db.runs_dir / f"{rec.id}.json.gz"
    assert blob.exists()
    blob.unlink()
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert ctx.db.get_run(rec.id) is None
    assert client.get(f"/api/v1/runs/{rec.id}").status_code == 404
    assert client.get(f"/api/v1/runs/{rec.id}/export").status_code == 404


def test_delete_run_unlink_failure_rolls_back_db_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    rec = db.save_run(
        run_type="single",
        title="Keep Me",
        request_dict={},
        summary_dict={"ok": True},
        full_result_dict={"dates": ["2024-01-02"]},
    )
    blob = db.runs_dir / f"{rec.id}.json.gz"
    original_unlink = Path.unlink

    def failing_unlink(self: Path, *args, **kwargs):
        if self.resolve() == blob.resolve():
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    with pytest.raises(PermissionError):
        db.delete_run(rec.id)
    assert db.get_run(rec.id) is not None
    assert blob.exists()


def test_csv_adj_close_dividend_reconstruction_uses_total_return() -> None:
    parser = CsvImportProvider()
    frame = parser.parse_csv("Date,Close,Dividends\n2024-01-02,100,0\n2024-01-03,110,5\n")
    expected_prev = 110.0 * 100.0 / (110.0 + 5.0)
    assert frame["Adj Close"].iloc[-1] == pytest.approx(110.0)
    assert frame["Adj Close"].iloc[0] == pytest.approx(expected_prev)


def test_yfinance_history_end_is_inclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeTicker:
        def __init__(self, symbol: str) -> None:
            captured["symbol"] = symbol

        def history(self, **kwargs):
            captured.update(kwargs)
            return pd.DataFrame()

    monkeypatch.setattr("backend.data.provider.yf.Ticker", FakeTicker)
    YFinanceProvider().fetch_equity_history("SPY", start="2024-01-01", end="2024-01-10")
    assert captured["end"] == "2024-01-11"


def test_montecarlo_drawdown_boost_uses_deepest_matching_tier() -> None:
    dca = DcaConfig(
        drawdown_boost_tiers=[
            DrawdownBoostTier(threshold=-0.05, boost_pct=0.25),
            DrawdownBoostTier(threshold=-0.15, boost_pct=0.50),
        ]
    )
    dd = np.array([-0.20])
    boost = _dca_boost(dca, dd, dd)
    assert boost[0] == pytest.approx(0.50)


def test_warmup_covers_first_valid_bar_for_cum_return_rsi_volatility() -> None:
    gem = next(p for p in get_builtin_presets() if p.id == "dual-momentum-gem")
    assert validate_strategy_tree(gem.tree).max_warmup_days >= 253

    tree = {
        "type": "if_else",
        "combinator": "AND",
        "conditions": [
            {
                "left": {"kind": "indicator", "symbol": "SPY", "indicator": "rsi", "window": 14},
                "operator": ">",
                "right": {"kind": "constant", "value": 50},
            }
        ],
        "then_branch": {"type": "asset", "symbol": "SPY"},
        "else_branch": {"type": "asset", "symbol": "SHY"},
    }
    assert validate_strategy_tree(tree).max_warmup_days >= 15

    rank_tree = {
        "type": "filter_rank",
        "metric": "cum_return",
        "window": 20,
        "select": "top",
        "count": 1,
        "candidates": [
            {"type": "asset", "symbol": "SPY"},
            {"type": "asset", "symbol": "QQQ"},
        ],
    }
    assert validate_strategy_tree(rank_tree).max_warmup_days >= 21
