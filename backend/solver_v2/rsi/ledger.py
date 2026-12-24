"""
RSI 进化账本持久化引擎（SQLite）。

用途：
- 持久化记录每一代进化尝试（generations）、快照元信息（snapshots）、
  对抗与实战脱敏错题本（hard_cases）以及后台进化任务进度（rsi_jobs）；
- 为 CLI 战报与 admin.html「算法进化舱」提供高速趋势曲线和账本查询。

输入/输出：
- 输入：db_path（默认 data/rsi/rsi_ledger.db）及结构化进化事件
- 输出：持久化 SQLite 记录与曲线/榜单查询字典

被谁调用：
- backend/solver_v2/rsi/archive.py、curriculum.py、tuner.py、evolver.py、
  backend/api/rsi_admin_api.py
"""
from datetime import datetime, timezone
import json
import os
import sys
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional

from backend.solver_v2.rsi.constitution import PROJECT_ROOT

DEFAULT_LEDGER_DB = PROJECT_ROOT / "data" / "rsi" / "rsi_ledger.db"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RSILedger:
    """线程安全的 RSI SQLite 账本存储层。"""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_LEDGER_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS generations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    gen_uid TEXT NOT NULL,
                    niche TEXT NOT NULL,
                    mutation_type TEXT NOT NULL,
                    parent_genome_id TEXT,
                    candidate_genome_id TEXT,
                    op_type TEXT,
                    op_id TEXT,
                    promoted INTEGER NOT NULL DEFAULT 0,
                    reject_reason TEXT DEFAULT '',
                    dev_util REAL DEFAULT 0.0,
                    val_util REAL DEFAULT 0.0,
                    frozen_util REAL DEFAULT 0.0,
                    gap_to_ub REAL DEFAULT 100.0,
                    rigid_pct REAL DEFAULT 0.0,
                    delta_util REAL DEFAULT 0.0,
                    diff_summary TEXT DEFAULT '',
                    metrics_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    generation_num INTEGER NOT NULL,
                    trigger_niche TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    avg_util_pct REAL DEFAULT 0.0,
                    avg_gap_pct REAL DEFAULT 100.0,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hard_cases (
                    case_id TEXT PRIMARY KEY,
                    niche TEXT NOT NULL,
                    source TEXT NOT NULL,
                    container_code TEXT NOT NULL,
                    sku_count INTEGER NOT NULL,
                    ub_util_pct REAL NOT NULL,
                    achieved_util_pct REAL NOT NULL,
                    gap_to_ub_pct REAL NOT NULL,
                    rigid_pct REAL NOT NULL,
                    binding TEXT NOT NULL,
                    case_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rsi_jobs (
                    job_id TEXT PRIMARY KEY,
                    job_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress_pct REAL NOT NULL DEFAULT 0.0,
                    message TEXT DEFAULT '',
                    result_json TEXT DEFAULT '{}',
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def _ensure_writer_columns(self) -> None:
        """老库平滑迁移：补 writer_pid / writer_argv，用于定位"谁写了这行记录"。"""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(generations)")}
        with self._lock, self._conn:
            if "writer_pid" not in cols:
                self._conn.execute("ALTER TABLE generations ADD COLUMN writer_pid INTEGER")
            if "writer_argv" not in cols:
                self._conn.execute("ALTER TABLE generations ADD COLUMN writer_argv TEXT")

    def record_generation(self, entry: Dict[str, Any]) -> int:
        self._ensure_writer_columns()
        try:
            writer_argv = " ".join(str(x) for x in (sys.argv or []))[:300]
        except Exception:
            writer_argv = ""
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO generations (
                    gen_uid, niche, mutation_type, parent_genome_id, candidate_genome_id,
                    op_type, op_id, promoted, reject_reason, dev_util, val_util, frozen_util,
                    gap_to_ub, rigid_pct, delta_util, diff_summary, metrics_json, created_at,
                    writer_pid, writer_argv
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(entry.get("gen_uid") or ""),
                    str(entry.get("niche") or ""),
                    str(entry.get("mutation_type") or "tune"),
                    entry.get("parent_genome_id"),
                    entry.get("candidate_genome_id"),
                    entry.get("op_type"),
                    entry.get("op_id"),
                    1 if entry.get("promoted") else 0,
                    str(entry.get("reject_reason") or ""),
                    float(entry.get("dev_util") or 0.0),
                    float(entry.get("val_util") or 0.0),
                    float(entry.get("frozen_util") or 0.0),
                    float(entry.get("gap_to_ub") or 0.0),
                    float(entry.get("rigid_pct") or 0.0),
                    float(entry.get("delta_util") or 0.0),
                    str(entry.get("diff_summary") or ""),
                    json.dumps(entry.get("metrics") or {}, ensure_ascii=False),
                    _utc_now(),
                    int(entry.get("writer_pid") or os.getpid()),
                    str(entry.get("writer_argv") or writer_argv),
                ),
            )
            return int(cur.lastrowid)

    def count_true_promotions(self) -> int:
        """真实晋升数：排除 DUP_RECORD（重复记账）与 REBASELINE（统一重测）。"""
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM generations WHERE promoted=1 "
                "AND COALESCE(reject_reason,'') NOT IN ('DUP_RECORD','REBASELINE')"
            ).fetchone()
        return int(row[0] if row else 0)

    def list_generations(self, limit: int = 30, niche: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if niche:
                rows = self._conn.execute(
                    "SELECT * FROM generations WHERE niche = ? ORDER BY id DESC LIMIT ?",
                    (niche, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM generations ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["promoted"] = bool(d.get("promoted"))
            out.append(d)
        return out

    def save_snapshot_meta(
        self,
        snapshot_id: str,
        generation_num: int,
        trigger_niche: str,
        summary: str,
        avg_util_pct: float,
        avg_gap_pct: float,
        payload: Dict[str, Any],
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO snapshots
                (snapshot_id, generation_num, trigger_niche, summary, avg_util_pct, avg_gap_pct, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    int(generation_num),
                    trigger_niche,
                    summary,
                    round(float(avg_util_pct), 4),
                    round(float(avg_gap_pct), 4),
                    json.dumps(payload, ensure_ascii=False),
                    _utc_now(),
                ),
            )

    def list_snapshots(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT snapshot_id, generation_num, trigger_niche, summary, avg_util_pct, avg_gap_pct, created_at "
                "FROM snapshots ORDER BY generation_num DESC, created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_evolution_curve(self) -> List[Dict[str, Any]]:
        """返回按进化代数递增的趋势点（用于绘制进化上升曲线）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT snapshot_id, generation_num, trigger_niche, avg_util_pct, avg_gap_pct, summary, created_at "
                "FROM snapshots ORDER BY generation_num ASC, created_at ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_hard_case(self, item: Dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO hard_cases (
                    case_id, niche, source, container_code, sku_count, ub_util_pct,
                    achieved_util_pct, gap_to_ub_pct, rigid_pct, binding, case_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(item["case_id"]),
                    str(item["niche"]),
                    str(item.get("source") or "adversarial"),
                    str(item.get("container_code") or "40HQ"),
                    int(item.get("sku_count") or 0),
                    round(float(item.get("ub_util_pct") or 100.0), 4),
                    round(float(item.get("achieved_util_pct") or 0.0), 4),
                    round(float(item.get("gap_to_ub_pct") or 0.0), 4),
                    round(float(item.get("rigid_pct") or 100.0), 4),
                    str(item.get("binding") or "volume"),
                    json.dumps(item["case_data"], ensure_ascii=False),
                    _utc_now(),
                ),
            )

    def count_hard_cases(self) -> Dict[str, int]:
        """各场景已入库的对抗错题数量（用于挖题配额，避免单场景灌爆）。"""
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT niche, COUNT(*) FROM hard_cases GROUP BY niche").fetchall()
        return {str(n): int(c) for n, c in rows}

    def count_failure_modes(self) -> Dict[str, int]:
        """按 W6.3 失败模式统计错题本（读 case_data.failure_mode）。"""
        counts: Dict[str, int] = {}
        with self._lock:
            rows = self._conn.execute("SELECT case_json FROM hard_cases").fetchall()
        for (raw,) in rows:
            try:
                data = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            mode = str((data or {}).get("failure_mode") or "UNKNOWN")
            counts[mode] = counts.get(mode, 0) + 1
        return counts

    def list_hard_cases(self, niche: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            if niche:
                rows = self._conn.execute(
                    "SELECT * FROM hard_cases WHERE niche = ? ORDER BY gap_to_ub_pct DESC LIMIT ?",
                    (niche, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM hard_cases ORDER BY gap_to_ub_pct DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["case_data"] = json.loads(d.pop("case_json", "{}"))
            out.append(d)
        return out

    def create_job(self, job_id: str, job_type: str, message: str = "") -> None:
        now = _utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO rsi_jobs (job_id, job_type, status, progress_pct, message, result_json, started_at, updated_at) "
                "VALUES (?, ?, 'running', 0.0, ?, '{}', ?, ?)",
                (job_id, job_type, message, now, now),
            )

    def update_job(
        self,
        job_id: str,
        *,
        status: Optional[str] = None,
        progress_pct: Optional[float] = None,
        message: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM rsi_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                return
            self._conn.execute(
                "UPDATE rsi_jobs SET status = ?, progress_pct = ?, message = ?, result_json = ?, updated_at = ? WHERE job_id = ?",
                (
                    status if status is not None else row["status"],
                    float(progress_pct) if progress_pct is not None else float(row["progress_pct"]),
                    message if message is not None else row["message"],
                    json.dumps(result, ensure_ascii=False) if result is not None else row["result_json"],
                    _utc_now(),
                    job_id,
                ),
            )

    def list_jobs(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM rsi_jobs ORDER BY started_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["result"] = json.loads(d.pop("result_json", "{}"))
            out.append(d)
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()
