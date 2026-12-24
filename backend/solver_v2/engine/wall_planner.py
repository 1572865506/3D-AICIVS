"""
工业排墙顺序、墙厚选优、伴侣筛选与目标堆高规划器（Phase 2 - Wall Sequence Planner）。

用途：
- 估算货单真实可装体积占比（综合体积与载重瓶颈），识别满柜 / 不满柜 / 载重受限场景；
- 计算每个 SKU 的物理「可自叠最大高度 self_h」（综合限高、限层、最大承重与面压），
  避免把仅能叠 0.6m 高的承重受限件提前铺满地板而浪费上方 2 米立体空间；
- 为横墙构造器提供排墙队列规划 `plan_wall_sequence()`、单墙厚度选优 `pick_wall_depth()`
  与局部不散落伴侣筛选 `pick_local_companions()`。

输入/输出：
- 输入：ContainerSpec, Dict[str, CargoSKU], Dict[str, int] 等
- 输出：WallPlanSpec、wall_dx、局部伴侣 SKU 列表

被谁调用：
- backend/solver_v2/engine/wall_section.py、tests/test_wall_section_builder.py
"""
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, PackingRole, ZoneType
from backend.solver_v2.engine.blocks import _max_layers_for_sku, get_legal_orientations, is_top_cap_sku
from backend.solver_v2.engine.ems import EMS

if TYPE_CHECKING:
    from backend.solver_v2.engine.construct import PlacementState

_EPS = 1e-4


@dataclass(frozen=True)
class WallPlanSpec:
    """横墙构造方案规划参数。"""

    est_fill_ratio: float
    is_partial_load: bool
    is_weight_bound: bool
    target_heights: Tuple[Tuple[str, float], ...]
    primary_order: Tuple[str, ...]
    secondary_order: Tuple[str, ...]
    sku_tiers: Dict[str, int]


def is_door_sku(sku: CargoSKU) -> bool:
    """判定是否为允许进门区/封门的 SKU（含目标门区或薄板封门能力标记）。"""
    return bool(sku.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in sku.packing_roles)


def _zone_order_rank(sku: CargoSKU) -> int:
    """区位装柜次序：REAR(最里面)=0，常规/中间=1，DOOR(封柜门)=2。"""
    if is_door_sku(sku):
        return 2
    if sku.target_zone == ZoneType.REAR:
        return 0
    return 1


def is_confined_door_sku(sku: CargoSKU, door_seal_confine: bool = False) -> bool:
    """判定该 SKU 是否被硬限制只能在门区 `[door_start, Lx]` 放置（与 construct.py:316 对齐）。"""
    return bool(door_seal_confine and is_door_sku(sku))


