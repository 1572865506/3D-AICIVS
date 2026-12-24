"""
账本与错题本的一次性清理（T4：「不物理删除、只追加标记」）。

用途：
- 修复 P4：同一次蒸馏晋升写了两行账本（`archive.promote_elite` + `distiller` 各一行），
  把重复行标记为 `reject_reason='DUP_RECORD'`、`promoted=0`（保留审计痕迹）；
- 修复 P7：错题本按场景重平衡，超过 `RSI_MINE_CAP_PER_NICHE` 的题移到 `hard_cases_archive`。

输入/输出：
- 输入：`data/rsi/rsi_ledger.db`
- 输出：账本标记更新、`hard_cases_archive` 归档表、清理前后统计

被谁调用：
- 部署前人工执行：`python -m backend.solver_v2.rsi.tools.ledger_cleanup [--apply] [--rebalance-hard-cases]`
- **默认 dry-run**，只有显式 `--apply` 才写库。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(str(path))


def find_duplicate_promotions(conn: sqlite3.Connection) -> Dict[str, int]:
    """统计"同一 niche + created_at、promoted=1、dev_util=0、metrics='{}'"的重复行。"""
    rows = conn.execute(
        """
        SELECT niche, created_at, COUNT(*) AS c
        FROM generations
        WHERE promoted = 1 AND COALESCE(dev_util, 0) = 0 AND COALESCE(metrics_json, '{}') = '{}'
        GROUP BY niche, created_at HAVING c > 1
        """
    ).fetchall()
    return {f"{n}@{t}": int(c) for n, t, c in rows}


def mark_duplicates(conn: sqlite3.Connection, apply: bool) -> int:
    """保留每组第一条，其余标记 DUP_RECORD。返回被标记的行数。"""
    groups = conn.execute(
        """
        SELECT niche, created_at, MIN(id), COUNT(*)
        FROM generations
        WHERE promoted = 1 AND COALESCE(dev_util, 0) = 0 AND COALESCE(metrics_json, '{}') = '{}'
        GROUP BY niche, created_at HAVING COUNT(*) > 1
        """
    ).fetchall()
    total = 0
    for niche, created_at, keep_id, count in groups:
        dup_ids = [r[0] for r in conn.execute(
            "SELECT id FROM generations WHERE niche=? AND created_at=? AND id>? "
            "AND promoted=1 AND COALESCE(dev_util,0)=0 AND COALESCE(metrics_json,'{}')='{}'",
            (niche, created_at, keep_id),
        )]
        total += len(dup_ids)
        if apply and dup_ids:
            conn.executemany(
                "UPDATE generations SET promoted=0, reject_reason='DUP_RECORD' WHERE id=?",
                [(i,) for i in dup_ids],
            )
        print(f"  {niche} @ {created_at}: 共 {count} 行，保留 id={keep_id}，标记 {len(dup_ids)} 行")
    if apply and conn.total_changes:
        conn.commit()
    return total


def rebalance_hard_cases(conn: sqlite3.Connection, cap: int, apply: bool) -> int:
    """每个场景按 gap 降序保留前 cap 道，其余移到 hard_cases_archive。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hard_cases_archive AS
        SELECT * FROM hard_cases WHERE 0
        """
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(hard_cases)")]
    if "archived_at" not in {r[1] for r in conn.execute("PRAGMA table_info(hard_cases_archive)")}:
        try:
            conn.execute("ALTER TABLE hard_cases_archive ADD COLUMN archived_at TEXT")
        except sqlite3.OperationalError:
            pass
    moved = 0
    niches = [r[0] for r in conn.execute("SELECT DISTINCT niche FROM hard_cases")]
    for niche in niches:
        ids = [r[0] for r in conn.execute(
            "SELECT case_id FROM hard_cases WHERE niche=? ORDER BY COALESCE(gap_to_ub_pct,0) DESC, case_id",
            (niche,),
        )]
        extra = ids[cap:]
        print(f"  {niche}: 共 {len(ids)} 道，保留 {min(len(ids), cap)}，归档 {len(extra)}")
        moved += len(extra)
        if apply and extra:
            mark = ",".join("?" for _ in extra)
            conn.execute(f"INSERT OR REPLACE INTO hard_cases_archive ({','.join(cols)}) "
                         f"SELECT {','.join(cols)} FROM hard_cases WHERE case_id IN ({mark})", extra)
            conn.execute(f"DELETE FROM hard_cases WHERE case_id IN ({mark})", extra)
    if apply and conn.total_changes:
        conn.commit()
    return moved


def count_true_promotions(conn: sqlite3.Connection) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM generations WHERE promoted=1 "
        "AND COALESCE(reject_reason,'') NOT IN ('DUP_RECORD','REBASELINE')"
    ).fetchone()[0])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="账本重复清理 / 错题本重平衡（默认 dry-run）")
    parser.add_argument("--apply", action="store_true", help="真正写库（缺省只统计）")
    parser.add_argument("--rebalance-hard-cases", action="store_true")
    parser.add_argument("--cap", type=int, default=int(os.environ.get("RSI_MINE_CAP_PER_NICHE") or 60))
    parser.add_argument("--db", default=str(PROJECT_ROOT / "data" / "rsi" / "rsi_ledger.db"))
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    if not db_path.exists():
        print(f"账本不存在: {db_path}", file=sys.stderr)
        return 1
    conn = _connect(db_path)
    print(f"账本: {db_path} | 模式: {'APPLY' if args.apply else 'DRY-RUN'}")
    before = conn.execute("SELECT COUNT(*), SUM(promoted) FROM generations").fetchone()
    print(f"清理前: 总行 {before[0]}，promoted 行 {before[1]}，真实晋升 {count_true_promotions(conn)}")
    print("重复晋升记录：")
    dups = find_duplicate_promotions(conn)
    for key, c in list(dups.items())[:20]:
        print(f"  {key}: {c} 行")
    marked = mark_duplicates(conn, args.apply)
    print(f"重复标记: {marked} 行")
    if args.rebalance_hard_cases:
        moved = rebalance_hard_cases(conn, max(1, args.cap), args.apply)
        print(f"错题归档: {moved} 道（cap={args.cap}）")
    after = conn.execute("SELECT COUNT(*), SUM(promoted) FROM generations").fetchone()
    print(f"清理后: 总行 {after[0]}，promoted 行 {after[1]}，真实晋升 {count_true_promotions(conn)}")
    if not args.apply:
        print("（dry-run：未写库；加 --apply 生效）")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
