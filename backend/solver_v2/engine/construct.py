"""
通用 3D 装柜构造与 Anytime 迭代加宽束搜索主内核（R2/R3/R4）。

用途：
- 整合 EMSSet + R3 约束内生复合块 + R4 地板优先 2D 分解 + R2 迭代加宽束搜索 + LNS；
- 实时硬约束预检门禁：碰撞、越界、支撑 >= 0.70、承重/同 SKU 层数、落地、严格竖放、
  重不压轻、顶空净高、人工举高、隔离净距、抗倾覆安全因子、多站 LIFO 及动态门区边界；
- 硬性清零弹性倒挂：只要存在可放置刚性 SKU，严格禁止放入弹性件；同 seed 100% 确定。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], budget_s, seed, options
- 输出：List[Placement]（0 硬约束违规、同 seed 100% 确定）

被谁调用：
- backend/solver_v2/engine/adapter.py、id_beam.py、floor_first.py、lns.py 及测试套件
"""
from dataclasses import dataclass
import math, random, time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, PackingRole, Placement, PlacementContext, Point3D, ZoneType
from backend.solver_v2.engine.blocks import CandidateBlock, gen_blocks
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.engine.objective import score_state
from backend.solver_v2.engine.router import RoutePlan, route_solver_config
from backend.solver_v2.engine.step_budget import ExecutionBudget

_TOL, _Z_TOL, _LIFO_Z_TOL, _BUCKET_W = 1e-4, 1e-3, 0.02, 1.0


@dataclass
class _BoxMeta:
    """实时硬约束校验用轻量箱体元数据。"""

    x0: float; y0: float; z0: float; x1: float; y1: float; z1: float
    weight: float; sku_id: str; is_fragile: bool; allow_top: bool
    max_bearing: Optional[float]; max_pressure: Optional[float]; max_layers: Optional[int]
    layer_idx: int; top_load: float
    seg_tag: Optional[str]; incompat: Tuple[str, ...]; min_sep: float
    unload_stop: Optional[int] = None
    is_heavy: bool = False
    sup_edges: Tuple[Tuple[int, float], ...] = ()
    bulge_half: float = 0.0
    forbid_above: Tuple[CargoClass, ...] = ()
    cargo_class: CargoClass = CargoClass.STANDARD


