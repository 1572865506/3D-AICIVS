"""
W6.2 gap 分解探针：把「UB − 生产解」拆成上界松弛与算法可达两部分。

用途：
- 从北极星固定集取 24 题（每画像 3 题）；
- 每题跑四档：生产口径、10× 步数、长预算（RSI）、老单体长预算；
- 输出：
  - 上界松弛 = UB − 最佳长预算解（长预算也拿不到，大概率 UB 太松）；
  - 算法可达 = 最佳长预算解 − 生产口径解（预算/效率瓶颈）；
- 决策：算法可达平均 <2pp → 停止大规模调参；>5pp → 优先提速。

输入/输出：
- 输入：--data-dir / --limit / --prod-budget / --prod-steps / --long-budget
- 输出：data/rsi/reports/gap_probe/<date>.json + .md

被谁调用：
- 运维手动、W6 阶段决策
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.adapter import solve_with_engine  # noqa: E402
from backend.solver_v2.engine.bounds import compute_bounds  # noqa: E402
from backend.solver_v2.engine.step_budget import ExecutionBudget  # noqa: E402
from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.facade import solve_rsi_plan  # noqa: E402
from backend.solver_v2.rsi.order_factory import PROFILE_NAMES, generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402

FIXED_SEED_START, FIXED_SEED_END = 98000, 98179
PER_PROFILE = 3


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pick_cases(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """按画像各取 PER_PROFILE 题（自然分布，不人为造场景）。"""
    picked: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {p: 0 for p in PROFILE_NAMES}
    for seed in range(FIXED_SEED_START, FIXED_SEED_END + 1):
        case = generate_order(seed)
        profile = str((case.get("meta") or {}).get("profile") or "unknown")
        if counts.get(profile, 0) >= PER_PROFILE:
            continue
        counts[profile] = counts.get(profile, 0) + 1
        picked.append(case)
        if all(counts.get(p, 0) >= PER_PROFILE for p in PROFILE_NAMES):
            break
    return picked[: int(limit)] if limit else picked


def _calib_steps(data_dir: Path) -> Optional[int]:
    try:
        payload = json.loads((data_dir / "budget_calibration.json").read_text(encoding="utf-8"))
        value = int(payload.get("prod_equiv_steps") or 0)
        return value if value > 0 else None
    except (OSError, ValueError, TypeError):
        return None


def _rsi_eval(container, skus, archive, budget: ExecutionBudget, budget_s: float) -> tuple[float, bool, int]:
    plan = solve_rsi_plan(container, skus, budget_s=budget_s, seed=42, archive=archive,
                          options={"record_hard_cases": False, "exec_budget": budget})
    return (
        float(plan.score.volume_utilization_pct),
        bool(getattr(plan.score, "is_valid", True)),
        int(getattr(plan.score, "hard_violation_count", 0) or 0),
    )


def probe(data_dir: Path, *, limit: Optional[int] = None, prod_budget: float = 10.0,
          prod_steps: Optional[int] = None, long_budget: float = 600.0) -> Dict[str, Any]:
    archive = MAPElitesArchive(data_dir=data_dir)
    prod_steps = prod_steps or _calib_steps(data_dir)
    rows: List[Dict[str, Any]] = []
    for case in _pick_cases(limit):
        try:
            container = InputAdapter.parse_container(case["container"])
            skus = InputAdapter.parse_cargo_list(case["manifest"])
            ub = float(compute_bounds(container, skus).ub_util_pct)
            prod, prod_valid, prod_hv = _rsi_eval(
                container, skus, archive,
                ExecutionBudget(max_steps=prod_steps, wall_timeout_s=prod_budget,
                                deterministic=False), prod_budget)
            tenx_steps = (prod_steps * 10) if prod_steps else None
            tenx, tenx_valid, tenx_hv = _rsi_eval(
                container, skus, archive,
                ExecutionBudget(max_steps=tenx_steps, wall_timeout_s=prod_budget * 10,
                                deterministic=False), prod_budget * 10)
            long, long_valid, long_hv = _rsi_eval(
                container, skus, archive,
                ExecutionBudget(max_steps=None, wall_timeout_s=long_budget,
                                deterministic=False), long_budget)
            leg_plan = solve_with_engine(container, skus, engine="legacy",
                                         budget_s=long_budget, seed=42)
            legacy = float(leg_plan.score.volume_utilization_pct)
            legacy_valid = bool(getattr(leg_plan.score, "is_valid", True))
            best_long = max(long, legacy)
            rows.append({
                "case_id": case["case_id"],
                "profile": (case.get("meta") or {}).get("profile") or "unknown",
                "ub": round(ub, 4), "prod": round(prod, 4), "tenx": round(tenx, 4),
                "long": round(long, 4), "legacy_long": round(legacy, 4),
                "prod_valid": prod_valid, "long_valid": long_valid, "legacy_valid": legacy_valid,
                "hard_violations": prod_hv + tenx_hv + long_hv,
                "ub_slack": round(ub - best_long, 4),
                "reachable": round(best_long - prod, 4),
            })
        except Exception as exc:  # noqa: BLE001 - 单题失败跳过
            print(f"[gap_probe] {case.get('case_id')} failed: {type(exc).__name__}: {exc}")
    summary: Dict[str, Any] = {"overall": {}, "profiles": {}}
    if rows:
        def _agg(items):
            reachable = [r["reachable"] for r in items]
            slack = [r["ub_slack"] for r in items]
            return {"cases": len(items),
                    "reachable_mean": round(sum(reachable) / len(reachable), 4),
                    "ub_slack_mean": round(sum(slack) / len(slack), 4),
                    "reachable_max": round(max(reachable), 4)}
        summary["overall"] = _agg(rows)
        for profile in sorted({r["profile"] for r in rows}):
            summary["profiles"][profile] = _agg([r for r in rows if r["profile"] == profile])
    reachable = summary.get("overall", {}).get("reachable_mean", 0.0)
    if reachable < 2.0:
        decision = "STOP_TUNING"
    elif reachable > 5.0:
        decision = "OPTIMIZE_SEARCH"
    else:
        decision = "BORDERLINE"
    summary["decision"] = decision
    payload = {"generated_at": _utc_now(), "budgets": {"prod_budget_s": prod_budget,
               "prod_steps": prod_steps, "long_budget_s": long_budget},
               "rows": rows, "summary": summary}
    out_dir = data_dir / "reports" / "gap_probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = out_dir / f"{date}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"# gap 探针 {date}", "",
             f"- 题量：{len(rows)}；生产预算：{prod_budget}s / 步数 {prod_steps}；长预算：{long_budget}s",
             f"- 整体：算法可达 **{summary['overall'].get('reachable_mean', 0):.3f}pp**，"
             f"上界松弛 {summary['overall'].get('ub_slack_mean', 0):.3f}pp",
             f"- 决策：**{decision}**", "", "| 画像 | 可达 pp | 上界松弛 pp |", "|:---|:---|:---|"]
    for profile, item in summary["profiles"].items():
        lines.append(f"| {profile} | {item['reachable_mean']:.3f} | {item['ub_slack_mean']:.3f} |")
    (out_dir / f"{date}.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W6.2 gap 分解探针")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--prod-budget", type=float, default=10.0)
    parser.add_argument("--prod-steps", type=int, default=0)
    parser.add_argument("--long-budget", type=float, default=600.0)
    args = parser.parse_args(argv)
    payload = probe(Path(args.data_dir), limit=args.limit or None,
                    prod_budget=args.prod_budget, prod_steps=args.prod_steps or None,
                    long_budget=args.long_budget)
    print(json.dumps({"summary": payload["summary"], "rows": len(payload["rows"])},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
