"""SQLite storage DAO and gzip run blob persistence tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.data.cache import CacheMeta
from backend.engine.ast import AssetNode
from backend.engine.config import BacktestConfig
from backend.storage.db import Database


def test_preset_seeding_is_idempotent_and_protected(tmp_path: Path) -> None:
    db_path = tmp_path / "backtester.db"
    runs_dir = tmp_path / "runs"
    db = Database(db_path, runs_dir)
    Database(db_path, runs_dir)  # Second init must not duplicate presets

    strategies = db.list_strategies()
    presets = [s for s in strategies if s.is_preset]
    assert len(presets) == 6

    with pytest.raises(ValueError, match="Built-in presets"):
        db.delete_strategy(presets[0].id)
    with pytest.raises(ValueError, match="Built-in presets"):
        db.update_strategy(presets[0].id, name="Tampered")


def test_strategy_and_comparison_set_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "backtester.db", tmp_path / "runs")
    cfg = BacktestConfig(start_date="2020-01-01", end_date="2024-12-31").model_dump()

    created = db.create_strategy(
        name="My SPY Strategy",
        description="Test desc",
        tree=AssetNode(symbol="SPY").model_dump(),
        default_config=cfg,
        tags=["custom"],
    )
    assert created.is_preset is False
    assert created.tree["id"] == "n0"

    updated = db.update_strategy(created.id, name="Renamed SPY")
    assert updated is not None and updated.name == "Renamed SPY"

    comp = db.create_comparison_set(
        name="Core vs 60/40",
        strategy_ids=[created.id, "classic-60-40"],
        benchmarks=[{"kind": "ticker", "value": "SPY"}],
        shared_config=cfg,
    )
    assert len(db.list_comparison_sets()) == 1
    comp_upd = db.update_comparison_set(comp.id, name="Updated Comp")
    assert comp_upd is not None and comp_upd.name == "Updated Comp"

    assert db.delete_comparison_set(comp.id) is True
    assert db.get_comparison_set(comp.id) is None
    assert db.delete_strategy(created.id) is True
    assert db.get_strategy(created.id) is None


def test_run_snapshots_gzip_blob_and_cache_meta_roundtrip(tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    db = Database(tmp_path / "backtester.db", runs_dir)

    rec = db.save_run(
        run_type="single",
        title="SPY Run",
        request_dict={"symbol": "SPY"},
        summary_dict={"twr_cagr_nominal": 0.10},
        full_result_dict={"dates": ["2024-01-02"], "nav_nominal": [10000.0]},
        strategy_id="classic-60-40",
    )
    blob_file = runs_dir / f"{rec.id}.json.gz"
    assert blob_file.exists()

    loaded = db.get_run(rec.id)
    assert loaded is not None
    assert loaded["result"]["nav_nominal"] == [10000.0]
    assert len(db.list_runs()) == 1

    assert db.delete_run(rec.id) is True
    assert not blob_file.exists()
    assert db.get_run(rec.id) is None

    meta = CacheMeta(
        symbol="SPY",
        source="yfinance",
        first_date="2000-01-01",
        last_date="2024-12-31",
        row_count=6000,
        last_fetched_at="2024-12-31T00:00:00+00:00",
    )
    db.upsert_cache_meta(meta)
    assert db.get_cache_meta("spy") == meta
    assert len(db.list_cache_meta()) == 1

    # Snapshot retention pruning keeps only max_snapshots newest rows and deletes stale blobs
    r1 = db.save_run(
        run_type="single",
        title="Run 1",
        request_dict={},
        summary_dict={},
        full_result_dict={"idx": 1},
        max_snapshots=2,
    )
    r2 = db.save_run(
        run_type="single",
        title="Run 2",
        request_dict={},
        summary_dict={},
        full_result_dict={"idx": 2},
        max_snapshots=2,
    )
    r3 = db.save_run(
        run_type="single",
        title="Run 3",
        request_dict={},
        summary_dict={},
        full_result_dict={"idx": 3},
        max_snapshots=2,
    )
    remaining_ids = {r.id for r in db.list_runs()}
    assert remaining_ids == {r2.id, r3.id}
    assert not (runs_dir / f"{r1.id}.json.gz").exists()
    assert (runs_dir / f"{r2.id}.json.gz").exists()
    assert (runs_dir / f"{r3.id}.json.gz").exists()
