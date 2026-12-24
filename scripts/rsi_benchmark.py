#!/usr/bin/env python3
"""
练功房「固定基准」评测：给战力一个不随挖题漂移的可比口径。

为什么需要：
- dev 套件会持续吸入对抗挖题（hard_cases），同一场景的利用率随题目变难而下降，
  导致「代数在涨、利用率在跌」的假象，无法判断真实进步。
- 本脚本只用**套件原生题**（`ledger=None`，不含任何挖出来的错题）评测当前 6 个场景的精英，
  输出可与历史直接对比的战力表。

输入/输出：
- 输入：active_champion.json、bench/suites/*.json、可选 `--limit/--max-steps`
- 输出：终端表格 + `data/rsi/reports/benchmark_latest.json`

被谁调用：
- 人工巡检（`python scripts/rsi_benchmark.py`）、每日报告、发布前回归。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.curriculum import load_cases_for_niche  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator  # noqa: E402
from backend.solver_v2.rsi.registry import OperatorRegistry  # noqa: E402


def run_benchmark(data_dir: Path, limit: int, max_steps: int, workers: int) -> dict:
    registry = OperatorRegistry()
    ledger = RSILedger(data_dir / "rsi_ledger.db")
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    rows = []
    with ParallelEvaluator(registry=registry, workers=workers, max_steps=max_steps) as evaluator:
        for niche in NICHES:
            genome = archive.get_genome_for_niche(niche)
            # 关键：ledger=None → 只取套件原生题，保证跨天可比
            cases = load_cases_for_niche("dev", niche, limit=limit, ledger=None)
            if not cases:
                continue
            records, fit = evaluator.evaluate_suite(genome, cases, max_steps=max_steps, budget_s=8.0)
            overbooked = sum(1 for r in records if r.get("rigid_overbooked"))
            rows.append({
                "niche": niche,
                "label_zh": getattr(genome, "label_zh", niche),
                "generation": int(genome.generation),
                "cases": len(cases),
                "util_pct": round(fit.avg_utilization_pct, 4),
                "gap_pp": round(fit.avg_gap_to_ub_pct, 4),
                "rigid_pct": round(fit.avg_rigid_fulfillment_pct, 4),
                "valid": bool(fit.is_valid),
                "policy_bound": bool(getattr(genome.operators, "policy_id", None)),
                "rigid_overbooked_cases": overbooked,
                "rigid_raw_pct": round(sum(float(r.get("rigid_raw_pct", 0)) for r in records) / max(1, len(records)), 4),
            })
    avg = sum(r["util_pct"] for r in rows) / len(rows) if rows else 0.0
    return {
        "kind": "fixed_benchmark",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit_per_niche": limit,
        "max_steps": max_steps,
        "average_util_pct": round(avg, 4),
        "rows": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="固定基准战力评测（不含对抗挖题）")
    parser.add_argument("--data-dir", default=os.environ.get("RSI_DATA_DIR") or str(PROJECT_ROOT / "data" / "rsi"))
    parser.add_argument("--limit", type=int, default=4, help="每场景使用的原生题数")
    parser.add_argument("--max-steps", type=int, default=6000)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    result = run_benchmark(data_dir, args.limit, args.max_steps, args.workers)

    out = data_dir / "reports" / "benchmark_latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0

    print(f"固定基准（每场景 {args.limit} 道原生题，不含挖题）  {result['generated_at']}")
    print(f"{'场景':<18}{'代数':>8}{'利用率':>10}{'距上界':>10}{'刚性(有效)':>10}{'原始':>8}{'超订题':>7}  策略")
    for r in result["rows"]:
        print(f"{r['niche']:<18}Gen-{r['generation']:<4}{r['util_pct']:>9.2f}%{r['gap_pp']:>9.2f}pp"
              f"{r['rigid_pct']:>9.1f}%{r['rigid_raw_pct']:>7.1f}%{r['rigid_overbooked_cases']:>6d}  "
              f"{'✅' if r['policy_bound'] else '—'}")
    print(f"{'平均':<18}{'':>8}{result['average_util_pct']:>9.2f}%")
    print(f"\n已写入: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
