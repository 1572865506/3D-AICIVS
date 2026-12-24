#!/usr/bin/env python3
"""
RSI 盲测 A/B 评估器：回答「训练这么多天到底有没有让装箱变好」。

用途：
- 用**训练从未见过的题目**（种子号取高位、避开所有训练/挖题/测试用过的区间），
  对比「当前冠军基因组」与「Gen-0 种子基因组」在 6 大货单场景上的真实装箱效果；
- 输出逐场景、逐题的利用率/紧上界差距/刚性履约/硬违规，以及胜负计数；
- 不修改任何训练产物，只读 `active_champion.json` / 算子 / 模型。

为什么需要它：
- 训练自带的 dev/val/frozen 题集会被反复用于晋升判定，早已带选择偏差；
- 旗舰审计只有 5 道固定题且每 20 周期复用，同样不构成盲测；
- 只有「新种子 + 与训练同口径的步数预算」才能公平回答训练是否有效。

输入/输出：
- 输入：data_dir（含 active_champion.json）、每场景题数、种子基数、步数/并发
- 输出：终端对比表 + JSON 报告（--out）

被谁调用：开发者终端手工做验收（不进入 daemon 主循环）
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

# 训练用的步数下限是 20000；盲测必须与训练同口径，否则比的是"算力差异"而不是"进化效果"
os.environ.setdefault("RSI_EVAL_STEP_FLOOR", "20000")

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.case_synth import synthesize_niche_case  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES, build_seed_genomes  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator  # noqa: E402
from backend.solver_v2.rsi.registry import OperatorRegistry  # noqa: E402

# 训练/挖题/测试用过的种子都 < 12000（挖题 2000+周期×13，合成补题 7000~7999），
# 盲测统一从 90000 起，确保历史任何代码路径都没碰过这些题
DEFAULT_SEED_BASE = 90000


def _aggregate(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把一个基因组的逐题记录压成对比指标。"""
    if not records:
        return {"cases": 0}
    n = len(records)
    return {
        "cases": n,
        "util_avg": round(sum(float(r.get("utilization_pct", 0.0)) for r in records) / n, 3),
        "gap_avg": round(sum(float(r.get("gap_to_ub_pct", 100.0)) for r in records) / n, 3),
        "rigid_avg": round(sum(float(r.get("rigid_fulfillment_pct", 0.0)) for r in records) / n, 3),
        "valid_cases": sum(1 for r in records if r.get("is_valid")),
        "hard_violations": sum(int(r.get("hard_violations", 0)) for r in records),
    }


