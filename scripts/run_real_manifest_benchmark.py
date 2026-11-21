#!/usr/bin/env python3
"""真实客户货单订单级基准。

用途：
    读取任意 xlsx 货单 → 项目自带脏表解析器 → 订单级多柜规划，
    输出每个文件的 SKU/箱数/CBM、柜型组合、运费、刚性完成率、门禁与耗时。

用法：
    python scripts/run_real_manifest_benchmark.py --file "path/a.xlsx" --file "path/b.xlsx"
    python scripts/run_real_manifest_benchmark.py --dir tests/fixtures/real_manifests

说明：
    - 原始客户文件不写入仓库（tests/fixtures/real_manifests/ 已在 .gitignore）；
    - 结果默认写入 artifacts/real_manifests_benchmark.json；
    - 只调用 UnifiedSolver + 订单编排层，不改核心求解器。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.importer import parse_manifest_bytes
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.evaluation.product import build_product_options
from backend.solver_v2.planning import ContainerOption, OrderPlanRequest, OrderPlanner
from backend.solver_v2.validation.delivery_gate import evaluate_delivery

DEFAULT_OUTPUT = PROJECT_ROOT / "artifacts" / "real_manifests_benchmark.json"
FIXTURE_DIR = PROJECT_ROOT / "tests" / "fixtures" / "real_manifests"
COSTS = {"20GP": 1800.0, "40GP": 2600.0, "40HQ": 3200.0, "45HQ": 3600.0}
SPECS = {
    "20GP": (5.898, 2.352, 2.393, 28000.0),
    "40GP": (12.032, 2.352, 2.393, 26700.0),
    "40HQ": (12.032, 2.352, 2.698, 26500.0),
    "45HQ": (13.556, 2.352, 2.698, 26500.0),
}


def build_options() -> List[ContainerOption]:
    options = []
    for code, (length, width, height, payload) in SPECS.items():
        spec = InputAdapter.parse_container({
            "code": code,
            "usable": {"L": length, "W": width, "H": height},
            "maxPayloadKg": payload,
        })
        options.append(ContainerOption(code, spec, cost=COSTS[code]))
    return options


def load_cargo(path: Path, container_type: str):
    result = parse_manifest_bytes(
        path.read_bytes(), filename=path.name, container_type=container_type)
    items = result.get("items") or []
    raw = [
        {
            "sku": item.get("sku"),
            "name": item.get("name"),
            "w": item.get("w"),
            "d": item.get("d"),
            "h": item.get("h"),
            "weight": item.get("weight"),
            "quantity": item.get("quantity"),
            "requirement": item.get("requirement", ""),
        }
        for item in items
    ]
    return result, InputAdapter.parse_cargo_list(raw)


def run_one(path: Path, args: argparse.Namespace) -> Dict[str, Any]:
    imported, cargo = load_cargo(path, args.container)
    if not cargo:
        return {"file": path.name, "error": "解析后货单为空", "import_summary": imported.get("summary")}
    solver_options = build_product_options(
        cargo, policy=args.policy, payload={})
    request = OrderPlanRequest(
        cargo_list=cargo,
        container_options=build_options(),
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
    plan = OrderPlanner(
        evaluator=lambda solution, assigned, spec: evaluate_delivery(solution, assigned, spec)
    ).plan(request)
    elapsed = time.perf_counter() - started
    containers = []
    for container in plan.containers:
        gate = container.gate or {}
        containers.append({
            "index": container.index,
            "type": container.option.code,
            "cost": float(container.option.cost),
            "placed_count": container.placed_count,
            "utilization_pct": container.utilization_pct,
            "gate_verdict": str(gate.get("verdict", "UNKNOWN")).upper()
            if isinstance(gate, dict) else "UNKNOWN",
        })
    return {
        "file": path.name,
        "import_summary": imported.get("summary"),
        "order_plan": {
            "feasible": bool(plan.feasible),
            "container_count": int(plan.metrics.get("containerCount", len(containers))),
            "by_type": plan.metrics.get("byType") or {},
            "total_cost": float(plan.metrics.get("totalCost", 0.0)),
            "currency": plan.metrics.get("currency", "USD"),
            "placed_count": sum(c["placed_count"] for c in containers),
            "rigid_completion_pct": float(plan.metrics.get("rigidCompletionPct", 0.0)),
            "avg_utilization_pct": float(plan.metrics.get("avgUtilizationPct", 0.0)),
            "unplaced_cartons": int(plan.metrics.get("unplacedCartons", 0)),
            "worst_gate_verdict": plan.metrics.get("worstGateVerdict", "UNKNOWN"),
            "runtime_s": round(elapsed, 2),
            "containers": containers,
            "unplaced": plan.unplaced,
            "suggestions": plan.suggestions,
        },
    }


def collect_files(args: argparse.Namespace) -> List[Path]:
    files = [Path(item).expanduser() for item in (args.file or [])]
    if args.dir:
        files.extend(sorted(Path(args.dir).expanduser().glob("*.xlsx")))
    if not files and FIXTURE_DIR.exists():
        files = sorted(FIXTURE_DIR.glob("*.xlsx"))
    return [path for path in files if path.exists()]


def print_summary(payload: Dict[str, Any]) -> None:
    for index, entry in enumerate(payload["files"], 1):
        if entry.get("error"):
            print(f"[{index}/{len(payload['files'])}] {entry['file']} -> ERROR: {entry['error']}")
            continue
        order = entry["order_plan"]
        imported = entry.get("import_summary") or {}
        by_type = " + ".join(f"{code}×{count}" for code, count in sorted(order["by_type"].items()))
        print(
            f"[{index}/{len(payload['files'])}] {entry['file']} | "
            f"{imported.get('sku_count')} SKU / {imported.get('total_cartons')}箱 / "
            f"{imported.get('total_cbm')}m³ | {order['container_count']}柜 ({by_type}) | "
            f"USD {order['total_cost']:.0f} | 刚性 {order['rigid_completion_pct']:.2f}% | "
            f"平均利用率 {order['avg_utilization_pct']:.2f}% | gate {order['worst_gate_verdict']} | "
            f"{order['runtime_s']:.1f}s"
        )
        for container in order["containers"]:
            print(
                f"    柜#{container['index']} {container['type']} | {container['placed_count']}箱 | "
                f"{container['utilization_pct']:.2f}% | gate {container['gate_verdict']}"
            )
        if order["unplaced"]:
            print(f"    未装: {order['unplaced'][:5]} ...（共 {order['unplaced_cartons']} 箱）")


def main() -> int:
    parser = argparse.ArgumentParser(description="真实客户货单订单级基准")
    parser.add_argument("--file", action="append", help="xlsx 路径，可重复")
    parser.add_argument("--dir", help="目录下的全部 xlsx")
    parser.add_argument("--container", default="40HQ", help="解析器参考柜型")
    parser.add_argument("--objective", default="MIN_COST", choices=["MIN_COST", "MIN_CONTAINERS"])
    parser.add_argument("--max-containers", type=int, default=4)
    parser.add_argument("--total-budget", type=float, default=240.0)
    parser.add_argument("--per-container-budget", type=float, default=20.0)
    parser.add_argument("--final-budget", type=float, default=0.0)
    parser.add_argument("--mode", default="BALANCED")
    parser.add_argument("--policy", default="SAFETY_FIRST")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    files = collect_files(args)
    if not files:
        parser.error("未找到 xlsx：请用 --file/--dir 指定")
    payload = {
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
        "files": [],
    }
    for path in files:
        print(f"Running {path.name} ...")
        payload["files"].append(run_one(path, args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print_summary(payload)
    print(f"结果已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
