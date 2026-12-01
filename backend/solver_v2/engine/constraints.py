"""
新通用装柜引擎统一硬约束门禁（P0）。

用途：
- 收敛所有新旧引擎的物理与工业硬约束复检，确保任何引擎结果都必须通过同一道门禁；
- 内部复用生产 IndependentGlobalValidator，并补充通用工业硬规则核查：
  1. 0 碰撞（overlap_violations）
  2. 0 越界（bounds_violations）
  3. 0 生产验证器 FATAL 违规
  4. 需竖放/易碎显示类货物必须竖放（不得侧放/平放）
  5. 0 重压轻（不得在易碎/禁止顶叠货物上方叠压，且不得出现重货压易碎货）
  6. 多站 unload_stop LIFO 顺序硬门禁（后卸站不得晚于先卸站或阻挡先卸站出柜）

输入/输出：
- 输入：ContainerSpec, Sequence[Placement], Sequence[CargoSKU]
- 输出：HardConstraintReport（不可变审计报告）

被谁调用：
- backend/solver_v2/engine/adapter.py、bench/run_bench.py、tests/test_p0_engine_contract.py
"""
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from backend.solver_v2.domain.models import (
    CargoClass,
    CargoSKU,
    ContainerSpec,
    Placement,
)
from backend.solver_v2.validation.independent_validator import (
    IndependentGlobalValidator,
)
from backend.solver_v2.validation.types import ValidationResult, ViolationSeverity

_Z_CONTACT_TOL = 2e-2
_OVERLAP_AREA_TOL = 1e-4
_HEAVY_TO_LIGHT_RATIO = 2.0


@dataclass(frozen=True)
class HardConstraintReport:
    """统一硬约束门禁复检报告（不可变）。"""

    is_valid: bool
    collision_count: int
    oob_count: int
    validator_fatal_count: int
    upright_display_violations: int
    heavy_on_light_violations: int
    total_hard_violations: int
    reasons: Tuple[str, ...]
    multistop_lifo_violations: int = 0


def _xy_overlap_area(a: Placement, b: Placement) -> float:
    ox = min(a.max_x, b.max_x) - max(a.min_x, b.min_x)
    if ox <= 0.0:
        return 0.0
    oy = min(a.max_y, b.max_y) - max(a.min_y, b.min_y)
    if oy <= 0.0:
        return 0.0
    return ox * oy


def _requires_strict_upright(cargo: CargoSKU) -> bool:
    """基于通用策略属性判定货物是否必须严格竖放（不依赖任何名称/编号硬编码）。"""
    ori = cargo.orientation_policy
    if ori.allow_upright and (not ori.allow_flat) and (not ori.allow_side):
        return True
    if cargo.cargo_profile is not None and cargo.cargo_profile.handling_policy.keep_upright:
        if not ori.allow_flat and not ori.allow_side:
            return True
    return False


def _audit_industrial_rules(
    placements: Sequence[Placement],
    cargo_map: Dict[str, CargoSKU],
) -> Tuple[int, int, List[str]]:
    """
    检查两项通用工业硬规则：
    1. 严格竖放件（含易碎显示器等）必须保持 is_upright=True；
    2. 禁止重压轻：
       - 下层为 FRAGILE 或 allow_stacking_on_top=False 时，其正上方不得叠压任何货物；
       - 下层为 FRAGILE 且上层为 HEAVY，或上层单箱重量显著重于下层（>2x）且下层为 FRAGILE 时拒收。
    """
    upright_viols = 0
    heavy_on_light_viols = 0
    reasons: List[str] = []

    for p in placements:
        cargo = cargo_map.get(p.sku_id)
        if cargo is None:
            continue
        if _requires_strict_upright(cargo) and not p.orientation.is_upright:
            upright_viols += 1
            if upright_viols <= 3:
                reasons.append(f"UPRIGHT_REQUIRED:{p.placement_id}")

    n = len(placements)
    if n < 2:
        return upright_viols, heavy_on_light_viols, reasons

    # 按 min_z 排序以加速上下接触检测
    ordered = sorted(placements, key=lambda item: item.min_z)
    for i, lower in enumerate(ordered):
        lower_cargo = cargo_map.get(lower.sku_id)
        if lower_cargo is None:
            continue
        lower_fragile = lower_cargo.cargo_class == CargoClass.FRAGILE
        lower_no_top = not lower_cargo.stacking_policy.allow_stacking_on_top
        if not (lower_fragile or lower_no_top):
            continue

        top_z = lower.max_z
        for j in range(i + 1, n):
            upper = ordered[j]
            if upper.min_z > top_z + _Z_CONTACT_TOL:
                break
            if abs(upper.min_z - top_z) > _Z_CONTACT_TOL:
                continue
            if _xy_overlap_area(lower, upper) <= _OVERLAP_AREA_TOL:
                continue

            upper_cargo = cargo_map.get(upper.sku_id)
            upper_is_heavy = (
                upper_cargo is not None and upper_cargo.cargo_class == CargoClass.HEAVY
            )
            much_heavier = (
                lower.weight_kg > 1e-6
                and upper.weight_kg > lower.weight_kg * _HEAVY_TO_LIGHT_RATIO
            )
            if lower_no_top or (lower_fragile and (upper_is_heavy or much_heavier)):
                heavy_on_light_viols += 1
                if heavy_on_light_viols <= 3:
                    reasons.append(f"HEAVY_ON_LIGHT:{upper.placement_id}_ON_{lower.placement_id}")

    return upright_viols, heavy_on_light_viols, reasons


