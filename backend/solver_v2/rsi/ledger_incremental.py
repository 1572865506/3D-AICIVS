"""
RSI 账本增量导入/导出（跨机签名 Bundle 专用 SQL 扩展）。

用途：
- 在不侵入 `ledger.py`（保持其 ≤350 行与单一职责）的前提下，提供按水位抽取
  `generations` / `hard_cases` 增量与幂等回灌能力；
- 严格使用账本自身的 `RLock` 与连接对象，保证与 daemon/admin 并发写互不冲突；
- 幂等键：代数记录 `(gen_uid, candidate_genome_id)`、错题记录 `case_id`，
  重复导入不会产生重复行，也不会覆盖本地版本。

输入/输出：
- 输入：`RSILedger` 实例、水位（min_id / created_after）、行字典列表
- 输出：行字典列表 / 实际写入条数

被谁调用：
- backend/solver_v2/rsi/sync_bundle.py、tests/test_rsi_sync_bundle.py
"""
from typing import Any, Dict, List

from backend.solver_v2.rsi.ledger import RSILedger

_GEN_COLUMNS = (
    "gen_uid, niche, mutation_type, parent_genome_id, candidate_genome_id, op_type, op_id, "
    "promoted, reject_reason, dev_util, val_util, frozen_util, gap_to_ub, rigid_pct, "
    "delta_util, diff_summary, metrics_json, created_at"
)
_HARD_COLUMNS = (
    "case_id, niche, source, container_code, sku_count, ub_util_pct, achieved_util_pct, "
    "gap_to_ub_pct, rigid_pct, binding, case_json, created_at"
)


def fetch_generations_since(ledger: RSILedger, min_id: int = 0) -> List[Dict[str, Any]]:
    """导出增量：拉取自增 id 大于水位（含）之后的全部代数记录。"""
    with ledger._lock:  # noqa: SLF001 - 同包内受控扩展，复用账本锁保证线程安全
        rows = ledger._conn.execute(  # noqa: SLF001
            "SELECT * FROM generations WHERE id > ? ORDER BY id", (int(min_id),)
        ).fetchall()
    return [dict(r) for r in rows]


def fetch_hard_cases_since(ledger: RSILedger, created_after: str = "") -> List[Dict[str, Any]]:
    """导出增量：拉取 created_at 严格大于水位之后新增的错题本记录。"""
    with ledger._lock:  # noqa: SLF001
        rows = ledger._conn.execute(  # noqa: SLF001
            "SELECT * FROM hard_cases WHERE created_at > ? ORDER BY created_at",
            (str(created_after),),
        ).fetchall()
    return [dict(r) for r in rows]


def append_generation_row(ledger: RSILedger, row: Dict[str, Any]) -> bool:
    """幂等追加一条跨机代数记录；已存在返回 False。"""
    values = (
        str(row.get("gen_uid") or ""), str(row.get("niche") or ""),
        str(row.get("mutation_type") or "imported"), row.get("parent_genome_id"),
        row.get("candidate_genome_id"), row.get("op_type"), row.get("op_id"),
        int(row.get("promoted") or 0), str(row.get("reject_reason") or ""),
        float(row.get("dev_util") or 0.0), float(row.get("val_util") or 0.0),
        float(row.get("frozen_util") or 0.0), float(row.get("gap_to_ub") or 100.0),
        float(row.get("rigid_pct") or 0.0), float(row.get("delta_util") or 0.0),
        str(row.get("diff_summary") or ""), str(row.get("metrics_json") or "{}"),
        str(row.get("created_at") or ""),
    )
    with ledger._lock, ledger._conn:  # noqa: SLF001
        exists = ledger._conn.execute(  # noqa: SLF001
            "SELECT 1 FROM generations WHERE gen_uid = ? AND candidate_genome_id = ? LIMIT 1",
            (values[0], values[4]),
        ).fetchone()
        if exists:
            return False
        marks = ", ".join("?" for _ in _GEN_COLUMNS.split(","))
        ledger._conn.execute(  # noqa: SLF001
            f"INSERT INTO generations ({_GEN_COLUMNS}) VALUES ({marks})", values
        )
    return True


def append_hard_case_row(ledger: RSILedger, row: Dict[str, Any]) -> bool:
    """幂等追加一条跨机错题记录；case_id 冲突时保留本地版本并返回 False。"""
    values = (
        str(row.get("case_id") or ""), str(row.get("niche") or ""),
        str(row.get("source") or "imported"), str(row.get("container_code") or ""),
        int(row.get("sku_count") or 0), float(row.get("ub_util_pct") or 0.0),
        float(row.get("achieved_util_pct") or 0.0), float(row.get("gap_to_ub_pct") or 0.0),
        float(row.get("rigid_pct") or 0.0), str(row.get("binding") or ""),
        str(row.get("case_json") or "{}"), str(row.get("created_at") or ""),
    )
    with ledger._lock, ledger._conn:  # noqa: SLF001
        exists = ledger._conn.execute(  # noqa: SLF001
            "SELECT 1 FROM hard_cases WHERE case_id = ? LIMIT 1", (values[0],)
        ).fetchone()
        if exists:
            return False
        marks = ", ".join("?" for _ in _HARD_COLUMNS.split(","))
        ledger._conn.execute(  # noqa: SLF001
            f"INSERT INTO hard_cases ({_HARD_COLUMNS}) VALUES ({marks})", values
        )
    return True
