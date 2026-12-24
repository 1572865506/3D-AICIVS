"""
防过拟合泛化基准评测运行器（P0 / R1）。

用途：
- 统一运行 dev / val / frozen / frozen_v2 泛化测试套件，经 InputAdapter 解析后调用 solve_with_engine；
- 对每个实例调用 compute_bounds 计算四维物理松弛紧上界（volume/weight/floor/orient）；
- 所有求解结果强制通过统一硬约束门禁 validate_plan_hard_constraints 复检；
- 汇总核心泛化指标：平均利用率、相对物理紧上界差距（avg_gap_to_ub_pct / worst_gap_to_ub）、
  P10 利用率、最差实例、硬约束违规数、P95 耗时。

输入/输出：
- CLI 参数：--suite dev|val|frozen|frozen_v2, --engine legacy|v2|auto, --budget 5, --limit N, --out PATH
- 输出：精简终端摘要 + 可选 JSON 报告文件

被谁调用：
- 命令行执行 `python bench/run_bench.py --suite frozen_v2 --engine auto --budget 3 --limit 5`
"""
import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.adapter import solve_with_engine
from backend.solver_v2.engine.bounds import compute_bounds
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints

SUITE_FILES: Dict[str, Path] = {
    "dev": PROJECT_ROOT / "bench" / "suites" / "dev_suite.json",
    "val": PROJECT_ROOT / "bench" / "suites" / "val_suite.json",
    "frozen": PROJECT_ROOT / "bench" / "suites" / "frozen_test_suite.json",
    "frozen_v2": PROJECT_ROOT / "bench" / "suites" / "frozen_v2_suite.json",
}


