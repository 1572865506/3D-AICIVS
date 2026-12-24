#!/usr/bin/env python3
"""空腔填充原型：14-SKU 顶部/竖槽薄板回收实验（只读原型，不改生产求解器）。

用途：
    1. 跑一次 UnifiedSolver，拿到 geometry_qa.cavities；
    2. 对 open 空腔尝试用弹性薄板 SKU-14 做轴对齐网格填充；
    3. 每个候选做边界/碰撞/支撑检查，最后用 IndependentGlobalValidator 验收；
    4. 输出回收件数、回收体积、新利用率与空腔变化。

用法：
    python scripts/prototype_cavity_fill.py --time-budget 60
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    Orientation3D,
    Placement,
    PlacementContext,
    Point3D,
)
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku

EPS = 1e-4
TARGET_SKU = "SKU-14"
MIN_SUPPORT_RATIO = 0.70


class Box:
    __slots__ = ("x0", "y0", "z0", "x1", "y1", "z1", "sku", "weight")

    def __init__(self, x0, y0, z0, x1, y1, z1, sku, weight):
        self.x0, self.y0, self.z0 = x0, y0, z0
        self.x1, self.y1, self.z1 = x1, y1, z1
        self.sku, self.weight = sku, weight

    @property
    def volume(self):
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0) * max(0.0, self.z1 - self.z0)


def overlap(a0, a1, b0, b1) -> float:
    return min(a1, b1) - max(a0, b0)


def collides(c: Box, boxes: List[Box]) -> bool:
    for b in boxes:
        if (overlap(c.x0, c.x1, b.x0, b.x1) > EPS
                and overlap(c.y0, c.y1, b.y0, b.y1) > EPS
                and overlap(c.z0, c.z1, b.z0, b.z1) > EPS):
            return True
    return False


def support_ratio(c: Box, boxes: List[Box]) -> float:
    if c.z0 <= 1e-3:
        return 1.0
    area = max(EPS, (c.x1 - c.x0) * (c.y1 - c.y0))
    contact = 0.0
    for b in boxes:
        if abs(b.z1 - c.z0) > 2e-3:
            continue
        contact += max(0.0, overlap(c.x0, c.x1, b.x0, b.x1)) * max(0.0, overlap(c.y0, c.y1, b.y0, b.y1))
    return min(1.0, contact / area)


def forward_supported(c: Box, boxes: List[Box], container_length: float) -> bool:
    """低 SF 竖放件需要 +X 前向实体支撑（或柜门）。"""
    if c.x1 >= container_length - 0.04 - 1e-3:
        return True
    for b in boxes:
        if abs(b.x0 - c.x1) > 0.03:
            continue
        if overlap(c.y0, c.y1, b.y0, b.y1) > 0.05 * (c.y1 - c.y0) and \
           overlap(c.z0, c.z1, b.z0, b.z1) > 0.20 * (c.z1 - c.z0):
            return True
    return False


def boxes_from_placements(placements: List[Placement]) -> List[Box]:
    out = []
    for p in placements:
        out.append(Box(
            p.position.x, p.position.y, p.position.z,
            p.position.x + p.orientation.dx,
            p.position.y + p.orientation.dy,
            p.position.z + p.orientation.dz,
            p.sku_id, p.weight_kg,
        ))
    return out


def orientations_for(sku) -> List[Tuple[float, float, float, str]]:
    """返回所有轴对齐尺寸排列；侧放也允许作为原型候选，最终由验证器裁决。"""
    dims = (sku.box.x, sku.box.y, sku.box.z)
    seen = set()
    out = []
    for perm in permutations(range(3)):
        dx, dy, dz = dims[perm[0]], dims[perm[1]], dims[perm[2]]
        key = (round(dx, 4), round(dy, 4), round(dz, 4))
        if key in seen:
            continue
        seen.add(key)
        if dz == sku.box.z:
            name, flat, side = "UPRIGHT_NORMAL", False, False
        elif dy == sku.box.y:
            name, flat, side = "FLAT_NORMAL", True, False
        else:
            name, flat, side = "SIDE_NORMAL", False, True
        out.append((dx, dy, dz, name, flat, side))
    return out


def try_fill_cavity(cavity: Dict[str, Any], boxes: List[Box], sku, remaining: int,
                    step_index: int, container_length: float) -> List[Placement]:
    """在一个空腔内做网格填充；返回新增 Placement。"""
    if remaining <= 0 or not cavity.get("open"):
        return []
    x0, y0, z0, x1, y1, z1 = [float(v) for v in cavity["box"]]
    best: List[Placement] = []
    for dx, dy, dz, name, flat, side in orientations_for(sku):
        if dx > (x1 - x0) + EPS or dy > (y1 - y0) + EPS or dz > (z1 - z0) + EPS:
            continue
        nx = int(((x1 - x0) + 1e-6) // dx)
        ny = int(((y1 - y0) + 1e-6) // dy)
        nz = int(((z1 - z0) + 1e-6) // dz)
        # 简单的分层网格：先铺满 x/y，再向 z 叠；每层单独做支撑检查。
        local: List[Placement] = []
        local_boxes = list(boxes)
        for k in range(nz):
            for i in range(nx):
                for j in range(ny):
                    if len(local) >= remaining:
                        break
                    cx = x0 + i * dx
                    cy = y0 + j * dy
                    cz = z0 + k * dz
                    cand = Box(cx, cy, cz, cx + dx, cy + dy, cz + dz, TARGET_SKU, sku.weight_kg)
                    if collides(cand, local_boxes):
                        continue
                    if support_ratio(cand, local_boxes) < MIN_SUPPORT_RATIO - 1e-4:
                        continue
                    intrinsic_sf = (2.0 * dx) / max(1e-6, dz)
                    if intrinsic_sf < 1.5 - 1e-4 and not forward_supported(cand, local_boxes, container_length):
                        continue
                    local.append(Placement(
                        placement_id=f"cav_{step_index + len(local)}_{TARGET_SKU}",
                        instance_id=f"cav_inst_{step_index + len(local)}",
                        sku_id=TARGET_SKU,
                        position=Point3D(cx, cy, cz),
                        orientation=Orientation3D(
                            dx=dx, dy=dy, dz=dz, name=name,
                            is_upright=not flat and not side,
                            is_flat=flat, is_side=side),
                        weight_kg=sku.weight_kg,
                        context=PlacementContext.GAP_FILL,
                        step_index=step_index + len(local),
                    ))
                    local_boxes.append(cand)
        if len(local) > 0:
            local_vol = len(local) * dx * dy * dz
            best_vol = sum(p.orientation.volume for p in best)
            if local_vol > best_vol:
                best = local
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--time-budget", type=float, default=60.0)
    ap.add_argument("--output", default="artifacts/cavity_fill_prototype.json")
    args = ap.parse_args()

    spec, raw, case_id, case_name, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    target = next((c for c in cargo if c.sku_id == TARGET_SKU), None)
    if target is None:
        print("找不到 SKU-14")
        return 1
    # 原型：允许薄板侧放，用于窄竖槽；生产是否放开需业务确认。
    target = replace(target, orientation_policy=replace(target.orientation_policy, allow_side=True))
    validation_cargo = [target if c.sku_id == TARGET_SKU else c for c in cargo]

    t0 = time.perf_counter()
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo, time_budget=args.time_budget)
    base_util = sol.volume_utilization_pct
    base_placed = sol.placed_count
    qa = sol.telemetry.geometry_qa or {}
    cavities = (qa.get("cavities") or {}).get("top") or []
    placed_counts = {}
    for p in sol.placements:
        placed_counts[p.sku_id] = placed_counts.get(p.sku_id, 0) + 1
    remaining = target.quantity.required - placed_counts.get(TARGET_SKU, 0)
    print(f"基线: placed={base_placed} util={base_util:.2f}% cavities={len(cavities)} SKU-14_remaining={remaining}")

    placements = list(sol.placements)
    boxes = boxes_from_placements(placements)
    added: List[Placement] = []
    # 优先大空腔；仅处理 open 空腔
    for cavity in sorted(cavities, key=lambda c: -float(c.get("volume_m3", 0))):
        if remaining <= 0:
            break
        new = try_fill_cavity(cavity, boxes + boxes_from_placements(added), target,
                              remaining, len(placements) + len(added), container.Lx)
        if not new:
            continue
        added.extend(new)
        remaining -= len(new)
        print(f"  空腔 {cavity.get('volume_m3')}m3 +{len(new)} 件 ({sum(p.orientation.volume for p in new):.3f}m3)")

    elapsed = time.perf_counter() - t0
    if not added:
        print("没有可回收空腔")
        return 0

    final = placements + added
    val = IndependentGlobalValidator.validate(container, final, validation_cargo)
    cargo_volume = sum(p.orientation.volume for p in final)
    new_util = 100.0 * cargo_volume / max(1e-9, container.volume)
    solution = SolverSolution(
        "SUCCESS" if val.is_valid else "INVALID",
        container,
        final,
        len(final),
        sum(c.quantity.required for c in cargo) - len(final),
        new_util,
        sum(p.weight_kg for p in final),
        val,
        SolverTelemetry(runtime_ms=elapsed * 1000.0, steps_committed=len(final)),
    )
    gate = evaluate_delivery(solution, validation_cargo, container)
    for v in val.violations[:10]:
        print('  VIOLATION', v)
    print(
        f"回收: +{len(added)} 件 / +{sum(p.orientation.volume for p in added):.3f}m3 | "
        f"placed {base_placed}->{len(final)} | util {base_util:.2f}%->{new_util:.2f}% | "
        f"valid={val.is_valid} viol={len(val.violations)} gate={gate.get('verdict')} "
        f"blocked={gate.get('blocked_by')} | {elapsed:.1f}s"
    )
    payload = {
        "case_id": case_id,
        "base_utilization": base_util,
        "new_utilization": new_util,
        "base_placed": base_placed,
        "new_placed": len(final),
        "added_count": len(added),
        "added_volume_m3": round(sum(p.orientation.volume for p in added), 4),
        "valid": bool(val.is_valid),
        "violations": len(val.violations),
        "gate": gate,
        "cavities_before": len(cavities),
        "cavity_total_m3": (qa.get("cavities") or {}).get("total_volume_m3"),
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"结果写入: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
