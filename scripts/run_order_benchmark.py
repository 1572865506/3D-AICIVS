#!/usr/bin/env python3
"""订单级多柜基准（默认 14-SKU）。

用途：
    对比“单柜基线”与“订单级多柜”的差异：柜数、总运费、装入数、刚性完成率、
    平均利用率、交付门禁。默认用 14-SKU-1845 用例，输出 JSON 与单行摘要。

用法：
    python scripts/run_order_benchmark.py
    python scripts/run_order_benchmark.py --per-container-budget 20
    python scripts/run_order_benchmark.py --objective MIN_CONTAINERS --max-containers 5

说明：
    - 只调用 UnifiedSolver（订单编排层），不改核心求解器；
    - 每柜预算越大，结果越接近单柜基线，但总耗时更长；
    - 输出文件默认 artifacts/order_14sku_benchmark.json（artifacts/ 已在 .gitignore）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.evaluation.product import build_product_options
from backend.solver_v2.planning import (
    ContainerOption,
    OrderPlanRequest,
    OrderPlanner,
)
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from tests.benchmark_suite import get_benchmark_case_1_14sku

DEFAULT_OUTPUT = PROJECT_ROOT / "artifacts" / "order_14sku_benchmark.json"
BASELINE_RESULTS = PROJECT_ROOT / "tests" / "benchmark_results.json"

DEFAULT_COSTS = {"20GP": 1800.0, "40GP": 2600.0, "40HQ": 3200.0, "45HQ": 3600.0}


def _container(code: str, dims: Dict[str, float], payload_kg: float):
    return InputAdapter.parse_container({
        "code": code,
        "usable": {"L": dims["L"], "W": dims["W"], "H": dims["H"]},
        "maxPayloadKg": payload_kg,
    })


def build_container_options() -> List[ContainerOption]:
    return [
        ContainerOption("20GP", _container("20GP", {"L": 5.898, "W": 2.352, "H": 2.393}, 28000.0),
                        cost=DEFAULT_COSTS["20GP"]),
        ContainerOption("40GP", _container("40GP", {"L": 12.032, "W": 2.352, "H": 2.393}, 26700.0),
                        cost=DEFAULT_COSTS["40GP"]),
        ContainerOption("40HQ", _container("40HQ", {"L": 12.032, "W": 2.352, "H": 2.698}, 26500.0),
                        cost=DEFAULT_COSTS["40HQ"]),
        ContainerOption("45HQ", _container("45HQ", {"L": 13.556, "W": 2.352, "H": 2.698}, 26500.0),
                        cost=DEFAULT_COSTS["45HQ"]),
    ]


def load_single_baseline(case_id: str) -> Dict[str, Any]:
    if not BASELINE_RESULTS.exists():
        return {}
    try:
        data = json.loads(BASELINE_RESULTS.read_text(encoding="utf-8"))
    except Exception:
        return {}
    result = (data.get("results") or {}).get(case_id)
    if not isinstance(result, dict):
        return {}
    summary = next(
        (item for item in (data.get("summary") or []) if item.get("case_id") == case_id),
        {},
    )
    plan_score_obj = result.get("plan_score") or {}
    rigid = result.get("rigid_completion_pct")
    if rigid is None:
        rigid = summary.get("rigid_completion_pct")
    if rigid is None and isinstance(plan_score_obj, dict):
        ratio = (plan_score_obj.get("metrics") or {}).get("rigid_ratio")
        if ratio is not None:
            rigid = round(float(ratio) * 100.0, 2)
    gate = result.get("delivery_gate")
    if isinstance(gate, dict):
        gate = gate.get("verdict")
    score = plan_score_obj.get("score") if isinstance(plan_score_obj, dict) else plan_score_obj
    return {
        "container_count": 1,
        "placed_count": result.get("placed_count"),
        "requested_cartons": result.get("requested_cartons"),
        "utilization": result.get("utilization"),
        "rigid_completion_pct": rigid,
        "delivery_gate": gate,
        "plan_score": score,
        "total_cost": result.get("total_cost"),
        "runtime_ms": result.get("runtime_ms"),
    }


def _gate_verdict(solution, cargo, spec) -> Dict[str, Any]:
    return evaluate_delivery(solution, cargo, spec)


def run(args: argparse.Namespace) -> Dict[str, Any]:
    container_spec, cargo_raw, case_id, case_name, description = get_benchmark_case_1_14sku()
    cargo = InputAdapter.parse_cargo_list(cargo_raw)
    if not cargo:
        raise SystemExit("14-SKU 用例加载失败：货单为空")

    options = build_container_options()
    solver_options = build_product_options(
        cargo, policy=args.policy, payload={})
    request = OrderPlanRequest(
        cargo_list=cargo,
        container_options=options,
        objective=args.objective,
        max_containers=args.max_containers,
        total_time_budget_s=args.total_budget,
        per_container_time_budget_s=args.per_container_budget,
        final_time_budget_s=args.final_budget,
        mode=args.mode,
        policy=args.policy,
        random_seed=args.seed,
        solver_options=solver_options,
    )

    started = time.perf_counter()
    plan = OrderPlanner(evaluator=_gate_verdict).plan(request)
    elapsed_s = time.perf_counter() - started

    containers = []
    for container in plan.containers:
        gate = container.gate or {}
        containers.append({
            "index": container.index,
            "type": container.option.code,
            "cost": float(container.option.cost),
            "placed_count": container.placed_count,
            "utilization_pct": container.utilization_pct,
            "weight_kg": container.weight_kg,
            "gate_verdict": str(gate.get("verdict", "UNKNOWN")).upper() if isinstance(gate, dict) else "UNKNOWN",
            "warnings": list(container.warnings),
        })

    requested = sum(int(c.quantity.required) for c in cargo)
    placed = sum(c["placed_count"] for c in containers)
    order_result = {
        "case_id": case_id,
        "case_name": case_name,
        "description": description,
        "feasible": bool(plan.feasible),
        "objective": plan.objective,
        "candidate": plan.candidate,
        "container_count": int(plan.metrics.get("containerCount", len(containers))),
        "by_type": plan.metrics.get("byType") or {},
        "total_cost": float(plan.metrics.get("totalCost", 0.0)),
        "currency": plan.metrics.get("currency", "USD"),
        "requested_cartons": requested,
        "placed_count": placed,
        "rigid_completion_pct": float(plan.metrics.get("rigidCompletionPct", 0.0)),
        "avg_utilization_pct": float(plan.metrics.get("avgUtilizationPct", 0.0)),
        "unplaced_cartons": int(plan.metrics.get("unplacedCartons", 0)),
        "worst_gate_verdict": plan.metrics.get("worstGateVerdict", "UNKNOWN"),
        "runtime_s": round(elapsed_s, 2),
        "containers": containers,
        "unplaced": plan.unplaced,
        "suggestions": plan.suggestions,
    }
    baseline = load_single_baseline(case_id)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "params": {
            "objective": args.objective,
            "max_containers": args.max_containers,
            "total_budget_s": args.total_budget,
            "per_container_budget_s": args.per_container_budget,
            "final_budget_s": args.final_budget,
            "mode": args.mode,
            "policy": args.policy,
            "seed": args.seed,
        },
        "order_plan": order_result,
        "single_container_baseline": baseline,
    }


def print_summary(payload: Dict[str, Any]) -> None:
    order = payload["order_plan"]
    baseline = payload.get("single_container_baseline") or {}
    by_type = " + ".join(f"{code}×{count}" for code, count in sorted(order["by_type"].items()))
    print(
        f"14-SKU 订单基准: {order['container_count']}柜 ({by_type}) | "
        f"{order['placed_count']}/{order['requested_cartons']}箱 | "
        f"刚性 {order['rigid_completion_pct']:.2f}% | 成本 {order['currency']} {order['total_cost']:.0f} | "
        f"平均利用率 {order['avg_utilization_pct']:.2f}% | gate {order['worst_gate_verdict']} | "
        f"{order['runtime_s']:.1f}s"
    )
    for container in order["containers"]:
        print(
            f"  柜#{container['index']} {container['type']} | {container['placed_count']}箱 | "
            f"{container['utilization_pct']:.2f}% | gate {container['gate_verdict']}"
        )
    if baseline:
        baseline_rigid = baseline.get("rigid_completion_pct")
        rigid_text = f"{baseline_rigid}%" if baseline_rigid is not None else "N/A"
        print(
            f"单柜基线: 1柜 (40HQ) | {baseline.get('placed_count')}/{baseline.get('requested_cartons')}箱 | "
            f"利用率 {baseline.get('utilization')}% | 刚性 {rigid_text} | "
            f"gate {baseline.get('delivery_gate')}"
        )
        delta_placed = int(order["placed_count"]) - int(baseline.get("placed_count") or 0)
        baseline_cost = baseline.get("total_cost")
        cost_text = (
            f" | 成本 {order['total_cost'] - float(baseline_cost):+.0f}"
            if baseline_cost is not None else
            f" | 订单总运费 {order['currency']} {order['total_cost']:.0f}"
        )
        if baseline_rigid is not None:
            delta_rigid = float(order["rigid_completion_pct"]) - float(baseline_rigid)
            print(
                f"增量: +{delta_placed}箱 | 刚性 {delta_rigid:+.2f}pp | "
                f"柜数 +{order['container_count'] - 1}{cost_text}"
            )
        else:
            print(
                f"增量: +{delta_placed}箱 | 柜数 +{order['container_count'] - 1}{cost_text}"
            )
    if order["unplaced"]:
        print(f"未装: {order['unplaced'][:5]} ...（共 {order['unplaced_cartons']} 箱）")
    if order["suggestions"]:
        print("建议: " + "；".join(order["suggestions"]))


def main() -> int:
    parser = argparse.ArgumentParser(description="订单级多柜基准（默认 14-SKU）")
    parser.add_argument("--objective", default="MIN_COST", choices=["MIN_COST", "MIN_CONTAINERS"])
    parser.add_argument("--max-containers", type=int, default=5)
    parser.add_argument("--total-budget", type=float, default=240.0)
    parser.add_argument("--per-container-budget", type=float, default=20.0)
    parser.add_argument("--final-budget", type=float, default=0.0)
    parser.add_argument("--mode", default="BALANCED")
    parser.add_argument("--policy", default="SAFETY_FIRST")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    payload = run(args)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print_summary(payload)
    print(f"结果已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