def _compute_safe_door_depth(container: ContainerSpec, sku_map: Dict[str, CargoSKU]) -> float:
    """按门封 SKU 合法朝向几何计算保守安全封门深度（对齐独立验证器，零冻结模块依赖）。"""
    door_skus = [s for s in sku_map.values() if int(s.quantity.required) > 0 and (s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles)]
    if not door_skus:
        return float(container.door_zone_length_m)
    door_ids = {s.sku_id for s in door_skus}
    non_door_vol = sum(
        float(s.box.volume) * int(s.quantity.required)
        for s in sku_map.values()
        if int(s.quantity.required) > 0 and s.sku_id not in door_ids
    )
    low_fill = non_door_vol <= float(container.volume) * 0.72
    cs_area, max_res_depth, max_unit_depth = max(float(container.Ly) * float(container.Lz), 1e-6), 0.0, 0.0
    for s in door_skus:
        qty = int(s.quantity.required)
        oris = s.orientation_policy.get_legal_orientations(s.box, PlacementContext.DOOR_SEAL) or s.orientation_policy.get_legal_orientations(s.box, PlacementContext.MAIN_WALL)
        if oris:
            best_o = min(oris, key=lambda o: o.dx)
            unit_depth, face_area = float(best_o.dx), max(float(best_o.dy) * float(best_o.dz), 1e-6)
        else:
            unit_depth, face_area = min(float(s.box.x), float(s.box.y)), max(float(s.box.y) * float(s.box.z), 1e-6)
        if unit_depth <= float(container.door_zone_length_m) + 1e-4:
            max_unit_depth = max(max_unit_depth, unit_depth)
        layer_cap = max(1, int(cs_area // face_area))
        if low_fill:
            # 柜内余量充足时优先为显式封门货单预留完整封门深度，避免人为截断门区箱数
            max_res_depth += math.ceil(qty / layer_cap) * unit_depth
        else:
            target_share = max(1, layer_cap // max(1, len(door_skus)))
            res_qty = min(qty, max(target_share, min(qty, 2 * target_share)))
            if qty > 10 and res_qty >= qty:
                res_qty = max(target_share, int(qty * 0.4))
            max_res_depth = max(max_res_depth, math.ceil(res_qty / layer_cap) * unit_depth)
    if low_fill:
        min_depth = min(float(container.Lx) * 0.25, max(0.20, max_res_depth + 0.02))
    else:
        min_depth = min(float(container.Lx) * 0.25, max(0.20, max_res_depth * 0.7))
    safe_depth = max(min_depth + 0.03, max_unit_depth + 0.005 if max_unit_depth > 0.0 else 0.0)
    return min(float(container.door_zone_length_m), safe_depth)


def _lifo_ok(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, s_c: int, m: _BoxMeta) -> bool:
    """多站 LIFO 实时硬门禁：后卸站不得晚于、阻挡或压在先卸站上方。"""
    if m.unload_stop is None or s_c == m.unload_stop:
        return True
    if s_c > m.unload_stop:
        lx0, ly0, lz0, lx1, ly1, lz1, ex0, ey0, ez0, ex1, ey1, ez1 = x0, y0, z0, x1, y1, z1, m.x0, m.y0, m.z0, m.x1, m.y1, m.z1
    else:
        lx0, ly0, lz0, lx1, ly1, lz1, ex0, ey0, ez0, ex1, ey1, ez1 = m.x0, m.y0, m.z0, m.x1, m.y1, m.z1, x0, y0, z0, x1, y1, z1
    if lx0 > ex1 + 1e-3:
        return False
    oy, oz = min(ly1, ey1) - max(ly0, ey0), min(lz1, ez1) - max(lz0, ez0)
    if oy > 1e-3 and oz > 1e-3 and lx1 > ex0 + 1e-3:
        return False
    return not (oy > 1e-3 and (min(lx1, ex1) - max(lx0, ex0)) > 1e-3 and lz0 >= ez1 - _LIFO_Z_TOL)


def _pack_meta(m: "_BoxMeta"):
    """把 `_BoxMeta` 打包为 Rust `CommitState` 期望的扁平元组（数值/整型/字符串三段）。"""
    return (
        (float(m.x0), float(m.y0), float(m.z0), float(m.x1), float(m.y1), float(m.z1),
         float(m.weight),
         -1.0 if m.max_bearing is None else float(m.max_bearing),
         -1.0 if m.max_pressure is None else float(m.max_pressure),
         float(m.min_sep), float(m.top_load)),
        (-1 if m.max_layers is None else int(m.max_layers), int(m.layer_idx),
         -1 if m.unload_stop is None else int(m.unload_stop),
         1 if m.is_fragile else 0, 1 if m.allow_top else 0, 1 if m.is_heavy else 0),
        (str(m.sku_id), "" if m.seg_tag is None else str(m.seg_tag), tuple(m.incompat)),
    )


def _pack_sku_item(sku: CargoSKU, item: Any):
    """把候选块单个箱体 + SKU 策略打包为 Rust `commit_block` 期望的扁平元组。"""
    op, stk, ori = sku.orientation_policy, sku.stacking_policy, item.orientation
    zp = sku.cargo_profile.zone_policy if sku.cargo_profile else None
    hp = sku.cargo_profile.handling_policy if sku.cargo_profile else None
    is_frag = bool(sku.cargo_class == CargoClass.FRAGILE or (hp and hp.fragile) or CargoClass.HEAVY in stk.forbidden_above_categories)
    return (
        (float(item.local_x), float(item.local_y), float(item.local_z),
         float(ori.dx), float(ori.dy), float(ori.dz)),
        (float(sku.weight_kg),
         -1.0 if stk.max_bearing_kg is None else float(stk.max_bearing_kg),
         -1.0 if stk.max_pressure_kg_m2 is None else float(stk.max_pressure_kg_m2),
         float(stk.min_support_ratio),
         -1.0 if hp is None or hp.max_manual_lift_z_m is None else float(hp.max_manual_lift_z_m),
         0.0 if hp is None else float(hp.min_separation_m)),
        (-1 if stk.max_stack_layers is None else int(stk.max_stack_layers),
         -1 if sku.unload_stop is None else int(sku.unload_stop)),
        (bool(ori.is_upright), is_frag,
         sku.cargo_class == CargoClass.HEAVY,
         bool(op.allow_upright), bool(op.allow_flat), bool(op.allow_side),
         bool(stk.must_be_on_floor), bool(sku.target_zone == ZoneType.FLOOR_ONLY)),
        (bool(sku.target_zone == ZoneType.DOOR), bool(PackingRole.DOOR_SEAL in sku.packing_roles),
         bool(stk.allow_stacking_on_top),
         bool(zp is not None and ZoneType.DOOR in zp.forbidden),
         bool(zp is not None and ZoneType.REAR in zp.forbidden),
         bool(zp is not None),
         bool(zp is not None and ZoneType.DOOR in zp.allowed)),
        (str(sku.sku_id),
         "" if hp is None or hp.segregation_tag is None else str(hp.segregation_tag),
         tuple(hp.incompatible_tags) if hp is not None else ()),
    )


def _compute_door_band_start(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    door_start: float,
    eff_lz: float,
) -> float:
    """计算封门件实际起点：当门封货物体积超过门区 1.2m 深度时允许从门端向内延展，避免丢箱。"""
    door_skus = [
        s for s in sku_map.values()
        if int(s.quantity.required) > 0 and (s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles)
    ]
    if not door_skus:
        return float(door_start)
    door_ids = {s.sku_id for s in door_skus}
    cs_area = max(float(container.Ly) * max(float(eff_lz), 0.5), 1e-6)
    door_req_depth = 0.0
    for s in door_skus:
        qty = int(s.quantity.required)
        oris = s.orientation_policy.get_legal_orientations(s.box, PlacementContext.DOOR_SEAL) or s.orientation_policy.get_legal_orientations(s.box, PlacementContext.MAIN_WALL)
        if oris:
            best_o = min(oris, key=lambda o: o.dx)
            unit_depth, face_area = float(best_o.dx), max(float(best_o.dy) * float(best_o.dz), 1e-6)
        else:
            unit_depth, face_area = min(float(s.box.x), float(s.box.y)), max(float(s.box.y) * float(s.box.z), 1e-6)
        layer_cap = max(1, int(cs_area // face_area))
        door_req_depth += math.ceil(qty / layer_cap) * unit_depth
    if door_req_depth <= float(container.Lx) - float(door_start) + 1e-4:
        return float(door_start)
    non_door_vol = sum(
        float(s.box.volume) * int(s.quantity.required)
        for s in sku_map.values()
        if int(s.quantity.required) > 0 and s.sku_id not in door_ids
    )
    non_door_floor = 0.0 if non_door_vol <= 1e-6 else min(float(door_start), max(0.4, non_door_vol / (cs_area * 0.85)))
    # 给非门货预留合理内侧空间，同时允许溢出门封货从 door_band_start 连贯装至门端
    overflow_start = max(0.0, float(container.Lx) - door_req_depth * 1.10)
    return min(float(door_start), max(non_door_floor * 0.85, overflow_start))


class PlacementState:
    """可克隆增量装柜状态（含 X 轴分桶空间索引、多站索引、动态门区边界与已放计数）。"""

    __slots__ = ("container", "sku_map", "ems", "remaining", "placed_counts", "placements", "metas", "buckets", "stop_indices", "weight", "eff_lz", "has_door_skus", "has_rear_rigid", "has_multistop", "has_bearing_limits", "has_bulge", "has_custom_forbidden", "door_start", "door_band_start", "door_open_stability", "door_seal_confine", "_accel_state", "_accel_backend", "_accel_suppress")

    def __init__(self, container: ContainerSpec, sku_map: Dict[str, CargoSKU], remaining: Dict[str, int], ems: Optional[EMSSet] = None, *, _door_start: Optional[float] = None, _door_band_start: Optional[float] = None, door_open_stability: bool = False, door_seal_confine: bool = False) -> None:
        self.container, self.sku_map = container, sku_map
        self.eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))
        self.has_door_skus = any(s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles for s in sku_map.values())
        self.has_rear_rigid = any(s.target_zone == ZoneType.REAR and not s.quantity.is_elastic and int(s.quantity.required) > 0 for s in sku_map.values())
        self.door_start = float(_door_start) if _door_start is not None else max(0.0, float(container.Lx) - _compute_safe_door_depth(container, sku_map))
        self.door_band_start = float(_door_band_start) if _door_band_start is not None else _compute_door_band_start(container, sku_map, self.door_start, self.eff_lz)
        self.has_multistop = len({int(s.unload_stop) for s in sku_map.values() if s.unload_stop is not None}) >= 2
        self.has_bearing_limits = any(
            s.stacking_policy.max_bearing_kg is not None or s.stacking_policy.max_pressure_kg_m2 is not None
            for s in sku_map.values()
        )
        self.has_bulge = any(s.cargo_profile is not None and float(s.cargo_profile.geometry_policy.bulge_xy_m) > 1e-9 for s in sku_map.values())
        self.has_custom_forbidden = any(any(cc != CargoClass.HEAVY for cc in s.stacking_policy.forbidden_above_categories) for s in sku_map.values())
        self.door_open_stability = bool(door_open_stability)
        self.door_seal_confine = bool(door_seal_confine)
        self.ems = ems if ems is not None else EMSSet(container.Lx, container.Ly, self.eff_lz)
        self.remaining, self.placed_counts = dict(remaining), {sid: 0 for sid in sku_map}
        self.placements, self.metas, self.buckets, self.stop_indices, self.weight = [], [], {}, [], 0.0
        self._accel_state = None
        self._accel_backend = None
        self._accel_suppress = False

    def clone(self) -> "PlacementState":
        st = PlacementState(self.container, self.sku_map, self.remaining, ems=self.ems.clone(), _door_start=self.door_start, _door_band_start=self.door_band_start, door_open_stability=self.door_open_stability, door_seal_confine=self.door_seal_confine)
        st.placed_counts, st.placements = dict(self.placed_counts), list(self.placements)
        st.metas = [_BoxMeta(*m.__dict__.values()) for m in self.metas]
        st.buckets, st.stop_indices, st.weight = {k: list(v) for k, v in self.buckets.items()}, list(self.stop_indices), self.weight
        st._accel_backend = self._accel_backend
        st._accel_state = self._accel_state.clone_state() if self._accel_state is not None else None
        return st

    def _query(self, x0: float, x1: float, pad: float = 0.0) -> List[int]:
        seen, out = set(), []
        for b in range(int(math.floor((x0 - pad) / _BUCKET_W)), int(math.floor((x1 + pad) / _BUCKET_W)) + 1):
            for idx in self.buckets.get(b, ()):
                if idx not in seen:
                    seen.add(idx); out.append(idx)
        return out

    def _add_meta(self, m: _BoxMeta) -> None:
        idx = len(self.metas); self.metas.append(m)
        if m.unload_stop is not None: self.stop_indices.append(idx)
        for b in range(int(math.floor(m.x0 / _BUCKET_W)), int(math.floor(m.x1 / _BUCKET_W)) + 1):
            self.buckets.setdefault(b, []).append(idx)
        if self._accel_state is not None and not self._accel_suppress:
            self._accel_state.add_meta(_pack_meta(m))

    def has_rigid_remaining(self) -> bool:
        return any(q > 0 and not self.sku_map[sid].quantity.is_elastic for sid, q in self.remaining.items())

    def has_elastic_remaining(self) -> bool:
        return any(q > 0 and self.sku_map[sid].quantity.is_elastic for sid, q in self.remaining.items())

    def min_rem_dim(self, *, rigid_only: bool = False) -> float:
        vals = [min(self.sku_map[sid].box.x, self.sku_map[sid].box.y, self.sku_map[sid].box.z) for sid, q in self.remaining.items() if q > 0 and (not rigid_only or not self.sku_map[sid].quantity.is_elastic)]
        return min(vals) if vals else 0.0

    def _has_fwd_sup(self, x1: float, y0: float, y1: float, z0: float, z1: float, extra: Sequence[_BoxMeta]) -> bool:
        my, mz = 0.20 * (y1 - y0) - _TOL, 0.20 * (z1 - z0) - _TOL
        return any(abs(m.x0 - x1) <= 0.03 and (min(y1, m.y1) - max(y0, m.y0)) >= my and (min(z1, m.z1) - max(z0, m.z0)) >= mz for m in [self.metas[i] for i in self._query(x1 - 0.04, x1 + 0.04)] + list(extra))

    def try_commit_block(self, ems: EMS, block: CandidateBlock, *, strict_tipping: bool = False, exact_origin: bool = False, try_alt_y: bool = False) -> bool:
        """原子预检并提交候选块；任一箱体未通过实时硬约束则整块拒绝。

        加速核（`aicivs_core.CommitState`）存在且未禁用时走 Rust 逐位等价实现；
        缺失/异常一律回退纯 Python 路径，保证任何环境行为不变。
        """
        c = self.container
        if self.weight + block.total_weight > c.max_payload_kg + 1e-5 or any(self.remaining.get(sid, 0) < cnt for sid, cnt in block.sku_counts):
            return False
        primary_ok: Optional[bool] = None
        if self._accel_ready() and not (self.door_open_stability or self.door_seal_confine or self.has_bearing_limits or self.has_bulge or self.has_custom_forbidden):
            primary_ok = self._try_commit_block_accel(ems, block, strict_tipping=strict_tipping, exact_origin=exact_origin)
            if primary_ok is True:
                return True
        if primary_ok is not False and self._try_commit_block_py(ems, block, strict_tipping=strict_tipping, exact_origin=exact_origin):
            return True
        if not exact_origin and ems.dx - block.dx > 1e-4 and (strict_tipping or not block.tipping_safe or (self.door_seal_confine and self.has_door_skus)):
            if self._try_commit_block_py(ems, block, strict_tipping=strict_tipping, exact_origin=exact_origin, bx0_override=ems.x1 - block.dx):
                return True
        if (try_alt_y or len(self.sku_map) >= 12) and not exact_origin and ems.dy - block.dy > 1e-4 and (ems.z0 > 1e-3 or (ems.y0 > 1e-3 and ems.y1 < c.Ly - 1e-3)):
            blk_b_half = 0.0
            if self.has_bulge:
                for item in block.items:
                    gp_it = self.sku_map[item.sku_id].cargo_profile
                    if gp_it is not None:
                        blk_b_half = max(blk_b_half, max(0.0, float(gp_it.geometry_policy.bulge_xy_m)) * 0.5)
            alt_by0 = (ems.y1 - block.dy - blk_b_half) if ems.y0 <= (c.Ly - ems.y1) + 1e-4 else (ems.y0 + blk_b_half)
            if self._try_commit_block_py(ems, block, strict_tipping=strict_tipping, exact_origin=exact_origin, by0_override=alt_by0):
                return True
        return False

    def _accel_ready(self) -> bool:
        """惰性构建 Rust 提交状态镜像；不可用即返回 False（永不抛异常）。"""
        if self._accel_state is not None:
            return True
        if self._accel_backend is False:
            return False
        try:
            from backend.solver_v2.engine._accel import get_backend

            backend = get_backend()
            if backend is None or not hasattr(backend, "CommitState"):
                self._accel_backend = False
                return False
            self._accel_backend = backend
            self._accel_state = backend.CommitState(
                (float(self.container.Lx), float(self.container.Ly), float(self.eff_lz),
                 float(self.door_start), float(self.container.rear_zone_length_m),
                 bool(self.has_door_skus), bool(self.has_multistop)),
                [_pack_meta(m) for m in self.metas],
                [int(i) for i in self.stop_indices],
            )
            return True
        except Exception:  # noqa: BLE001 - 加速不可用属预期路径
            self._accel_backend = False
            self._accel_state = None
            return False

    def _try_commit_block_accel(self, ems: EMS, block: CandidateBlock, *, strict_tipping: bool,
                                exact_origin: bool) -> Optional[bool]:
        """Rust 校验 + Python 落盘；返回 None 表示未调用加速核（回退纯 Python）。"""
        c = self.container
        by0 = ems.y0 if (exact_origin or ems.y0 <= (c.Ly - ems.y1) + 1e-4) else (ems.y1 - block.dy)
        items = [_pack_sku_item(self.sku_map[item.sku_id], item) for item in block.items]
        try:
            ok, staged, load_deltas = self._accel_state.commit_block(
                items,
                (float(ems.x0), float(ems.y0), float(ems.z0), float(ems.y1)),
                float(by0), bool(strict_tipping),
            )
        except Exception:  # noqa: BLE001 - 未提交，可安全回退
            return None
        if not ok:
            return False
        bx0, bz0 = ems.x0, ems.z0
        blk_b_half = 0.0
        base_step = len(self.placements)
        self._accel_suppress = True
        try:
            for i, item in enumerate(block.items):
                x0, y0, z0, x1, y1, z1, layer_idx, top_load = staged[i]
                sku = self.sku_map[item.sku_id]
                stk = sku.stacking_policy
                hp = sku.cargo_profile.handling_policy if sku.cargo_profile else None
                self._add_meta(_BoxMeta(
                    x0, y0, z0, x1, y1, z1, sku.weight_kg, sku.sku_id,
                    bool(sku.cargo_class == CargoClass.FRAGILE or (hp and hp.fragile) or CargoClass.HEAVY in stk.forbidden_above_categories),
                    stk.allow_stacking_on_top,
                    stk.max_bearing_kg, stk.max_pressure_kg_m2, stk.max_stack_layers,
                    int(layer_idx), float(top_load),
                    hp.segregation_tag if hp else None,
                    tuple(hp.incompatible_tags) if hp else (),
                    float(hp.min_separation_m) if hp else 0.0,
                    sku.unload_stop, sku.cargo_class == CargoClass.HEAVY,
                    (), 0.0, stk.forbidden_above_categories, sku.cargo_class,
                ))
                step = base_step + i + 1
                self.placements.append(Placement(
                    f"v2_p{step}", f"{sku.sku_id}#{step}", sku.sku_id,
                    Point3D(round(x0, 5), round(y0, 5), round(z0, 5)),
                    item.orientation, sku.weight_kg, item.context, step,
                ))
        finally:
            self._accel_suppress = False
        for idx, delta in load_deltas:
            self.metas[idx].top_load += delta
        self.weight += block.total_weight
        for sid, cnt in block.sku_counts:
            self.remaining[sid] -= cnt; self.placed_counts[sid] = self.placed_counts.get(sid, 0) + cnt
        md = self.min_rem_dim()
        if blk_b_half > 1e-9:
            boxes = [
                EMS(
                    max(0.0, bx0 + s[0] - blk_b_half), max(0.0, by0 + s[1] - blk_b_half), bz0 + s[2],
                    min(c.Lx, bx0 + s[3] + blk_b_half), min(c.Ly, by0 + s[4] + blk_b_half), bz0 + s[5],
                )
                for s in block.sub_boxes
            ] if block.sub_boxes else [
                EMS(
                    max(0.0, bx0 - blk_b_half), max(0.0, by0 - blk_b_half), bz0,
                    min(c.Lx, bx0 + block.dx + blk_b_half), min(c.Ly, by0 + block.dy + blk_b_half), bz0 + block.dz,
                )
            ]
        else:
            boxes = [EMS(bx0 + s[0], by0 + s[1], bz0 + s[2], bx0 + s[3], by0 + s[4], bz0 + s[5]) for s in block.sub_boxes] if block.sub_boxes else [EMS(bx0, by0, bz0, bx0 + block.dx, by0 + block.dy, bz0 + block.dz)]
        for b in boxes: self.ems.place(b, min_dim=md)
        return True

    def _try_commit_block_py(self, ems: EMS, block: CandidateBlock, *, strict_tipping: bool = False, exact_origin: bool = False, bx0_override: Optional[float] = None, by0_override: Optional[float] = None) -> bool:
        """纯 Python 参考实现（逐位可复现，作为加速核的对照基线）。"""
        c = self.container
        blk_b_half = 0.0
        if self.has_bulge and not exact_origin:
            for item in block.items:
                gp_it = self.sku_map[item.sku_id].cargo_profile
                if gp_it is not None:
                    blk_b_half = max(blk_b_half, max(0.0, float(gp_it.geometry_policy.bulge_xy_m)) * 0.5)
        bx0 = float(bx0_override) if bx0_override is not None else (ems.x0 + blk_b_half)
        bz0 = ems.z0
        if by0_override is not None:
            by0 = float(by0_override)
        elif exact_origin:
            by0 = ems.y0
        elif ems.y0 <= (c.Ly - ems.y1) + 1e-4:
            by0 = ems.y0 + blk_b_half
        else:
            by0 = ems.y1 - block.dy - blk_b_half
        staged_m: List[_BoxMeta] = []; staged_p: List[Placement] = []
        load_d: Dict[int, float] = {}; st_d: Dict[int, float] = {}; base_step = len(self.placements)

        for i, item in enumerate(block.items):
            sku, ori = self.sku_map[item.sku_id], item.orientation
            x0, y0, z0 = bx0 + item.local_x, by0 + item.local_y, bz0 + item.local_z
            x1, y1, z1 = x0 + ori.dx, y0 + ori.dy, z0 + ori.dz
            gp = sku.cargo_profile.geometry_policy if sku.cargo_profile else None
            b_half = max(0.0, float(gp.bulge_xy_m)) * 0.5 if gp is not None else 0.0
            if x0 - b_half < -_TOL or y0 - b_half < -_TOL or z0 < -_TOL or x1 + b_half > c.Lx + _TOL or y1 + b_half > c.Ly + _TOL or z1 > self.eff_lz + _TOL: return False
            op, stk = sku.orientation_policy, sku.stacking_policy
            if (op.allow_upright and not op.allow_flat and not op.allow_side and not ori.is_upright) or (z0 > 1e-3 and (stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY)): return False
            zp = sku.cargo_profile.zone_policy if sku.cargo_profile else None
            if zp and ((ZoneType.DOOR in zp.forbidden and x1 > self.door_start + _TOL) or (ZoneType.REAR in zp.forbidden and x0 <= c.rear_zone_length_m + _TOL)): return False
            if self.has_door_skus and x1 > self.door_start + _TOL and sku.target_zone != ZoneType.DOOR and PackingRole.DOOR_SEAL not in sku.packing_roles and (zp is None or (ZoneType.DOOR not in zp.allowed and ZoneType.DOOR not in zp.preferred)): return False
            if self.door_seal_confine and self.has_door_skus and (sku.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in sku.packing_roles) and x0 < self.door_band_start - _TOL: return False
            if self.has_rear_rigid and (sku.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in sku.packing_roles) and x0 < c.rear_zone_length_m - _TOL:
                if any(self.remaining.get(rsid, 0) > 0 for rsid, rs in self.sku_map.items() if rs.target_zone == ZoneType.REAR and not rs.quantity.is_elastic):
                    return False
            hp = sku.cargo_profile.handling_policy if sku.cargo_profile else None
            if hp and hp.max_manual_lift_z_m is not None and z0 > hp.max_manual_lift_z_m + _TOL: return False
            is_frag_sku = bool(sku.cargo_class == CargoClass.FRAGILE or (hp and hp.fragile) or CargoClass.HEAVY in stk.forbidden_above_categories)
            seg, inc, msep = (hp.segregation_tag, hp.incompatible_tags, hp.min_separation_m) if hp else (None, (), 0.0)
            s_c = int(sku.unload_stop) if sku.unload_stop is not None else None
            if self.has_multistop and s_c is not None and (any(not _lifo_ok(x0, y0, z0, x1, y1, z1, s_c, self.metas[idx]) for idx in self.stop_indices) or any(not _lifo_ok(x0, y0, z0, x1, y1, z1, s_c, sm) for sm in staged_m)): return False

            sup_area, same_bl, supporters, area = 0.0, 0, [], max(ori.dx * ori.dy, 1e-9)

            def _chk(m: _BoxMeta, is_st: bool, ref: int) -> bool:
                nonlocal sup_area, same_bl
                if x0 < m.x1 - _TOL and x1 > m.x0 + _TOL and y0 < m.y1 - _TOL and y1 > m.y0 + _TOL and z0 < m.z1 - _TOL and z1 > m.z0 + _TOL: return False
                b_gap = b_half + m.bulge_half
                if b_gap > 1e-9 and min(z1, m.z1) - max(z0, m.z0) > _Z_TOL:
                    if x0 < m.x1 + b_gap - _TOL and x1 > m.x0 - b_gap + _TOL and y0 < m.y1 + b_gap - _TOL and y1 > m.y0 - b_gap + _TOL:
                        return False
                if (seg and seg in m.incompat) or (m.seg_tag and m.seg_tag in inc):
                    gx, gy, gz = max(0.0, m.x0 - x1, x0 - m.x1), max(0.0, m.y0 - y1, y0 - m.y1), max(0.0, m.z0 - z1, z0 - m.z1)
                    if math.sqrt(gx * gx + gy * gy + gz * gz) < max(msep, m.min_sep) - _TOL: return False
                if z0 > 1e-3 and abs(z0 - m.z1) <= _Z_TOL:
                    ox, oy = min(x1, m.x1) - max(x0, m.x0), min(y1, m.y1) - max(y0, m.y0)
                    if ox > 1e-4 and oy > 1e-4:
                        if not m.allow_top or (m.forbid_above and sku.cargo_class in m.forbid_above) or (m.is_fragile and (sku.cargo_class == CargoClass.HEAVY or sku.weight_kg > m.weight * 1.4)): return False
                        if sku.weight_kg >= 12.0 and m.weight > 1e-6 and sku.weight_kg > m.weight * 1.4: return False
                        sup_area += ox * oy
                        if m.sku_id == sku.sku_id: same_bl = max(same_bl, m.layer_idx)
                        supporters.append((is_st, ref, ox * oy, m))
                if m.z0 > 1e-3 and abs(m.z0 - z1) <= 0.0205 and min(x1, m.x1) - max(x0, m.x0) > 1e-4 and min(y1, m.y1) - max(y0, m.y0) > 1e-4:
                    if (not stk.allow_stacking_on_top) or (stk.forbidden_above_categories and m.cargo_class in stk.forbidden_above_categories) or (is_frag_sku and (m.is_heavy or m.weight > sku.weight_kg * 1.4)) or (m.weight >= 12.0 and sku.weight_kg > 1e-6 and m.weight > sku.weight_kg * 1.4): return False
                return True

            pad = max(max(msep, 0.05) if (seg or inc) else 0.0, b_half * 2.0)
            if any(not _chk(self.metas[idx], False, idx) for idx in self._query(x0, x1, pad=pad)) or any(not _chk(sm, True, s_idx) for s_idx, sm in enumerate(staged_m)): return False

            layer_idx = 1
            node_sup_edges: List[Tuple[int, float]] = []
            if z0 > 1e-3:
                if sup_area / area < max(0.70, float(stk.min_support_ratio)) - 1e-4: return False
                layer_idx = same_bl + 1
                if stk.max_stack_layers is not None and layer_idx > stk.max_stack_layers: return False
                # 多层向下递归传力（对齐 IndependentGlobalValidator Load Propagation DAG）
                prop_stack: List[Tuple[bool, int, float]] = []
                for is_st, ref, ov, _m in supporters:
                    frac = ov / area
                    if frac <= 1e-9:
                        continue
                    node_sup_edges.append((base_step + ref if is_st else ref, frac))
                    prop_stack.append((is_st, ref, sku.weight_kg * frac))
                while prop_stack:
                    cur_is_st, cur_ref, cur_w = prop_stack.pop()
                    if cur_w <= 1e-9:
                        continue
                    cur_m = staged_m[cur_ref] if cur_is_st else self.metas[cur_ref]
                    tgt = st_d if cur_is_st else load_d
                    new_load = cur_m.top_load + tgt.get(cur_ref, 0.0) + cur_w
                    if (cur_m.max_bearing is not None and new_load > cur_m.max_bearing + 1e-4) or (
                        cur_m.max_pressure is not None
                        and new_load / max((cur_m.x1 - cur_m.x0) * (cur_m.y1 - cur_m.y0), 1e-6) > cur_m.max_pressure + 1e-4
                    ):
                        return False
                    tgt[cur_ref] = tgt.get(cur_ref, 0.0) + cur_w
                    for parent_idx, p_frac in cur_m.sup_edges:
                        if parent_idx >= base_step:
                            prop_stack.append((True, parent_idx - base_step, cur_w * p_frac))
                        else:
                            prop_stack.append((False, parent_idx, cur_w * p_frac))

            staged_m.append(_BoxMeta(x0, y0, z0, x1, y1, z1, sku.weight_kg, sku.sku_id, is_frag_sku, stk.allow_stacking_on_top, stk.max_bearing_kg, stk.max_pressure_kg_m2, stk.max_stack_layers, layer_idx, 0.0, seg, inc, msep, s_c, sku.cargo_class == CargoClass.HEAVY, tuple(node_sup_edges), b_half, stk.forbidden_above_categories, sku.cargo_class))
            step = base_step + i + 1
            staged_p.append(Placement(f"v2_p{step}", f"{sku.sku_id}#{step}", sku.sku_id, Point3D(round(x0, 5), round(y0, 5), round(z0, 5)), ori, sku.weight_kg, item.context, step))

        if strict_tipping and any(((self.door_open_stability or m.x1 < c.Lx - 0.04 - _TOL)) and 2.0 * (m.x1 - m.x0) < 1.5 * (m.z1 - m.z0) - _TOL and not self._has_fwd_sup(m.x1, m.y0, m.y1, m.z0, m.z1, staged_m) for m in staged_m):
            return False

        for ref, d in load_d.items(): self.metas[ref].top_load += d
        for ref, d in st_d.items(): staged_m[ref].top_load += d
        for m in staged_m: self._add_meta(m)
        self.placements.extend(staged_p); self.weight += block.total_weight
        for sid, cnt in block.sku_counts:
            self.remaining[sid] -= cnt; self.placed_counts[sid] = self.placed_counts.get(sid, 0) + cnt
        md = self.min_rem_dim()
        if blk_b_half > 1e-9:
            boxes = [
                EMS(
                    max(0.0, bx0 + s[0] - blk_b_half), max(0.0, by0 + s[1] - blk_b_half), bz0 + s[2],
                    min(c.Lx, bx0 + s[3] + blk_b_half), min(c.Ly, by0 + s[4] + blk_b_half), bz0 + s[5],
                )
                for s in block.sub_boxes
            ] if block.sub_boxes else [
                EMS(
                    max(0.0, bx0 - blk_b_half), max(0.0, by0 - blk_b_half), bz0,
                    min(c.Lx, bx0 + block.dx + blk_b_half), min(c.Ly, by0 + block.dy + blk_b_half), bz0 + block.dz,
                )
            ]
        else:
            boxes = [EMS(bx0 + s[0], by0 + s[1], bz0 + s[2], bx0 + s[3], by0 + s[4], bz0 + s[5]) for s in block.sub_boxes] if block.sub_boxes else [EMS(bx0, by0, bz0, bx0 + block.dx, by0 + block.dy, bz0 + block.dz)]
        for b in boxes: self.ems.place(b, min_dim=md)
        return True

_PlacementState = PlacementState


def _emit_progress(cb: Optional[Callable[[Dict[str, Any]], None]], event: Dict[str, Any]) -> None:
    """安全触发实时推演进度回调，绝不影响求解主流程。"""
    if cb is None:
        return
    try:
        cb(event)
    except Exception:
        pass


def _apply_block_policy(policy_fn, state, ems, blocks):
    """策略先验钩子：按策略 logit 重排候选块（默认关闭，不改变既有行为）。"""
    if policy_fn is None or not blocks: return blocks
    try:
        logits = policy_fn(state, ems, blocks)
        order = sorted(range(len(blocks)), key=lambda i: (-float(logits[i]), i))
        return [blocks[i] for i in order]
    except Exception:
        return blocks


def _invalidate_affected_dead_ems(
    dead_ems: set,
    revive_counts: Dict[EMS, int],
    live_spaces: Sequence[EMS],
    new_pls: Sequence[Placement],
    max_revives: int = 2,
) -> None:
    """新块落位后，定向失效获得新底面支撑或前方防倾覆阻挡的 dead_ems，避免中高层空腔被永久拉黑。"""
    if not dead_ems or not new_pls:
        return
    live_set = set(live_spaces) if len(dead_ems) > 32 else None
    nx0 = min(p.min_x for p in new_pls)
    ny0 = min(p.min_y for p in new_pls)
    nz0 = min(p.min_z for p in new_pls)
    nx1 = max(p.max_x for p in new_pls)
    ny1 = max(p.max_y for p in new_pls)
    nz1 = max(p.max_z for p in new_pls)
    to_drop: List[EMS] = []
    for d in dead_ems:
        if live_set is not None and d not in live_set:
            to_drop.append(d)
            continue
        if revive_counts.get(d, 0) >= max_revives:
            continue
        sup_touch = (
            d.z0 > 1e-3
            and nz0 <= d.z0 <= nz1 + 0.02
            and d.x0 < nx1 + 1e-3 and d.x1 > nx0 - 1e-3
            and d.y0 < ny1 + 1e-3 and d.y1 > ny0 - 1e-3
        )
        fwd_touch = (
            d.x0 < nx0 + 0.04 and d.x1 >= nx0 - 0.04
            and d.y0 < ny1 + 1e-3 and d.y1 > ny0 - 1e-3
            and d.z0 < nz1 + 1e-3 and d.z1 > nz0 - 1e-3
        )
        if sup_touch or fwd_touch:
            to_drop.append(d)
            revive_counts[d] = revive_counts.get(d, 0) + 1
    for d in to_drop:
        dead_ems.discard(d)


def greedy_rollout(
    state: PlacementState, *, ems_strategy: str, rank_mode: str, strict_tipping: bool,
    max_steps: int = 180, hard_deadline: Optional[float] = None,
    max_ems_try: int = 8, max_blocks: int = 14, enable_composite: bool = True,
    block_generator_fn: Optional[Callable[..., List[CandidateBlock]]] = None,
    exec_budget: Optional[ExecutionBudget] = None,
    block_policy_fn: Optional[Callable[..., List[float]]] = None,
) -> PlacementState:
    """确定性贪心 rollout：固定最大步数主导，硬性先刚性后弹性（清零弹性倒挂）。"""
    gen_fn = block_generator_fn or gen_blocks
    dead_ems, revive_counts, elastic_unlocked = set(), {}, not state.has_rigid_remaining()
    for _ in range(max_steps):
        if exec_budget is not None and exec_budget.exhausted: break
        if hard_deadline is not None and time.perf_counter() >= hard_deadline: break
        allow_el = elastic_unlocked or (not state.has_rigid_remaining())
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); revive_counts.clear(); continue
            break
        placed, tried = False, 0
        for ems in state.ems.candidates(k=len(state.ems), min_dim=md, strategy=ems_strategy):
            if ems in dead_ems: continue
            if exec_budget is not None and exec_budget.exhausted: break
            tried += 1
            blocks = _apply_block_policy(block_policy_fn, state, ems, gen_fn(state.remaining, ems, state.container, state.placements, sku_map=state.sku_map, max_blocks=max_blocks, used_weight=state.weight, rank_mode=rank_mode, enable_composite=enable_composite, allow_elastic=allow_el, placed_counts=state.placed_counts, strict_tipping=strict_tipping, door_open_stability=state.door_open_stability, min_composite_fill=0.80))
            for blk in blocks:
                if exec_budget is not None and not exec_budget.consume(1):
                    return state
                before_n = len(state.placements)
                if state.try_commit_block(ems, blk, strict_tipping=strict_tipping):
                    _invalidate_affected_dead_ems(dead_ems, revive_counts, state.ems.spaces, state.placements[before_n:])
                    placed = True; break
            if placed: break
            dead_ems.add(ems)
            if tried >= max_ems_try * 4: break
        if not placed:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); revive_counts.clear(); continue
            break
    return state


def solve_v2_construct(
    container: ContainerSpec, cargo_skus: Sequence[CargoSKU], *,
    budget_s: float = 5.0, seed: int = 42, options: Optional[Dict] = None,
) -> List[Placement]:
    """通用 3D 装柜 v2 主入口：多策略贪心 + R4 地板优先分解 + R2 迭代加宽束搜索 + LNS。"""
    from backend.solver_v2.engine.floor_first import run_floor_first_candidates
    from backend.solver_v2.engine.id_beam import run_id_beam_search
    from backend.solver_v2.engine.lns import improve_with_lns, rebuild_state_from_placements
    from backend.solver_v2.engine.tail_stability import apply_tail_step_down
    from backend.solver_v2.engine.wall_section import build_wall_section_candidates

    opts = dict(options) if options else {}
    exec_budget: Optional[ExecutionBudget] = opts.get("exec_budget")
    gen_fn = opts.get("block_generator_fn") or gen_blocks
    score_fn = opts.get("state_scorer_fn") or score_state
    lns_extra_ops = tuple(opts.get("lns_extra_ops") or ())
    value_pruner_fn = opts.get("value_pruner_fn")
    trajectory_recorder = opts.get("trajectory_recorder")
    progress_cb = opts.get("progress_callback")
    policy_fn = opts.get("block_policy_fn")

    _emit_progress(progress_cb, {"type": "reset", "trial": 0, "placed": 0})
    t_start = time.perf_counter()
    hard_deadline = t_start + max(0.05, float(budget_s))
    if exec_budget is not None and exec_budget.deterministic:
        # 离线确定性模式：挂钟仅作 10× 防死锁保险，评测结果完全由步数主导
        hard_deadline = exec_budget.hard_deadline
        beam_deadline = hard_deadline
    else:
        if exec_budget is not None and exec_budget.wall_timeout_s > 0:
            hard_deadline = min(hard_deadline, exec_budget.hard_deadline)
        # 在线生产模式：为 LNS 与实底支撑补填预留至少 35% 挂钟预算，避免束搜索吃光时间
        beam_deadline = min(hard_deadline, t_start + max(0.25, float(budget_s) * 0.65))
    rng, sku_list = random.Random(int(seed)), list(cargo_skus)
    if any(getattr(getattr(getattr(s, "cargo_profile", None), "placement_policy", None), "kit_group_id", None) for s in sku_list):
        from backend.solver_v2.planning.allocation import align_kit_manifest
        sku_list, _, _ = align_kit_manifest(sku_list)
    sku_map = {s.sku_id: s for s in sku_list}
    init_rem = {s.sku_id: int(s.quantity.required) for s in sku_list if s.quantity.required > 0}
    if not init_rem: return []
    dos = bool(opts.get("door_open_stability", False))
    dsc = bool(opts.get("door_seal_confine", False))
    route: RoutePlan = opts.get("route_plan") or route_solver_config(
        container, sku_list, budget_s=budget_s, door_open_stability=dos, door_seal_confine=dsc,
    )
    dos = bool(dos or getattr(route, "door_open_stability", False))
    dsc = bool(dsc or getattr(route, "door_seal_confine", False))
    eff_rollout_steps = max(int(route.rollout_max_steps), min(600, max(180, sum(init_rem.values()) // 3)))
    weights, candidates, wall_states = route.weights, [], set()
    if opts.get("enable_wall_section", True) and (exec_budget is None or not exec_budget.exhausted):
        wall_deadline = hard_deadline if (exec_budget is not None and exec_budget.deterministic) else min(beam_deadline, t_start + max(0.30, float(budget_s) * 0.22))
        for ws_st in build_wall_section_candidates(container, sku_map, init_rem, door_open_stability=dos, door_seal_confine=dsc, hard_deadline=wall_deadline, exec_budget=exec_budget):
            wall_states.add(id(ws_st))
            candidates.append((score_fn(container, ws_st.placements, ws_st.remaining, sku_map, ws_st.ems, weights), rng.random(), ws_st))
    strategies = (
        (route.primary_ems_strategy, "wall", True, 8, 14, route.enable_composite),
        ("xzy", "wall", True, 10, 16, True),
        ("xzy", "wall", True, 10, 16, False),
        ("xzy", "volume", True, 8, 14, route.enable_composite),
        ("dbl", "wall", True, 8, 14, route.enable_composite),
        ("dbl", "wall", True, 10, 16, False),
    )
    for strat, rmode, s_tip, k_ems, k_blk, use_comp in strategies:
        if exec_budget is not None and exec_budget.exhausted: break
        st = PlacementState(container, sku_map, init_rem, door_open_stability=dos, door_seal_confine=dsc)
        greedy_rollout(st, ems_strategy=strat, rank_mode=rmode, strict_tipping=s_tip, max_steps=eff_rollout_steps, hard_deadline=hard_deadline, max_ems_try=k_ems, max_blocks=k_blk, enable_composite=use_comp, block_generator_fn=gen_fn, exec_budget=exec_budget, block_policy_fn=policy_fn)
        candidates.append((score_fn(container, st.placements, st.remaining, sku_map, st.ems, weights), rng.random(), st))
    if getattr(route, "enable_floor_first", True) and (exec_budget is None or not exec_budget.exhausted):
        for ff_st in run_floor_first_candidates(container, sku_map, init_rem, rollout_max_steps=eff_rollout_steps, hard_deadline=hard_deadline):
            candidates.append((score_fn(container, ff_st.placements, ff_st.remaining, sku_map, ff_st.ems, weights), rng.random(), ff_st))
    candidates = run_id_beam_search(container, sku_map, init_rem, route, seed=int(seed), hard_deadline=beam_deadline, initial_candidates=candidates, block_generator_fn=gen_fn, state_scorer_fn=score_fn, value_pruner_fn=value_pruner_fn, trajectory_recorder=trajectory_recorder, exec_budget=exec_budget, block_policy_fn=policy_fn)
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    # 惰性验证：避免对全部 12 个大单候选重复跑昂贵全量验证，优先找最高分合法解 + 最高体积合法解
    valid_cands: List[PlacementState] = []
    for _, _, st in candidates[:12]:
        if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid:
            valid_cands.append(st)
            break
    if valid_cands:
        top_vol = sum(p.volume for p in valid_cands[0].placements)
        vol_ranked = sorted(
            (st for _, _, st in candidates[:12] if st is not valid_cands[0] and sum(p.volume for p in st.placements) > top_vol + 1e-4),
            key=lambda s: sum(p.volume for p in s.placements),
            reverse=True,
        )
        for st in vol_ranked:
            if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid:
                valid_cands.append(st)
                break
        if id(valid_cands[0]) not in wall_states and wall_states:
            for _, _, st in candidates[:12]:
                if id(st) in wall_states and st not in valid_cands and sum(p.volume for p in st.placements) >= top_vol * 0.90:
                    if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid:
                        valid_cands.append(st)
                        break
    if not valid_cands:
        for _, _, st in candidates[12:]:
            if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid:
                valid_cands.append(st)
                break
    if not valid_cands:
        st_safe = PlacementState(container, sku_map, init_rem, door_open_stability=dos, door_seal_confine=dsc)
        st_safe.door_start = max(0.0, float(container.Lx) - float(container.door_zone_length_m))
        greedy_rollout(st_safe, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=eff_rollout_steps, hard_deadline=hard_deadline, max_ems_try=8, max_blocks=12, enable_composite=False, block_generator_fn=gen_fn, exec_budget=None, block_policy_fn=policy_fn)
        if not validate_plan_hard_constraints(container, st_safe.placements, sku_list).is_valid: return []
        valid_cands = [st_safe]
    best_pls = valid_cands[0].placements
    _emit_progress(progress_cb, {"type": "snapshot", "trial": 0, "placements": list(best_pls)})
    if opts.get("enable_lns", True) and route.lns_iters > 0 and (exec_budget is None or not exec_budget.exhausted):
        best_pls = improve_with_lns(container, sku_list, valid_cands[0].placements, seed=int(seed), max_iters=route.lns_iters, hard_deadline=hard_deadline, weights=weights, strict_tipping=True, enable_gap_fill=route.enable_gap_fill, block_generator_fn=gen_fn, state_scorer_fn=score_fn, lns_extra_ops=lns_extra_ops, exec_budget=exec_budget, door_open_stability=dos, door_seal_confine=dsc)
        alt_cands = valid_cands[1:] if (exec_budget is not None or float(budget_s) > 2.8) else ()
        for alt in alt_cands:
            if exec_budget is not None and exec_budget.exhausted: break
            if time.perf_counter() >= hard_deadline: break
            alt_pls = improve_with_lns(container, sku_list, alt.placements, seed=int(seed) + 7, max_iters=max(4, route.lns_iters // 2), hard_deadline=hard_deadline, weights=weights, strict_tipping=True, enable_gap_fill=route.enable_gap_fill, block_generator_fn=gen_fn, state_scorer_fn=score_fn, lns_extra_ops=lns_extra_ops, exec_budget=exec_budget, door_open_stability=dos, door_seal_confine=dsc)
            s_best, s_alt = rebuild_state_from_placements(container, sku_map, init_rem, best_pls, door_open_stability=dos, door_seal_confine=dsc), rebuild_state_from_placements(container, sku_map, init_rem, alt_pls, door_open_stability=dos, door_seal_confine=dsc)
            if score_fn(container, s_alt.placements, s_alt.remaining, sku_map, s_alt.ems, weights) > score_fn(container, s_best.placements, s_best.remaining, sku_map, s_best.ems, weights) + 1e-5 and validate_plan_hard_constraints(container, alt_pls, sku_list).is_valid: best_pls = alt_pls
        _emit_progress(progress_cb, {"type": "snapshot", "trial": 0, "placements": list(best_pls)})
    if opts.get("enable_tail_step_down", True) and best_pls:
        best_pls, _tail_rep, _stepped = apply_tail_step_down(container, sku_list, best_pls, door_open_stability=dos, door_seal_confine=dsc)
        if _stepped:
            _emit_progress(progress_cb, {"type": "snapshot", "trial": 0, "placements": list(best_pls)})
    return best_pls
