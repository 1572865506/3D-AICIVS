#!/usr/bin/env python3
"""
用真实货单验证「训练成果」：同一张单分别走 RSI 冠军战队与冻结历史守门员，对比结果。

用途：
- 生产接入前做单票回归：确认训练后的精英在这张单上不退化（利用率/刚性/硬违规）；
- 排查线上难单：把客户货单转成套件格式，直接看 RSI 与 legacy 的差异；
- 演示：`--engine both` 一次跑两种引擎并打印对比表。

输入：
- `--case`：套件格式的 JSON（`{"container": {...}, "manifest": [...]}`），
  也支持 `bench/suites/*.json` 里的单个 case 对象。
- `--engine`：`rsi`（默认，走激活冠军）/ `legacy`（冻结 UnifiedSolver）/ `both`。

输出：
- 终端对比表；`--json` 输出结构化结果；`--dump-plan` 输出完整摆放方案。

被谁调用：
- 人工巡检、上线前回归、客户难单复盘。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import os
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2 import solve  # noqa: E402
from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.rsi.genome import classify_manifest_niche  # noqa: E402


def load_case(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if "cases" in data and isinstance(data["cases"], list):
        return data["cases"][0]
    return data


def run_one(container, cargo_list, engine: str, budget_s: float) -> dict:
    t0 = time.perf_counter()
    sol = solve(container, cargo_list, options={"engine": engine, "budget_s": budget_s})
    elapsed = time.perf_counter() - t0
    placements = getattr(sol, "placements", None) or getattr(sol, "placement_list", None) or []
    util = getattr(sol, "volume_utilization_pct", None)
    if util is None:
        util = getattr(sol, "utilization_pct", 0.0)
    validation = getattr(sol, "validation_result", None)
    return {
        "engine": engine,
        "utilization_pct": round(float(util or 0.0), 2),
        "placed_count": int(getattr(sol, "placed_count", len(placements)) or len(placements)),
        "unplaced_count": int(getattr(sol, "unplaced_count", 0) or 0),
        "hard_violations": len(getattr(validation, "rejection_reasons", []) or []) if validation else 0,
        "is_valid": bool(getattr(validation, "is_valid", True)) if validation else True,
        "seconds": round(elapsed, 2),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="真实货单：RSI 冠军 vs 历史守门员")
    parser.add_argument("--case", required=True, help="套件格式 JSON 路径")
    parser.add_argument("--engine", choices=["rsi", "legacy", "both"], default="both")
    parser.add_argument("--budget-s", type=float, default=10.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dump-plan", action="store_true", help="输出完整摆放方案（RSI 引擎）")
    args = parser.parse_args(argv)

    case = load_case(Path(args.case))
    container = InputAdapter.parse_container(case["container"])
    cargo_list = InputAdapter.parse_cargo_list(case["manifest"])
    try:
        niche = classify_manifest_niche(extract_manifest_features(container, cargo_list))
    except Exception:
        niche = "unknown"

    engines = ["rsi", "legacy"] if args.engine == "both" else [args.engine]
    results = [run_one(container, cargo_list, e, args.budget_s) for e in engines]

    if args.json:
        print(json.dumps({"case": case.get("case_id"), "niche": niche, "results": results},
                         ensure_ascii=False, indent=2))
        return 0

    print(f"货单: {case.get('case_id', '(unnamed)')} | 场景: {niche} | 柜型: {container.code}")
    print(f"{'引擎':<10}{'利用率':>10}{'已摆':>8}{'未摆':>8}{'硬违规':>8}{'合格':>6}{'耗时':>9}")
    for r in results:
        print(f"{r['engine']:<10}{r['utilization_pct']:>9.2f}%{r['placed_count']:>8d}{r['unplaced_count']:>8d}"
              f"{r['hard_violations']:>8d}{'是' if r['is_valid'] else '否':>6}{r['seconds']:>8.2f}s")
    if len(results) == 2:
        delta = results[0]["utilization_pct"] - results[1]["utilization_pct"]
        print(f"\nRSI 相对 legacy: {delta:+.2f}pp")
    if args.dump_plan:
        sol = solve(container, cargo_list, options={"engine": "rsi", "budget_s": args.budget_s})
        plan = sol.to_dict() if hasattr(sol, "to_dict") else sol.__dict__
        out = PROJECT_ROOT / "data" / "plans" / f"{case.get('case_id', 'case')}_rsi.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(plan, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"摆放方案已写入: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
