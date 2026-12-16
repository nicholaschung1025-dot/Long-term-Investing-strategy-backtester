"""SQLite persistence DAO for strategies, comparison sets, run snapshots, and cache meta."""

from __future__ import annotations

import gzip
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from backend.data.cache import CacheMeta
from backend.engine.ast import get_builtin_presets, validate_strategy_tree
from backend.engine.config import BacktestConfig


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class StrategyRecord(BaseModel):
    id: str
    name: str
    description: str = ""
    is_preset: bool = False
    tree: dict[str, Any]
    default_config: dict[str, Any]
    tags: list[str] = []
    created_at: str
    updated_at: str


class ComparisonSetRecord(BaseModel):
    id: str
    name: str
    strategy_ids: list[str]
    benchmarks: list[dict[str, Any]]
    shared_config: dict[str, Any]
    created_at: str
    updated_at: str


class RunSummaryRecord(BaseModel):
    id: str
    run_type: str
    strategy_id: str | None = None
    title: str
    summary: dict[str, Any]
    created_at: str


class RunDetailRecord(BaseModel):
    id: str
    run_type: str
    strategy_id: str | None = None
    title: str
    request: dict[str, Any]
    summary: dict[str, Any]
    result: dict[str, Any]
    created_at: str


class Database:
    """Thread-safe local SQLite storage with gzipped JSON run blobs."""

    def __init__(self, db_path: Path, runs_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.runs_dir = Path(runs_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._jobs_lock = threading.Lock()
        self._init_schema()
        self.seed_presets()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS strategies (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    is_preset INTEGER DEFAULT 0,
                    tree_json TEXT NOT NULL,
                    default_config_json TEXT NOT NULL,
                    tags_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS comparison_sets (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    strategy_ids_json TEXT NOT NULL,
                    benchmarks_json TEXT NOT NULL,
                    shared_config_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS backtest_runs (
                    id TEXT PRIMARY KEY,
                    run_type TEXT NOT NULL,
                    strategy_id TEXT,
                    title TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    result_blob_path TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS market_cache_meta (
                    symbol TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    first_date TEXT NOT NULL,
                    last_date TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    last_fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS async_jobs (
                    job_id TEXT PRIMARY KEY,
                    job_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    completed INTEGER NOT NULL,
                    total INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            stale_rows = conn.execute(
                "SELECT job_id, payload_json FROM async_jobs WHERE status = 'running'"
            ).fetchall()
            if stale_rows:
                now = _now_iso()
                for row in stale_rows:
                    payload = json.loads(row["payload_json"])
                    payload["status"] = "error"
                    payload["error"] = "Server restarted while job was running"
                    conn.execute(
                        """
                        UPDATE async_jobs
                        SET status = 'error', payload_json = ?, updated_at = ?
                        WHERE job_id = ?
                        """,
                        (json.dumps(payload), now, row["job_id"]),
                    )

    def seed_presets(self) -> None:
        now = _now_iso()
        presets = get_builtin_presets()
        with self._connect() as conn:
            for preset in presets:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO strategies
                    (id, name, description, is_preset, tree_json, default_config_json, tags_json, created_at, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                    """,
                    (
                        preset.id,
                        preset.name,
                        preset.description,
                        json.dumps(preset.tree.model_dump()),
                        json.dumps(preset.default_config.model_dump()),
                        json.dumps(preset.tags),
                        now,
                        now,
                    ),
                )

    # -- Strategies --------------------------------------------------------
    @staticmethod
    def _row_to_strategy(row: sqlite3.Row) -> StrategyRecord:
        return StrategyRecord(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            is_preset=bool(row["is_preset"]),
            tree=json.loads(row["tree_json"]),
            default_config=json.loads(row["default_config_json"]),
            tags=json.loads(row["tags_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_strategies(self) -> list[StrategyRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM strategies ORDER BY is_preset DESC, updated_at DESC"
            ).fetchall()
        return [self._row_to_strategy(row) for row in rows]

    def get_strategy(self, strategy_id: str) -> StrategyRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM strategies WHERE id = ?", (strategy_id,)
            ).fetchone()
        return self._row_to_strategy(row) if row is not None else None

    def create_strategy(
        self,
        *,
        name: str,
        tree: dict[str, Any],
        default_config: dict[str, Any],
        description: str = "",
        tags: list[str] | None = None,
    ) -> StrategyRecord:
        validated = validate_strategy_tree(tree)
        cfg = BacktestConfig.model_validate(default_config)
        sid = str(uuid.uuid4())
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO strategies
                (id, name, description, is_preset, tree_json, default_config_json, tags_json, created_at, updated_at)
                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    name,
                    description,
                    json.dumps(validated.tree.model_dump()),
                    json.dumps(cfg.model_dump()),
                    json.dumps(tags or []),
                    now,
                    now,
                ),
            )
        rec = self.get_strategy(sid)
        assert rec is not None
        return rec

    def update_strategy(
        self,
        strategy_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        tree: dict[str, Any] | None = None,
        default_config: dict[str, Any] | None = None,
        tags: list[str] | None = None,
    ) -> StrategyRecord | None:
        existing = self.get_strategy(strategy_id)
        if existing is None:
            return None
        if existing.is_preset:
            raise ValueError("Built-in presets cannot be overwritten directly; clone instead")

        new_tree = (
            validate_strategy_tree(tree).tree.model_dump()
            if tree is not None
            else existing.tree
        )
        new_cfg = (
            BacktestConfig.model_validate(default_config).model_dump()
            if default_config is not None
            else existing.default_config
        )
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE strategies
                SET name = ?, description = ?, tree_json = ?, default_config_json = ?, tags_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name if name is not None else existing.name,
                    description if description is not None else existing.description,
                    json.dumps(new_tree),
                    json.dumps(new_cfg),
                    json.dumps(tags if tags is not None else existing.tags),
                    now,
                    strategy_id,
                ),
            )
        return self.get_strategy(strategy_id)

    def delete_strategy(self, strategy_id: str) -> bool:
        existing = self.get_strategy(strategy_id)
        if existing is None:
            return False
        if existing.is_preset:
            raise ValueError("Built-in presets cannot be deleted")
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM strategies WHERE id = ?", (strategy_id,))
        return cur.rowcount > 0

    # -- Comparison Sets ---------------------------------------------------
    @staticmethod
    def _row_to_comp_set(row: sqlite3.Row) -> ComparisonSetRecord:
        return ComparisonSetRecord(
            id=row["id"],
            name=row["name"],
            strategy_ids=json.loads(row["strategy_ids_json"]),
            benchmarks=json.loads(row["benchmarks_json"]),
            shared_config=json.loads(row["shared_config_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_comparison_sets(self) -> list[ComparisonSetRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM comparison_sets ORDER BY updated_at DESC"
            ).fetchall()
        return [self._row_to_comp_set(row) for row in rows]

    def get_comparison_set(self, set_id: str) -> ComparisonSetRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM comparison_sets WHERE id = ?", (set_id,)
            ).fetchone()
        return self._row_to_comp_set(row) if row is not None else None

    def create_comparison_set(
        self,
        *,
        name: str,
        strategy_ids: list[str],
        benchmarks: list[dict[str, Any]],
        shared_config: dict[str, Any],
    ) -> ComparisonSetRecord:
        BacktestConfig.model_validate(shared_config)
        cid = str(uuid.uuid4())
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO comparison_sets
                (id, name, strategy_ids_json, benchmarks_json, shared_config_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    name,
                    json.dumps(strategy_ids),
                    json.dumps(benchmarks),
                    json.dumps(shared_config),
                    now,
                    now,
                ),
            )
        rec = self.get_comparison_set(cid)
        assert rec is not None
        return rec

    def update_comparison_set(
        self,
        set_id: str,
        *,
        name: str | None = None,
        strategy_ids: list[str] | None = None,
        benchmarks: list[dict[str, Any]] | None = None,
        shared_config: dict[str, Any] | None = None,
    ) -> ComparisonSetRecord | None:
        existing = self.get_comparison_set(set_id)
        if existing is None:
            return None
        if shared_config is not None:
            BacktestConfig.model_validate(shared_config)
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE comparison_sets
                SET name = ?, strategy_ids_json = ?, benchmarks_json = ?, shared_config_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name if name is not None else existing.name,
                    json.dumps(strategy_ids if strategy_ids is not None else existing.strategy_ids),
                    json.dumps(benchmarks if benchmarks is not None else existing.benchmarks),
                    json.dumps(shared_config if shared_config is not None else existing.shared_config),
                    now,
                    set_id,
                ),
            )
        return self.get_comparison_set(set_id)

    def delete_comparison_set(self, set_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM comparison_sets WHERE id = ?", (set_id,))
        return cur.rowcount > 0

    # -- Backtest Run Snapshots -------------------------------------------
    def save_run(
        self,
        *,
        run_type: str,
        title: str,
        request_dict: dict[str, Any],
        summary_dict: dict[str, Any],
        full_result_dict: dict[str, Any],
        strategy_id: str | None = None,
        max_snapshots: int = 50,
    ) -> RunSummaryRecord:
        # 完整回測結果以 gzip 壓縮寫入磁碟，資料庫僅存索引與摘要，並依 max_snapshots 自動清理舊檔
        run_id = str(uuid.uuid4())
        now = _now_iso()
        blob_path = self.runs_dir / f"{run_id}.json.gz"
        blob_bytes = gzip.compress(json.dumps(full_result_dict).encode("utf-8"))
        blob_path.write_bytes(blob_bytes)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO backtest_runs
                (id, run_type, strategy_id, title, request_json, summary_json, result_blob_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    run_type,
                    strategy_id,
                    title,
                    json.dumps(request_dict),
                    json.dumps(summary_dict),
                    str(blob_path),
                    now,
                ),
            )
            if max_snapshots > 0:
                stale_rows = conn.execute(
                    """
                    SELECT id, result_blob_path FROM backtest_runs
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT -1 OFFSET ?
                    """,
                    (max_snapshots,),
                ).fetchall()
                for stale in stale_rows:
                    conn.execute("DELETE FROM backtest_runs WHERE id = ?", (stale["id"],))
                    stale_path_str = stale["result_blob_path"]
                    if stale_path_str:
                        Path(stale_path_str).unlink(missing_ok=True)
        return RunSummaryRecord(
            id=run_id,
            run_type=run_type,
            strategy_id=strategy_id,
            title=title,
            summary=summary_dict,
            created_at=now,
        )

    def list_runs(self, limit: int = 50) -> list[RunSummaryRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, run_type, strategy_id, title, summary_json, created_at "
                "FROM backtest_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            RunSummaryRecord(
                id=row["id"],
                run_type=row["run_type"],
                strategy_id=row["strategy_id"],
                title=row["title"],
                summary=json.loads(row["summary_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        # 讀取單筆快照中繼資料並解壓縮 .json.gz 回傳外層 RunDetailRecord 結構
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM backtest_runs WHERE id = ?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        blob_path_str = row["result_blob_path"]
        result_payload: dict[str, Any] = {}
        if blob_path_str:
            blob_path = Path(blob_path_str)
            if blob_path.exists():
                result_payload = json.loads(
                    gzip.decompress(blob_path.read_bytes()).decode("utf-8")
                )
        return {
            "id": row["id"],
            "run_type": row["run_type"],
            "strategy_id": row["strategy_id"],
            "title": row["title"],
            "request": json.loads(row["request_json"]),
            "summary": json.loads(row["summary_json"]),
            "result": result_payload,
            "created_at": row["created_at"],
        }

    def delete_run(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT result_blob_path FROM backtest_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return False
            blob_path_str = row["result_blob_path"]
            conn.execute("DELETE FROM backtest_runs WHERE id = ?", (run_id,))
        if blob_path_str:
            blob_path = Path(blob_path_str)
            if blob_path.exists():
                blob_path.unlink()
        return True

    # -- Market Cache Metadata --------------------------------------------
    def get_cache_meta(self, symbol: str) -> CacheMeta | None:
        sym = symbol.strip().upper()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM market_cache_meta WHERE symbol = ?", (sym,)
            ).fetchone()
        if row is None:
            return None
        return CacheMeta(
            symbol=row["symbol"],
            source=row["source"],
            first_date=row["first_date"],
            last_date=row["last_date"],
            row_count=row["row_count"],
            last_fetched_at=row["last_fetched_at"],
        )

    def upsert_cache_meta(self, meta: CacheMeta) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO market_cache_meta
                (symbol, source, first_date, last_date, row_count, last_fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    source = excluded.source,
                    first_date = excluded.first_date,
                    last_date = excluded.last_date,
                    row_count = excluded.row_count,
                    last_fetched_at = excluded.last_fetched_at
                """,
                (
                    meta.symbol,
                    meta.source,
                    meta.first_date,
                    meta.last_date,
                    meta.row_count,
                    meta.last_fetched_at,
                ),
            )

    def list_cache_meta(self) -> list[CacheMeta]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM market_cache_meta ORDER BY symbol ASC"
            ).fetchall()
        return [
            CacheMeta(
                symbol=row["symbol"],
                source=row["source"],
                first_date=row["first_date"],
                last_date=row["last_date"],
                row_count=row["row_count"],
                last_fetched_at=row["last_fetched_at"],
            )
            for row in rows
        ]

    # -- Async Job Snapshots ----------------------------------------------
    def upsert_job(
        self,
        *,
        job_id: str,
        job_type: str,
        status: str,
        completed: int,
        total: int,
        payload: dict[str, Any],
        max_jobs: int = 64,
    ) -> None:
        now = _now_iso()
        with self._jobs_lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO async_jobs
                (job_id, job_type, status, completed, total, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    job_type = excluded.job_type,
                    status = excluded.status,
                    completed = excluded.completed,
                    total = excluded.total,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (job_id, job_type, status, completed, total, json.dumps(payload), now),
            )
            if max_jobs > 0:
                conn.execute(
                    """
                    DELETE FROM async_jobs
                    WHERE status != 'running'
                      AND job_id NOT IN (
                          SELECT job_id FROM async_jobs
                          WHERE status != 'running'
                          ORDER BY updated_at DESC, rowid DESC
                          LIMIT ?
                      )
                    """,
                    (max_jobs,),
                )

    def get_job(
        self, job_id: str, *, job_type: str | None = None
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            if job_type is None:
                row = conn.execute(
                    "SELECT payload_json FROM async_jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json FROM async_jobs WHERE job_id = ? AND job_type = ?",
                    (job_id, job_type),
                ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])