def _percentile(values: List[float], p: float) -> float:
    """计算线性插值分位数（p ∈ [0, 100]）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


def load_suite(suite_name: str, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """加载指定套件的用例列表。"""
    if suite_name not in SUITE_FILES:
        raise ValueError(f"不支持的套件: {suite_name!r}，可选: {list(SUITE_FILES)}")
    path = SUITE_FILES[suite_name]
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = list(data.get("cases", []))
    if limit is not None and limit > 0:
        cases = cases[:limit]
    return cases


def evaluate_suite(
    suite_name: str,
    *,
    engine: str = "legacy",
    budget_s: float = 5.0,
    limit: Optional[int] = None,
    seed: int = 42,
) -> Dict[str, Any]:
    """执行整套泛化评测并聚合核心指标（含 R1 实例级物理紧上界）。"""
    cases = load_suite(suite_name, limit=limit)
    records: List[Dict[str, Any]] = []

    for case in cases:
        try:
            container_spec = InputAdapter.parse_container(case["container"])
            cargo_skus = InputAdapter.parse_cargo_list(case["manifest"])
            bounds = compute_bounds(container_spec, cargo_skus)

            plan = solve_with_engine(
                container_spec,
                cargo_skus,
                engine=engine,
                budget_s=budget_s,
                seed=seed,
            )
            # 二次独立复检：确保基准层不盲信引擎自报指标
            recheck = validate_plan_hard_constraints(
                container_spec,
                plan.raw_placements,
                cargo_skus,
            )
            util_pct = float(plan.score.volume_utilization_pct)
            gap_to_ub_pct = round(max(0.0, bounds.ub_util_pct - util_pct), 4)

            records.append(
                {
                    "case_id": case["case_id"],
                    "family": case["family"],
                    "status": "OK" if recheck.is_valid else "VIOLATED",
                    "container": container_spec.code,
                    "sku_count": len(cargo_skus),
                    "placed_count": plan.score.placed_count,
                    "unplaced_count": plan.score.unplaced_count,
                    "utilization_pct": util_pct,
                    "theoretical_upper_bound_pct": plan.score.theoretical_upper_bound_pct,
                    "upper_bound_gap_pct": plan.score.upper_bound_gap_pct,
                    "ub_util_pct": bounds.ub_util_pct,
                    "binding": bounds.binding,
                    "gap_to_ub_pct": gap_to_ub_pct,
                    "hard_violations": recheck.total_hard_violations,
                    "collision_count": recheck.collision_count,
                    "oob_count": recheck.oob_count,
                    "upright_display_violations": recheck.upright_display_violations,
                    "heavy_on_light_violations": recheck.heavy_on_light_violations,
                    "multistop_lifo_violations": recheck.multistop_lifo_violations,
                    "is_valid": recheck.is_valid,
                    "runtime_s": plan.runtime_s,
                }
            )
        except Exception as exc:
            records.append(
                {
                    "case_id": case.get("case_id", "UNKNOWN"),
                    "family": case.get("family", "unknown"),
                    "status": "CRASHED",
                    "error": f"{type(exc).__name__}: {exc}",
                    "container": str(case.get("container", "")),
                    "sku_count": len(case.get("manifest", [])),
                    "placed_count": 0,
                    "unplaced_count": 0,
                    "utilization_pct": 0.0,
                    "theoretical_upper_bound_pct": 0.0,
                    "upper_bound_gap_pct": 0.0,
                    "ub_util_pct": 0.0,
                    "binding": "volume",
                    "gap_to_ub_pct": 0.0,
                    "hard_violations": 1,
                    "collision_count": 0,
                    "oob_count": 0,
                    "upright_display_violations": 0,
                    "heavy_on_light_violations": 0,
                    "multistop_lifo_violations": 0,
                    "is_valid": False,
                    "runtime_s": 0.0,
                }
            )

    utils = [r["utilization_pct"] for r in records]
    gaps = [r["upper_bound_gap_pct"] for r in records]
    ub_gaps = [r["gap_to_ub_pct"] for r in records]
    runtimes = [r["runtime_s"] for r in records]
    worst = min(records, key=lambda r: r["utilization_pct"]) if records else None
    worst_ub_gap = max(records, key=lambda r: r["gap_to_ub_pct"]) if records else None

    summary = {
        "suite": suite_name,
        "engine": engine,
        "budget_s": float(budget_s),
        "case_count": len(records),
        "avg_utilization_pct": round(sum(utils) / max(len(utils), 1), 4),
        "avg_upper_bound_gap_pct": round(sum(gaps) / max(len(gaps), 1), 4),
        "avg_gap_to_ub_pct": round(sum(ub_gaps) / max(len(ub_gaps), 1), 4),
        "p10_utilization_pct": round(_percentile(utils, 10.0), 4),
        "worst_case": (
            {
                "case_id": worst["case_id"],
                "family": worst["family"],
                "utilization_pct": worst["utilization_pct"],
            }
            if worst is not None
            else None
        ),
        "worst_gap_to_ub": (
            {
                "case_id": worst_ub_gap["case_id"],
                "family": worst_ub_gap["family"],
                "gap_to_ub_pct": worst_ub_gap["gap_to_ub_pct"],
                "utilization_pct": worst_ub_gap["utilization_pct"],
                "ub_util_pct": worst_ub_gap["ub_util_pct"],
                "binding": worst_ub_gap["binding"],
            }
            if worst_ub_gap is not None
            else None
        ),
        "total_hard_violations": sum(int(r["hard_violations"]) for r in records),
        "valid_cases": sum(1 for r in records if r["is_valid"]),
        "crashed_cases": sum(1 for r in records if r.get("status") == "CRASHED"),
        "p95_runtime_s": round(_percentile(runtimes, 95.0), 4),
        "total_runtime_s": round(sum(runtimes), 4),
    }

    return {"summary": summary, "cases": records}


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="3D-AICIVS 泛化基准评测运行器")
    parser.add_argument(
        "--suite",
        choices=("dev", "val", "frozen", "frozen_v2"),
        default="dev",
    )
    parser.add_argument("--engine", choices=("legacy", "v2", "auto", "rsi"), default="legacy")
    parser.add_argument("--budget", type=float, default=5.0, help="单实例时间预算（秒）")
    parser.add_argument("--limit", type=int, default=None, help="仅运行前 N 个实例")
    parser.add_argument("--seed", type=int, default=42, help="求解随机种子")
    parser.add_argument("--out", type=str, default=None, help="结果 JSON 输出路径")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    report = evaluate_suite(
        args.suite,
        engine=args.engine,
        budget_s=args.budget,
        limit=args.limit,
        seed=args.seed,
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    s = report["summary"]
    worst_str = (
        f"{s['worst_case']['case_id']}({s['worst_case']['utilization_pct']:.2f}%)"
        if s["worst_case"]
        else "N/A"
    )
    worst_gap_str = (
        f"{s['worst_gap_to_ub']['case_id']}({s['worst_gap_to_ub']['gap_to_ub_pct']:.2f}%)"
        if s["worst_gap_to_ub"]
        else "N/A"
    )
    print(
        f"[BENCH] suite={s['suite']} engine={s['engine']} n={s['case_count']} | "
        f"avg_util={s['avg_utilization_pct']:.2f}% | avg_gap_ub={s['avg_gap_to_ub_pct']:.2f}% | "
        f"p10={s['p10_utilization_pct']:.2f}% | worst={worst_str} | "
        f"worst_gap_ub={worst_gap_str} | hard_viols={s['total_hard_violations']} | "
        f"p95_t={s['p95_runtime_s']:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