def _audit_multistop_lifo(
    placements: Sequence[Placement],
    cargo_map: Dict[str, CargoSKU],
) -> Tuple[int, List[str]]:
    """
    检查多站 unload_stop LIFO 顺序硬门禁：
    - 集装箱内壁为 x=0，柜门为 x=Lx；先卸站（stop 值小）应更靠门侧，后卸站（stop 值大）更靠内侧；
    - 对任意 stop_a > stop_b 的箱体对 (a, b)：
      1. 纵向区段约束：a.min_x <= b.max_x + tol（后卸站不得整体晚于先卸站）；
      2. 出柜不阻挡约束：若 YZ 投影重叠，则 a.max_x <= b.min_x + tol（后卸站不得挡在先卸站门侧）；
      3. 不压顶约束：若 XY 投影重叠，则 a.min_z < b.max_z - tol（后卸站不得压在先卸站上方）。
    """
    stop_items: List[Tuple[int, Placement]] = []
    for p in placements:
        cargo = cargo_map.get(p.sku_id)
        if cargo is not None and cargo.unload_stop is not None:
            stop_items.append((int(cargo.unload_stop), p))
    if len(stop_items) < 2:
        return 0, []

    stops = {s for s, _ in stop_items}
    if len(stops) < 2:
        return 0, []

    viols = 0
    reasons: List[str] = []
    tol = 1e-3
    n = len(stop_items)
    for i in range(n):
        sa, pa = stop_items[i]
        for j in range(i + 1, n):
            sb, pb = stop_items[j]
            if sa == sb:
                continue
            later, earlier = (pa, pb) if sa > sb else (pb, pa)
            bad = False
            if later.min_x > earlier.max_x + tol:
                bad = True
            else:
                oy = min(later.max_y, earlier.max_y) - max(later.min_y, earlier.min_y)
                oz = min(later.max_z, earlier.max_z) - max(later.min_z, earlier.min_z)
                if oy > tol and oz > tol and later.max_x > earlier.min_x + tol:
                    bad = True
                elif oy > tol:
                    ox = min(later.max_x, earlier.max_x) - max(later.min_x, earlier.min_x)
                    if ox > tol and later.min_z >= earlier.max_z - _Z_CONTACT_TOL:
                        bad = True
            if bad:
                viols += 1
                if viols <= 3:
                    reasons.append(f"MULTISTOP_LIFO:{later.placement_id}_BLOCKS_{earlier.placement_id}")
    return viols, reasons


def validate_plan_hard_constraints(
    container_spec: ContainerSpec,
    placements: Sequence[Placement],
    cargo_skus: Sequence[CargoSKU],
) -> HardConstraintReport:
    """
    统一硬约束复检门禁。

    复用生产 IndependentGlobalValidator，并叠加通用工业硬规则与多站 LIFO 复检。
    仅当所有硬约束违规数为 0 且生产验证器判定合法时，返回 is_valid=True。
    """
    pl_list = list(placements)
    sku_list = list(cargo_skus)
    cargo_map = {sku.sku_id: sku for sku in sku_list}

    val_res: ValidationResult = IndependentGlobalValidator.validate(
        container_spec,
        pl_list,
        sku_list,
    )
    collision_count = len(val_res.overlap_violations)
    oob_count = len(val_res.bounds_violations)
    fatal_violations = [
        v for v in val_res.violations if v.severity == ViolationSeverity.FATAL
    ]
    validator_fatal_count = len(fatal_violations)

    upright_viols, heavy_on_light_viols, extra_reasons = _audit_industrial_rules(
        pl_list, cargo_map
    )
    lifo_viols, lifo_reasons = _audit_multistop_lifo(pl_list, cargo_map)

    reasons: List[str] = list(val_res.rejection_reasons[:5])
    reasons.extend(extra_reasons)
    reasons.extend(lifo_reasons)

    # 总硬违规数取验证器 FATAL 与补充工业规则之和（避免重复统计碰撞/越界）
    total_hard = (
        max(validator_fatal_count, collision_count + oob_count)
        + upright_viols
        + heavy_on_light_viols
        + lifo_viols
    )
    is_valid = bool(val_res.is_valid) and total_hard == 0

    return HardConstraintReport(
        is_valid=is_valid,
        collision_count=collision_count,
        oob_count=oob_count,
        validator_fatal_count=validator_fatal_count,
        upright_display_violations=upright_viols,
        heavy_on_light_violations=heavy_on_light_viols,
        total_hard_violations=total_hard,
        reasons=tuple(reasons),
        multistop_lifo_violations=lifo_viols,
    )