def estimate_sku_self_height(sku: CargoSKU, eff_lz: float) -> float:
    """估算单 SKU 自叠可达的最大物理高度（综合可叠性、限层、承重与面压）。"""
    stk = sku.stacking_policy
    dz = max(float(sku.box.z), 0.04)
    if not stk.allow_stacking_on_top or stk.max_stack_layers == 1:
        return min(eff_lz, dz)
    max_l = max(1, int((eff_lz + 1e-4) // dz))
    if stk.max_stack_layers is not None:
        max_l = min(max_l, int(stk.max_stack_layers))
    if stk.max_bearing_kg is not None and sku.weight_kg > 1e-6:
        max_l = min(max_l, 1 + int((float(stk.max_bearing_kg) + 1e-6) // float(sku.weight_kg)))
    if stk.max_pressure_kg_m2 is not None and sku.weight_kg > 1e-6:
        area = max(float(sku.box.x) * float(sku.box.y), 1e-6)
        max_l = min(max_l, 1 + int((float(stk.max_pressure_kg_m2) * area + 1e-6) // float(sku.weight_kg)))
    return min(eff_lz, max(1, max_l) * dz)


def estimate_fillable_ratio(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    remaining: Dict[str, int],
) -> Tuple[float, bool]:
    """估算综合体积与载重约束下的理论可装满比例，并判定是否载重受限。"""
    c_vol = max(float(container.volume), 1e-9)
    max_pay = max(float(container.max_payload_kg), 1e-6)
    tot_vol, tot_w = 0.0, 0.0
    for sid, q in remaining.items():
        if q <= 0 or sid not in sku_map:
            continue
        s = sku_map[sid]
        tot_vol += float(s.box.volume) * q
        tot_w += float(s.weight_kg) * q
    vol_ratio = tot_vol / c_vol
    is_weight_bound = tot_w > max_pay * 1.05
    if tot_w > max_pay and tot_w > 1e-6:
        vol_ratio *= (max_pay / tot_w)
    return vol_ratio, is_weight_bound


def _sku_base_tier(sku: CargoSKU, eff_lz: float, *, door_seal_confine: bool = False) -> int:
    """工业建墙层级：0=抗压高墙主力，1=中高自叠主力，2=低自叠/承重受限/封顶件，3=严格门区专用件。"""
    if is_confined_door_sku(sku, door_seal_confine):
        return 3
    stk = sku.stacking_policy
    self_h = estimate_sku_self_height(sku, eff_lz)
    ratio = self_h / max(eff_lz, 1e-6)
    if (stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY) and ratio >= 0.45:
        return 0
    if not is_top_cap_sku(sku) and ratio >= 0.55:
        return 0
    if ratio >= 0.62 and stk.allow_stacking_on_top:
        return 0 if not is_top_cap_sku(sku) else 1
    if ratio >= 0.42 and stk.allow_stacking_on_top:
        return 1
    return 2


def plan_wall_sequence(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    remaining: Dict[str, int],
    *,
    eff_lz: float,
    door_seal_confine: bool = False,
) -> WallPlanSpec:
    """生成工业按类排墙顺序与目标限高方案（满高横墙 + 不满柜低重心平铺/载重优排）。"""
    active = [sid for sid, q in remaining.items() if q > 0 and sid in sku_map]
    est_fill, is_weight_bound = estimate_fillable_ratio(container, sku_map, remaining)
    is_partial = est_fill < 0.72
    sku_tiers = {sid: _sku_base_tier(sku_map[sid], eff_lz, door_seal_confine=door_seal_confine) for sid in active}
    sku_self_h = {sid: estimate_sku_self_height(sku_map[sid], eff_lz) for sid in active}

    min_h = min((float(sku_map[s].box.z) for s in active), default=0.3)
    target_heights: List[Tuple[str, float]] = [("full_height", float(eff_lz))]
    if is_partial and active:
        low_z = max(min_h * 1.05, min(float(eff_lz) * 0.85, float(eff_lz) * max(0.48, est_fill * 1.18)))
        if low_z < float(eff_lz) - 0.25:
            target_heights.append(("low_profile", round(low_z, 4)))

    def _primary_key(sid: str):
        s = sku_map[sid]
        q = int(remaining.get(sid, 0))
        tot_v = float(s.box.volume) * q
        vol_per_kg = float(s.box.volume) / max(float(s.weight_kg), 0.1)
        tier = sku_tiers[sid]
        low_h_key = -round(sku_self_h[sid], 2) if tier == 2 else 0.0
        return (
            0 if not s.quantity.is_elastic else 1,
            -int(s.unload_stop or 0),
            _zone_order_rank(s),
            tier,
            low_h_key,
            -round(vol_per_kg, 4) if is_weight_bound else -round(tot_v, 3),
            -round(tot_v, 3),
            sid,
        )

    def _secondary_key(sid: str):
        s = sku_map[sid]
        q = int(remaining.get(sid, 0))
        tot_v = float(s.box.volume) * q
        depth_bucket = int(round(max(float(s.box.x), float(s.box.y)) / 0.15))
        return (
            0 if not s.quantity.is_elastic else 1,
            -int(s.unload_stop or 0),
            _zone_order_rank(s),
            sku_tiers[sid],
            -depth_bucket,
            -round(tot_v, 3),
            sid,
        )

    return WallPlanSpec(
        est_fill_ratio=round(est_fill, 4),
        is_partial_load=is_partial,
        is_weight_bound=is_weight_bound,
        target_heights=tuple(target_heights),
        primary_order=tuple(sorted(active, key=_primary_key)),
        secondary_order=tuple(sorted(active, key=_secondary_key)),
        sku_tiers=sku_tiers,
    )


def pick_wall_depth(
    sku: CargoSKU, avail: int, container: ContainerSpec,
    rem_x: float, target_lz: float, cur_x: float, door_open_stability: bool,
    prefer_clean_y: bool = False,
) -> Optional[float]:
    """为主力 SKU 选出截面（Y×Z）铺满度最高、抗倾覆且不越界的横墙厚度 wall_dx。"""
    probe = EMS(cur_x, 0.0, 0.0, cur_x + rem_x, container.Ly, target_lz)
    legal = [
        (ori, ctx) for ori, ctx in get_legal_orientations(sku, probe, container)
        if ori.dx <= rem_x + _EPS and ori.dy <= container.Ly + _EPS and ori.dz <= target_lz + _EPS
    ]
    if not legal:
        return None
    best_dx, best_key = None, None
    for ori, _ctx in legal:
        safe = (2.0 * ori.dx >= 1.5 * ori.dz - _EPS) or (
            not door_open_stability and cur_x + ori.dx >= container.Lx - 0.04 - _EPS
        )
        my = int((container.Ly + _EPS) // ori.dy)
        mz = _max_layers_for_sku(sku, probe, ori)
        if my <= 0 or mz <= 0:
            continue
        ny = min(my, avail)
        nz = min(mz, max(1, avail // max(1, ny)))
        y_cov = (ny * ori.dy) / max(container.Ly, 1e-6)
        rem_y = max(0.0, container.Ly - ny * ori.dy)
        clean_y = 1 if (rem_y <= 0.04 + _EPS or rem_y >= 0.28 - _EPS) else 0
        yz_cov = (ny * ori.dy * nz * ori.dz) / max(container.Ly * target_lz, 1e-6)
        key = (
            (1 if safe else 0, clean_y, round(y_cov, 3), round(yz_cov, 3), -round(ori.dx, 3))
            if prefer_clean_y
            else (1 if safe else 0, round(y_cov, 3), round(yz_cov, 3), clean_y, -round(ori.dx, 3))
        )
        if best_key is None or key > best_key:
            best_key, best_dx = key, float(ori.dx)
    if best_dx is None:
        return None
    if best_dx < 0.22 and avail >= 10:
        mult = min(3, max(1, int(0.46 // max(best_dx, 0.05))))
        if best_dx * mult <= rem_x + _EPS:
            best_dx *= mult
    return min(rem_x, best_dx + 0.005)


def pick_local_companions(
    state: "PlacementState", queue: Sequence[str], sku_tiers: Dict[str, int],
    lead_sid: str, wall_dx: float, x_hi: float, allow_el: bool,
) -> Tuple[List[str], List[str]]:
    """筛选同墙局部伴侣：(1)紧邻 3 个队列邻居与小批量补宽件；(2)低自叠/轻泡封顶件（仅限上层）。"""
    rem_pay = max(0.0, state.container.max_payload_kg - state.weight)
    active_after = [s for s in queue if s != lead_sid and state.remaining.get(s, 0) > 0]
    near_neighbors = set(active_after[:3])
    width_cands, cap_cands = [], []
    for s in active_after:
        sku = state.sku_map[s]
        if (not allow_el) and sku.quantity.is_elastic:
            continue
        if state.has_door_skus and is_confined_door_sku(sku, state.door_seal_confine) and x_hi < state.door_start - 0.05:
            continue
        if sku.weight_kg > rem_pay + 1e-5 or min(sku.box.x, sku.box.y, sku.box.z) > wall_dx + 0.01:
            continue
        rem_vol = float(sku.box.volume) * state.remaining[s]
        if s in near_neighbors or rem_vol <= 1.2:
            width_cands.append(s)
        if sku_tiers.get(s, 0) >= 2 or is_top_cap_sku(sku) or rem_vol <= 1.2:
            cap_cands.append(s)
    return width_cands[:16], cap_cands[:24]


def pick_slice_backfill_skus(
    state: "PlacementState",
    queue: Sequence[str],
    slice_dx: float,
    x_hi: float,
    target_lz: float,
    allow_el: bool,
) -> List[str]:
    """当横墙切片仍存在空腔时，从剩余可用 SKU 中选出沿 X 贴合切片厚度的高匹配补缝清单。"""
    rem_pay = max(0.0, state.container.max_payload_kg - state.weight)
    probe = EMS(max(0.0, x_hi - slice_dx), 0.0, 0.0, x_hi, state.container.Ly, target_lz)
    scored: List[Tuple[Tuple[int, float, float, str], str]] = []
    for sid in queue:
        if state.remaining.get(sid, 0) <= 0:
            continue
        sku = state.sku_map[sid]
        if (not allow_el) and sku.quantity.is_elastic:
            continue
        if state.has_door_skus and is_confined_door_sku(sku, state.door_seal_confine) and x_hi < state.door_band_start - 0.05:
            continue
        if sku.weight_kg > rem_pay + 1e-5:
            continue
        best_dx = 0.0
        for ori, _ctx in get_legal_orientations(sku, probe, state.container):
            if ori.dx <= slice_dx + 0.008 and ori.dy <= state.container.Ly + _EPS and ori.dz <= target_lz + _EPS:
                if ori.dx > best_dx:
                    best_dx = float(ori.dx)
        if best_dx <= 0.0:
            continue
        dx_fit = best_dx / max(slice_dx, 1e-6)
        scored.append(((1 if not sku.quantity.is_elastic else 0, round(dx_fit, 3), round(float(sku.box.volume) * state.remaining[sid], 3), sid), sid))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [sid for _, sid in scored[:28]]