def run_blind_eval(
    data_dir: Path,
    *,
    cases_per_niche: int = 6,
    seed_base: int = DEFAULT_SEED_BASE,
    max_steps: int = 6000,
    budget_s: float = 2.5,
    workers: int = 8,
) -> Dict[str, Any]:
    """对每个场景生成盲测题，比较冠军与 Gen-0 种子。"""
    ledger = RSILedger(data_dir / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=data_dir)
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    seeds = build_seed_genomes()

    plan: List[Dict[str, Any]] = []
    for idx, niche in enumerate(NICHES):
        fresh = [synthesize_niche_case(niche, seed_base + idx * 1000 + i)
                 for i in range(max(1, int(cases_per_niche)))]
        plan.append({
            "niche": niche,
            "cases": fresh,
            "champion": archive.get_genome_for_niche(niche),
            "seed": seeds[niche],
        })

    pairs = []
    for item in plan:
        pairs.append((item["champion"], item["cases"]))
        pairs.append((item["seed"], item["cases"]))

    with ParallelEvaluator(registry=registry, workers=workers, deterministic=True,
                           max_steps=max_steps, budget_s=budget_s, seed=42) as ev:
        results = ev.evaluate_many(pairs, max_steps=max_steps, budget_s=budget_s, seed=42)

    out: Dict[str, Any] = {"data_dir": str(data_dir), "seed_base": seed_base,
                           "cases_per_niche": cases_per_niche, "max_steps": max_steps,
                           "niches": {}, "errors": []}
    for pos, item in enumerate(plan):
        champ_rec, _ = results[pos * 2]
        seed_rec, _ = results[pos * 2 + 1]
        for rec in list(champ_rec) + list(seed_rec):
            if rec.get("reasons") and not rec.get("is_valid"):
                out["errors"].append({"case": rec.get("case_id"), "reasons": rec.get("reasons")[:3]})

        champ_agg = _aggregate(champ_rec)
        seed_agg = _aggregate(seed_rec)
        by_id = {str(r.get("case_id")): r for r in seed_rec}
        wins = ties = losses = 0
        per_case = []
        for rec in champ_rec:
            cid = str(rec.get("case_id"))
            other = by_id.get(cid) or {}
            du = float(rec.get("utilization_pct", 0.0)) - float(other.get("utilization_pct", 0.0))
            if du > 0.5:
                wins += 1
            elif du < -0.5:
                losses += 1
            else:
                ties += 1
            per_case.append({
                "case_id": cid,
                "champion_util": round(float(rec.get("utilization_pct", 0.0)), 3),
                "seed_util": round(float(other.get("utilization_pct", 0.0)), 3),
                "delta_util": round(du, 3),
                "champion_rigid": round(float(rec.get("rigid_fulfillment_pct", 0.0)), 2),
                "seed_rigid": round(float(other.get("rigid_fulfillment_pct", 0.0)), 2),
                "champion_valid": bool(rec.get("is_valid")),
                "seed_valid": bool(other.get("is_valid")),
            })
        champ_agg.update({
            "delta_util": round(champ_agg.get("util_avg", 0.0) - seed_agg.get("util_avg", 0.0), 3),
            "delta_gap": round(champ_agg.get("gap_avg", 0.0) - seed_agg.get("gap_avg", 0.0), 3),
            "delta_rigid": round(champ_agg.get("rigid_avg", 0.0) - seed_agg.get("rigid_avg", 0.0), 3),
            "wins": wins, "ties": ties, "losses": losses,
        })
        out["niches"][item["niche"]] = {
            "genome_id": item["champion"].genome_id,
            "seed_genome_id": item["seed"].genome_id,
            "champion": champ_agg,
            "baseline": seed_agg,
            "per_case": per_case,
        }

    values = [v for v in out["niches"].values() if v["champion"].get("cases")]
    if values:
        out["summary"] = {
            "niches": len(values),
            "avg_champion_util": round(sum(v["champion"]["util_avg"] for v in values) / len(values), 3),
            "avg_baseline_util": round(sum(v["baseline"]["util_avg"] for v in values) / len(values), 3),
            "avg_delta_util": round(sum(v["champion"]["delta_util"] for v in values) / len(values), 3),
            "niches_improved": sum(1 for v in values if v["champion"]["delta_util"] > 0.5),
            "niches_degraded": sum(1 for v in values if v["champion"]["delta_util"] < -0.5),
            "regressions_hard_violation": sum(1 for v in values if v["champion"]["hard_violations"] > 0),
        }
    ledger.close()
    return out


def _print_report(report: Dict[str, Any]) -> None:
    """终端对比表：一眼看出每个场景是否真的涨了。"""
    print(f"{'场景':<20}{'冠军%':>9}{'种子%':>9}{'Δ利用率':>10}{'Δ刚性':>9}{'胜/平/负':>12}{'硬违规':>8}")
    print("-" * 80)
    for niche, item in report["niches"].items():
        c, b = item["champion"], item["baseline"]
        record = "{}/{}/{}".format(c["wins"], c["ties"], c["losses"])
        print(f"{niche:<20}{c['util_avg']:>9.2f}{b['util_avg']:>9.2f}{c['delta_util']:>+10.2f}"
              f"{c['delta_rigid']:>+9.2f}{record:>12}"
              f"{c['hard_violations']:>8}")
    s = report.get("summary") or {}
    print("-" * 80)
    print(f"总平均：冠军 {s.get('avg_champion_util')}% vs 种子 {s.get('avg_baseline_util')}%"
          f"（Δ {s.get('avg_delta_util'):+.2f} 个百分点）")
    print(f"涨分场景 {s.get('niches_improved')} / 退步场景 {s.get('niches_degraded')}"
          f" / 冠军硬违规场景 {s.get('regressions_hard_violation')}")


def main() -> int:
    ap = argparse.ArgumentParser(description="RSI 盲测 A/B：冠军 vs Gen-0 种子")
    ap.add_argument("--data-dir", default="data/rsi_lab_mirror")
    ap.add_argument("--cases", type=int, default=6)
    ap.add_argument("--seed-base", type=int, default=DEFAULT_SEED_BASE)
    ap.add_argument("--max-steps", type=int, default=6000)
    ap.add_argument("--budget-s", type=float, default=2.5)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    report = run_blind_eval(
        Path(args.data_dir), cases_per_niche=args.cases, seed_base=args.seed_base,
        max_steps=args.max_steps, budget_s=args.budget_s, workers=args.workers,
    )
    _print_report(report)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n报告已写入 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
