"""
W4.1 生产等效步数标定：在生产机（Mac）上测北极星固定集代表题的 `steps_used`，取 P25。

用途：
- 用生产默认 `budget_s` 跑 `solve_rsi_plan`，记录每题实际消耗步数；
- 取 P25 作为 `RSI_PROD_EQUIV_STEPS`（保守值，保证线上大多数单子能跑满），
  写入 `<data_dir>/budget_calibration.json`，供 facade/curriculum/eval_cache 对齐口径。

输入/输出：
- 输入：--data-dir（默认 data/rsi）、--cases（默认 30）、--budget（默认 10s）
- 输出：budget_calibration.json（prod_equiv_steps / 分位数 / 机器信息 / 日期）

被谁调用：
- W4 首次标定、生产机升级后重新标定、运维手工执行
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.step_budget import ExecutionBudget  # noqa: E402
from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.facade import solve_rsi_plan  # noqa: E402
from backend.solver_v2.rsi.order_factory import generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402

FIXED_SEED_START = 98000


def _percentile(values: List[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = int(round(pct * (len(ordered) - 1)))
    return int(ordered[max(0, min(len(ordered) - 1, idx))])


def calibrate(data_dir: Path, *, cases: int = 30, budget_s: float = 10.0) -> Dict[str, Any]:
    archive = MAPElitesArchive(data_dir=data_dir)
    steps: List[int] = []
    utils: List[float] = []
    # 在固定集 180 题上等距抽样，保证画像/场景分布贴近北极星整体
    total_fixed = 180
    n = max(1, min(int(cases), total_fixed))
    stride = total_fixed / n
    seed_offsets = [int(round(i * stride)) for i in range(n)]
    for offset in seed_offsets:
        case = generate_order(FIXED_SEED_START + offset)
        try:
            container = InputAdapter.parse_container(case["container"])
            skus = InputAdapter.parse_cargo_list(case["manifest"])
            exec_budget = ExecutionBudget(max_steps=None, wall_timeout_s=float(budget_s),
                                          deterministic=False)
            plan = solve_rsi_plan(
                container, skus, budget_s=float(budget_s), seed=42, archive=archive,
                options={"record_hard_cases": False, "exec_budget": exec_budget},
            )
            steps.append(int(exec_budget.steps_used))
            utils.append(float(plan.score.volume_utilization_pct))
        except Exception as exc:  # noqa: BLE001 - 单题失败跳过
            print(f"[calibrate] case {case.get('case_id')} failed: {type(exc).__name__}: {exc}")
    p25 = _percentile(steps, 0.25)
    payload = {
        "prod_equiv_steps": int(p25),
        "budget_s": float(budget_s),
        "cases": len(steps),
        "steps_p25": p25,
        "steps_p50": _percentile(steps, 0.50),
        "steps_p75": _percentile(steps, 0.75),
        "steps_max": max(steps) if steps else 0,
        "mean_utilization_pct": round(sum(utils) / len(utils), 4) if utils else 0.0,
        "machine": platform.platform(),
        "python": sys.version.split()[0],
        "calibrated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = Path(data_dir) / "budget_calibration.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W4.1 生产等效步数标定")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--cases", type=int, default=30)
    parser.add_argument("--budget", type=float, default=10.0)
    args = parser.parse_args(argv)
    payload = calibrate(Path(args.data_dir), cases=args.cases, budget_s=args.budget)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
