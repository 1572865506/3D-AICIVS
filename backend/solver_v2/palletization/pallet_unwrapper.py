"""
Stage 2 托盘装柜展开器（Pallet -> Container -> Unwrapped Boxes）。

通过唯一生产路径 UnifiedSolver 完成整托装柜，随后将每个整托 Placement
精确展开还原为：
1. 托盘底座渲染元数据（pallet_bases，含 isPalletBase=True）；
2. 每只原箱的精确全局 3D Placement（正确处理整托 90° 水平旋转后的坐标变换）。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoSKU,
    ContainerSpec,
    Orientation3D,
    Placement,
    PlacementContext,
    Point3D,
    QuantityPlan,
    StackingPolicy,
)
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.palletization.pallet_builder import build_pallets
from backend.solver_v2.palletization.pallet_models import (
    BuiltPallet,
    PalletSpec,
    PalletizedPlanResult,
    get_pallet_spec,
)
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator

EPS = 1e-4


def unwrap_pallet_placement(
    pallet_placement: Placement,
    built_pallet: BuiltPallet,
    step_start: int = 1,
) -> Tuple[List[Placement], Dict[str, Any]]:
    """
    将单个已装柜整托的 Placement 精确展开为原箱全局 Placement 列表与托盘底座元数据。

    当整托发生 90° 水平旋转时，采用右手系刚体旋转变换：
      local (x, y) with (dx, dy) -> global offset (W - y - dy, x) with (dy, dx)，
    严格保持所有原箱落在整托外包络内、无重叠、无越界。
    """
    px = pallet_placement.position.x
    py = pallet_placement.position.y
    pz = pallet_placement.position.z
    p_dx = pallet_placement.orientation.dx
    p_dy = pallet_placement.orientation.dy
    gross_l = built_pallet.gross_length_m
    gross_w = built_pallet.gross_width_m
    base_h = built_pallet.pallet_spec.base_height_m

    rotated_90 = (
        abs(gross_l - gross_w) > 1e-3
        and abs(p_dx - gross_w) <= 2e-3
        and abs(p_dy - gross_l) <= 2e-3
    )

    pallet_base: Dict[str, Any] = {
        "pallet_id": built_pallet.pallet_id,
        "pallet_code": built_pallet.pallet_spec.code,
        "x": round(px, 6),
        "y": round(py, 6),
        "z": round(pz, 6),
        "dx": round(p_dx, 6),
        "dy": round(p_dy, 6),
        "dz": round(base_h, 6),
        "gross_height_m": round(built_pallet.gross_height_m, 6),
        "gross_weight_kg": round(built_pallet.gross_weight_kg, 3),
        "rotated_90": rotated_90,
        "is_homogeneous": built_pallet.is_homogeneous,
        "isPalletBase": True,
    }

    unwrapped: List[Placement] = []
    for idx, lp in enumerate(built_pallet.local_placements):
        if rotated_90:
            gx = px + (gross_w - lp.local_y - lp.dy)
            gy = py + lp.local_x
            gdx, gdy = lp.dy, lp.dx
            ori_name = f"{lp.orientation_name}_PLT90"
        else:
            gx = px + lp.local_x
            gy = py + lp.local_y
            gdx, gdy = lp.dx, lp.dy
            ori_name = lp.orientation_name

        gz = pz + base_h + lp.local_z
        step_no = step_start + idx
        unwrapped.append(
            Placement(
                placement_id=f"{built_pallet.pallet_id}_B{idx + 1:03d}",
                instance_id=f"{built_pallet.pallet_id}_{lp.sku_id}_{idx + 1:03d}",
                sku_id=lp.sku_id,
                position=Point3D(x=round(gx, 6), y=round(gy, 6), z=round(gz, 6)),
                orientation=Orientation3D(
                    dx=round(gdx, 6),
                    dy=round(gdy, 6),
                    dz=round(lp.dz, 6),
                    name=ori_name,
                    is_upright=True,
                ),
                weight_kg=lp.weight_kg,
                context=pallet_placement.context,
                step_index=step_no,
            )
        )
    return unwrapped, pallet_base


def _audit_unwrapped_geometry(
    container: ContainerSpec,
    placements: Sequence[Placement],
    pallet_bases: Sequence[Dict[str, Any]],
) -> List[str]:
    """独立核验展开后的原箱无越界、无碰撞且均位于对应托盘底座上方。"""
    issues: List[str] = []
    base_by_id = {b["pallet_id"]: b for b in pallet_bases}

    for i, p in enumerate(placements):
        if (
            p.min_x < -EPS
            or p.min_y < -EPS
            or p.min_z < -EPS
            or p.max_x > container.Lx + EPS
            or p.max_y > container.Ly + EPS
            or p.max_z > container.Lz + EPS
        ):
            issues.append(f"原箱越界: {p.placement_id} aabb={p.aabb()}")
        pid = p.placement_id.rsplit("_B", 1)[0]
        base = base_by_id.get(pid)
        if base is not None and p.min_z + EPS < base["z"] + base["dz"]:
            issues.append(f"原箱低于托盘面: {p.placement_id} z={p.min_z} < base_top={base['z'] + base['dz']}")

    # 轻量级 O(N^2) 原箱碰撞检测（仅在存在潜在重叠时报告）
    n = len(placements)
    for i in range(n):
        a = placements[i]
        for j in range(i + 1, n):
            b = placements[j]
            ox = min(a.max_x, b.max_x) - max(a.min_x, b.min_x)
            oy = min(a.max_y, b.max_y) - max(a.min_y, b.min_y)
            oz = min(a.max_z, b.max_z) - max(a.min_z, b.min_z)
            if ox > EPS and oy > EPS and oz > EPS:
                issues.append(f"原箱碰撞: {a.placement_id} 与 {b.placement_id}")
                if len(issues) >= 10:
                    return issues
    return issues


def _audit_unwrapped_hard_constraints(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    unwrapped_placements: Sequence[Placement],
    pallet_bases: Sequence[Dict[str, Any]],
) -> List[str]:
    """展开原箱后补跑统一硬约束复检（以虚拟托盘底座作为支撑面）。"""
    if not unwrapped_placements:
        return []
    base_skus: List[CargoSKU] = []
    base_placements: List[Placement] = []
    for idx, b in enumerate(pallet_bases):
        pid = str(b["pallet_id"])
        base_sku_id = f"__PALLET_BASE_{pid}"
        dx, dy, dz = float(b["dx"]), float(b["dy"]), float(b["dz"])
        base_skus.append(
            CargoSKU(
                sku_id=base_sku_id,
                name=f"PalletBase-{pid}",
                box=BoxDim(x=dx, y=dy, z=dz),
                weight_kg=0.0,
                quantity=QuantityPlan(required=1),
                stacking_policy=StackingPolicy(
                    allow_stacking_on_top=True,
                    max_stack_layers=99,
                    max_bearing_kg=1e6,
                ),
            )
        )
        base_placements.append(
            Placement(
                placement_id=f"{pid}_BASE",
                instance_id=f"{pid}_BASE_{idx}",
                sku_id=base_sku_id,
                position=Point3D(x=float(b["x"]), y=float(b["y"]), z=float(b["z"])),
                orientation=Orientation3D(dx=dx, dy=dy, dz=dz, name="PALLET_BASE", is_upright=True),
                weight_kg=0.0,
                context=PlacementContext.FOUNDATION,
                step_index=0,
            )
        )
    hc_report = validate_plan_hard_constraints(
        container,
        [*base_placements, *unwrapped_placements],
        [*cargo_skus, *base_skus],
    )
    if hc_report.is_valid:
        return []
    detail = "；".join(hc_report.reasons[:5]) if hc_report.reasons else f"hard_violations={hc_report.total_hard_violations}"
    return [f"展开硬约束复检未通过: {detail}"]


def solve_palletized(
    container_spec: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    pallet_code: Union[str, PalletSpec] = "EUR_EPAL",
    options: Optional[Dict[str, Any]] = None,
    allow_double_stack: bool = True,
    allow_mixed_residual: bool = True,
    time_budget: Optional[float] = None,
    seed: Optional[int] = None,
    solver_factory: Optional[Callable[[ContainerSpec], Any]] = None,
) -> PalletizedPlanResult:
    """
    两阶段托盘化装柜端到端入口（Box -> Pallet -> Container）。

    1. Stage 1：调用 build_pallets 组装单品整托与尾数混托，生成虚拟 CargoSKU；
    2. Stage 2：通过 solver_factory（默认 UnifiedSolver）装载虚拟托盘并显式透传 time_budget 与 seed；
    3. Unwrap：将整托 Placement 精确展开为原箱 Placement 与托盘底座 pallet_bases，
       并通过 IndependentGlobalValidator、几何核验与 validate_plan_hard_constraints 保障无越界、无碰撞。
    """
    pallet_spec = get_pallet_spec(pallet_code)
    built_pallets, virtual_skus, unplaced_skus = build_pallets(
        cargo_skus=cargo_skus,
        pallet_spec=pallet_spec,
        container_spec=container_spec,
        allow_double_stack=allow_double_stack,
        allow_mixed_residual=allow_mixed_residual,
    )

    if not virtual_skus:
        return PalletizedPlanResult(
            status="EMPTY",
            container=container_spec,
            pallet_spec=pallet_spec,
            placements=[],
            pallet_bases=[],
            pallet_count=0,
            utilization=0.0,
            unplaced_skus=dict(unplaced_skus),
            built_pallets=built_pallets,
        )

    solver_options = dict(options or {})
    eff_budget = (
        float(time_budget)
        if time_budget is not None
        else solver_options.get("time_budget", solver_options.get("time_budget_sec"))
    )
    eff_seed = int(seed if seed is not None else solver_options.get("seed", 42))
    solver = solver_factory(container_spec) if solver_factory is not None else UnifiedSolver(container_spec)
    solve_kwargs: Dict[str, Any] = {"options": solver_options, "seed": eff_seed}
    if eff_budget is not None:
        solve_kwargs["time_budget"] = float(eff_budget)
    solution = solver.solve(virtual_skus, **solve_kwargs)
    validation_result = (
        solution.validation_result
        if getattr(solution, "validation_result", None) is not None
        else IndependentGlobalValidator.validate(container_spec, solution.placements, virtual_skus)
    )

    pallet_map = {p.pallet_id: p for p in built_pallets}
    placed_pallet_ids: List[str] = []
    unwrapped_placements: List[Placement] = []
    pallet_bases: List[Dict[str, Any]] = []
    step_cursor = 1

    for p_pl in solution.placements:
        built = pallet_map.get(p_pl.sku_id)
        if built is None:
            continue
        placed_pallet_ids.append(built.pallet_id)
        boxes, base_meta = unwrap_pallet_placement(p_pl, built, step_start=step_cursor)
        unwrapped_placements.extend(boxes)
        pallet_bases.append(base_meta)
        step_cursor += len(boxes)

    placed_set = set(placed_pallet_ids)
    total_unplaced = dict(unplaced_skus)
    for built in built_pallets:
        if built.pallet_id not in placed_set:
            for sid, cnt in built.sku_counts().items():
                total_unplaced[sid] = total_unplaced.get(sid, 0) + cnt

    cargo_vol = sum(p.volume for p in unwrapped_placements)
    utilization = round((cargo_vol / max(container_spec.volume, 1e-6)) * 100.0, 4)
    unwrapped_issues = _audit_unwrapped_geometry(container_spec, unwrapped_placements, pallet_bases)
    unwrapped_issues.extend(
        _audit_unwrapped_hard_constraints(container_spec, cargo_skus, unwrapped_placements, pallet_bases)
    )

    return PalletizedPlanResult(
        status=solution.status,
        container=container_spec,
        pallet_spec=pallet_spec,
        placements=unwrapped_placements,
        pallet_bases=pallet_bases,
        pallet_count=len(placed_pallet_ids),
        utilization=utilization,
        unplaced_skus=total_unplaced,
        built_pallets=built_pallets,
        placed_pallet_ids=placed_pallet_ids,
        validation_result=validation_result,
        solver_solution=solution,
        unwrapped_issues=unwrapped_issues,
    )
