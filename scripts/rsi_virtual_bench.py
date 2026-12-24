#!/usr/bin/env python3
"""
虚拟货单基准：用客户视角生成的货单池考当前冠军，并如实报告「装不进去」的比例。

用途：
- 回答"模型能不能应付真实客户货单"：给出求解成功率、硬违规数、利用率/紧上界差距/
  刚性履约分布，并按发货方画像分组；
- 同时对照 Gen-0 种子基因组，看训练到底拉了多少；
- **不做任何"题目太难就换题"的处理**：装不进去的题留在报告里，那是模型与考题设计
  需要改进的信号，而不是数据问题。

用法：
  python scripts/rsi_virtual_bench.py --count 40                       # 现场生成并评测
  python scripts/rsi_virtual_bench.py --pool data/rsi/virtual_orders_sample.jsonl
  python scripts/rsi_virtual_bench.py --count 40 --blind               # 盲测种子区间

被谁调用：开发者终端手工验收
"""
import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("RSI_EVAL_STEP_FLOOR", "20000")

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.genome import build_seed_genomes  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.order_factory import (  # noqa: E402
    BLIND_SEED_RANGE, TRAIN_SEED_RANGE, generate_batch, score_case,
)
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator  # noqa: E402
from backend.solver_v2.rsi.registry import OperatorRegistry  # noqa: E402


def _load_pool(args) -> List[Dict[str, Any]]:
    if args.pool:
        return [json.loads(line) for line in Path(args.pool).read_text(encoding="utf-8").splitlines() if line.strip()]
    span = BLIND_SEED_RANGE if args.blind else TRAIN_SEED_RANGE
    return generate_batch(int(args.count), seed_base=span[0], span=span)


def _agg(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = max(1, len(records))
    solved = sum(1 for r in records if int(r.get("placed_count", 0)) > 0)
    return {
        "cases": len(records),
        "solved": solved,
        "solve_rate": round(solved / n, 4),
        "invalid": sum(1 for r in records if not r.get("is_valid")),
        "hard_violations": sum(int(r.get("hard_violations", 0)) for r in records),
        "util_avg": round(sum(float(r.get("utilization_pct", 0.0)) for r in records) / n, 2),
        "gap_avg": round(sum(float(r.get("gap_to_ub_pct", 100.0)) for r in records) / n, 2),
        "rigid_avg": round(sum(float(r.get("rigid_fulfillment_pct", 0.0)) for r in records) / n, 2),
        "zero_place_cases": [r.get("case_id") for r in records if int(r.get("placed_count", 0)) == 0],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="虚拟货单基准：冠军 vs 种子")
    ap.add_argument("--data-dir", default="data/rsi")
    ap.add_argument("--pool", default="")
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--blind", action="store_true")
    ap.add_argument("--max-steps", type=int, default=6000)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    pool = _load_pool(args)
    d = Path(args.data_dir)
    ledger = RSILedger(d / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=d)
    archive = MAPElitesArchive(data_dir=d, ledger=ledger)
    seeds = build_seed_genomes()

    pairs, meta = [], []
    for case in pool:
        niche = score_case(case)["niche"]
        pairs.append((archive.get_genome_for_niche(niche), [case]))
        meta.append((case, niche))
    pairs += [(seeds[n], [c]) for c, n in meta]

    with ParallelEvaluator(registry=registry, workers=args.workers, deterministic=True,
                           max_steps=args.max_steps, budget_s=2.5, seed=42) as ev:
        res = ev.evaluate_many(pairs, max_steps=args.max_steps, budget_s=2.5, seed=42)

    champ_recs = [res[i][0][0] for i in range(len(meta))]
    seed_recs = [res[len(meta) + i][0][0] for i in range(len(meta))]
    champ, seed = _agg(champ_recs), _agg(seed_recs)

    def line(name: str, a: Dict[str, Any]) -> str:
        return (f"  {name:22s} 解题率 {a['solve_rate']:6.1%}  无效 {a['invalid']:2d}  "
                f"硬违规 {a['hard_violations']:2d}  利用率 {a['util_avg']:6.2f}  "
                f"gap {a['gap_avg']:6.2f}  刚性 {a['rigid_avg']:6.1f}")

    print(f"货单池: {len(pool)} 张（步数 {args.max_steps}，确定性）\n")
    print(line("冠军基因组", champ))
    print(line("Gen-0 种子", seed))
    print(f"\n  利用率差 Δ = {champ['util_avg'] - seed['util_avg']:+.2f} 个百分点")
    if champ["zero_place_cases"]:
        print(f"  冠军完全装不进去的题: {len(champ['zero_place_cases'])} 张")
        for cid in champ["zero_place_cases"][:8]:
            print(f"    - {cid}")

    by_profile: Dict[str, List[Dict[str, Any]]] = {}
    for (case, _), rec in zip(meta, champ_recs):
        by_profile.setdefault(str((case.get("meta") or {}).get("profile")), []).append(rec)
    print("\n  按发货方画像（冠军）：")
    for name, recs in sorted(by_profile.items()):
        a = _agg(recs)
        print(f"    {name:24s} n={a['cases']:2d} 解题率 {a['solve_rate']:5.0%} "
              f"利用率 {a['util_avg']:6.2f} gap {a['gap_avg']:6.2f} 刚性 {a['rigid_avg']:6.1f}")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({
            "pool_size": len(pool), "champion": champ, "seed": seed,
            "cases": [{"case_id": c.get("case_id"), "niche": n,
                       "profile": (c.get("meta") or {}).get("profile"),
                       "champion": {k: v for k, v in cc.items() if k != "placements"},
                       "seed": {k: v for k, v in ss.items() if k != "placements"}}
                      for (c, n), cc, ss in zip(meta, champ_recs, seed_recs)],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {out_path}")
    ledger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
