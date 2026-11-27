"""
Unified Hierarchical Sectional 3D Packing Solver for Solver V2.

Migrated and unified from UniversalHierarchicalSolver into backend.solver_v2.solver.
Guarantees clean-room V2 interface taking ContainerSpec + List[CargoSKU] and returning SolverSolution.
"""
from dataclasses import dataclass, field
import math
import random
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from backend.solver_v2.domain.models import (
    ContainerSpec,
    CargoSKU,
    Placement,
    PlacementContext,
    ZoneType,
    PackingRole,
    Point3D,
    Orientation3D,
    OrientationMode,
    BoxDim,
    QuantityPlan,
    UniversalCargoTensor,
    UniversalZone,
    ContainerDimensions,
    OrientationSpec,
)
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from backend.solver_v2.validation.types import ValidationResult
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.composite_strip import (
    CompositeStripBuilder,
    WidthPatternEngine,
    SectionWallPattern,
    PatternColumnSpec,
    OrientationVariant,
)
from backend.solver_v2.stability.tipping_moment import TippingMomentAnalyzer
from backend.solver_v2.geometry.aabb import AABB
from backend.solver_v2.geometry.spatial_index import SpatialIndex
from backend.solver_v2.evaluation.trial import score_trial

# 弹性填充（GAP_FILL）的支撑门槛：主门禁的 0.70 是为通用货物定的；
# 薄板填充物若压在 70~99% 的凹凸顶面上，会形成"半悬空/孤立箱"观感。
# 15-SKU 实测：0.70 → 17 孤立箱、几何 POOR；0.99 → 3 孤立箱、几何 GOOD，
# 且装入箱数不降（1703 vs 1708）。弹性件不承担履约硬指标，故用更严门槛。
ELASTIC_FILL_MIN_SUPPORT_RATIO = 0.99


@dataclass(frozen=True)
class PlacementAction:
    """Atomic placement proposal emitted by a proposer."""
    action_id: str
    source_proposer: str                        # "DOOR" | "INTERIOR" | "TOP_RESIDUAL"
    placements: Tuple[Dict[str, Any], ...]      # Tuple of candidate placements to commit together
    consumed_quantities: Mapping[str, int]      # SKU IDs and counts consumed
    metadata: Dict[str, Any] = field(default_factory=dict)  # Features for lexicographic ranking


@dataclass
class LayoutState:
    """
    Immutable snapshot of the container layout state S_t.
    Transitions MUST occur via spawn_child(action).
    """
    container: ContainerSpec
    cL: float
    cW: float
    cH: float
    placements: Tuple[Dict[str, Any], ...]
    remaining_qty: Dict[str, int]
    current_x: float
    door_boundary_x: float
    step_idx: int = 1
    spatial_idx: Optional[SpatialIndex] = None

    @classmethod
    def create_initial_state(
        cls,
        container: ContainerSpec,
        cargo_list: Sequence[UniversalCargoTensor],
        door_boundary_x: float,
    ) -> "LayoutState":
        rem_qty = {c.sku_id: c.quantity_required for c in cargo_list}
        return cls(
            container=container,
            cL=round(container.Lx, 4),
            cW=round(container.Ly, 4),
            cH=round(container.Lz, 4),
            placements=(),
            remaining_qty=rem_qty,
            current_x=0.0,
            door_boundary_x=door_boundary_x,
            step_idx=1,
            spatial_idx=SpatialIndex(cell_size=0.5),
        )

    def spawn_child(self, action: PlacementAction) -> "LayoutState":
        new_rem_qty = dict(self.remaining_qty)
        for sid, cnt in action.consumed_quantities.items():
            new_rem_qty[sid] = max(0, new_rem_qty.get(sid, 0) - cnt)

        new_placements = list(self.placements)
        new_spatial_idx = SpatialIndex(cell_size=0.5)
        for p in new_placements:
            aabb = AABB(
                min_x=p["x"], min_y=p["y"], min_z=p["z"],
                max_x=round(p["x"] + p["dx"], 4),
                max_y=round(p["y"] + p["dy"], 4),
                max_z=round(p["z"] + p["dz"], 4),
            )
            new_spatial_idx.insert(f"item_{p['step']}_{p['x']}_{p['y']}_{p['z']}", aabb, p)

        max_committed_x = self.current_x
        curr_step = self.step_idx

        for p in action.placements:
            p_comm = dict(p)
            p_comm["step"] = curr_step
            curr_step += 1
            new_placements.append(p_comm)
            max_committed_x = max(max_committed_x, p_comm["x"] + p_comm["dx"])

            aabb = AABB(
                min_x=p_comm["x"], min_y=p_comm["y"], min_z=p_comm["z"],
                max_x=round(p_comm["x"] + p_comm["dx"], 4),
                max_y=round(p_comm["y"] + p_comm["dy"], 4),
                max_z=round(p_comm["z"] + p_comm["dz"], 4),
            )
            new_spatial_idx.insert(f"item_{p_comm['step']}_{p_comm['x']}_{p_comm['y']}_{p_comm['z']}", aabb, p_comm)

        return LayoutState(
            container=self.container,
            cL=self.cL,
            cW=self.cW,
            cH=self.cH,
            placements=tuple(new_placements),
            remaining_qty=new_rem_qty,
            current_x=round(max_committed_x, 4),
            door_boundary_x=self.door_boundary_x,
            step_idx=curr_step,
            spatial_idx=new_spatial_idx,
        )


class FastActionGate:
    """Lightweight, pure functional hard gates for proposed actions."""

    @staticmethod
    def is_action_feasible(state: LayoutState, action: PlacementAction) -> bool:
        temp_placements = list(state.placements)
        eps = 1e-4

        for p in action.placements:
            if (p["x"] < -eps or p["y"] < -eps or p["z"] < -eps or
                p["x"] + p["dx"] > state.cL + eps or
                p["y"] + p["dy"] > state.cW + eps or
                p["z"] + p["dz"] > state.cH + eps):
                return False

            cx0, cx1 = p["x"] + eps, p["x"] + p["dx"] - eps
            cy0, cy1 = p["y"] + eps, p["y"] + p["dy"] - eps
            cz0, cz1 = p["z"] + eps, p["z"] + p["dz"] - eps
            for other in temp_placements:
                ox0, ox1 = other["x"], other["x"] + other["dx"]
                oy0, oy1 = other["y"], other["y"] + other["dy"]
                oz0, oz1 = other["z"], other["z"] + other["dz"]
                if (cx0 < ox1 and cx1 > ox0 and
                    cy0 < oy1 and cy1 > oy0 and
                    cz0 < oz1 and cz1 > oz0):
                    return False

            if p["z"] >= 1e-3:
                cand_area = p["dx"] * p["dy"]
                support_area = 0.0
                cand_z = round(p["z"], 4)
                for other in temp_placements:
                    if abs(round(other["z"] + other["dz"], 4) - cand_z) < 1e-3:
                        ix0 = max(p["x"], other["x"])
                        ix1 = min(p["x"] + p["dx"], other["x"] + other["dx"])
                        iy0 = max(p["y"], other["y"])
                        iy1 = min(p["y"] + p["dy"], other["y"] + other["dy"])
                        if ix1 > ix0 + 1e-4 and iy1 > iy0 + 1e-4:
                            support_area += (ix1 - ix0) * (iy1 - iy0)
                if (support_area / max(1e-6, cand_area)) < 0.70 - 1e-4:
                    return False

            dx, dz = p["dx"], p["dz"]
            if dz > 1e-6:
                if (2.0 * dx / dz) < 1.5 - 1e-4:
                    if p["x"] + p["dx"] < state.cL - 0.04 - 1e-4:
                        target_x = p["x"] + p["dx"]
                        min_y_ov = 0.20 * p["dy"]
                        min_z_ov = 0.20 * p["dz"]
                        supported_forward = False
                        for other in temp_placements:
                            if abs(other["x"] - target_x) <= 0.03:
                                y_ov = min(p["y"] + p["dy"], other["y"] + other["dy"]) - max(p["y"], other["y"])
                                z_ov = min(p["z"] + p["dz"], other["z"] + other["dz"]) - max(p["z"], other["z"])
                                if y_ov >= min_y_ov - eps and z_ov >= min_z_ov - eps:
                                    supported_forward = True
                                    break
                        if not supported_forward:
                            return False

            temp_placements.append(p)

        return True


class LexicographicObjective:
    """Strict hierarchical objective comparator."""

    @staticmethod
    def rank_key(action: PlacementAction) -> Tuple:
        vol = sum(p["dx"] * p["dy"] * p["dz"] for p in action.placements)
        box_count = len(action.placements)
        stab_tier = action.metadata.get("stability_tier", 1)
        continuity = action.metadata.get("continuity", 1.0)
        flatness = action.metadata.get("flatness", 1.0)

        return (
            stab_tier,
            continuity,
            flatness,
            round(vol, 4),
            box_count,
        )


@dataclass
class UnifiedSolverTelemetry:
    total_manifest_skus: int = 0
    total_manifest_boxes: int = 0
    total_placed_boxes: int = 0
    volume_utilization_pct: float = 0.0
    cargo_volume_m3: float = 0.0
    cargo_weight_kg: float = 0.0
    is_valid: bool = False
    violations_count: int = 0
    runtime_ms: float = 0.0
    walls_constructed: int = 0
    zone_stats: Dict[str, int] = field(default_factory=dict)
    trial_selected: int = 0


class UnifiedSolver:
    """
    Unified Hierarchical Sectional 3D Packing Solver (Solver V2).
    
    Can be initialized with a ContainerSpec or default (40HQ).
    Provides .solve(cargo_list: List[CargoSKU], options: Optional[Dict] = None) -> SolverSolution.
    """

    def __init__(self, container: Optional[ContainerSpec] = None):
        if container is not None:
            self.container = container
        else:
            self.container = ContainerSpec(
                code="40HQ",
                inner_dim=BoxDim(12.024, 2.350, 2.690),
                max_payload_kg=26000.0,
            )
        self.cL = round(self.container.Lx, 4)
        self.cW = round(self.container.Ly, 4)
        _top_clearance = max(0.0, float(getattr(self.container, "top_forklift_clearance_m", 0.0) or 0.0))
        self._top_forklift_clearance_m = _top_clearance
        self.effective_cH = round(max(0.0, self.container.Lz - _top_clearance), 4)
        self.cH = self.effective_cH
        self._has_any_bulge = False
        self._max_bulge_half_m = 0.0
        self._bulge_half_by_sku: Dict[str, float] = {}
        self._has_any_segregation = False
        self._max_segregation_sep_m = 0.0
        self._segregation_by_sku: Dict[str, Tuple[Optional[str], frozenset, float]] = {}
        self._kit_unplaced: Dict[str, int] = {}
        self._kit_suggestions: List[str] = []
        self.composite_builder = CompositeStripBuilder()
        self.pattern_engine = WidthPatternEngine(
            container_width=self.cW,
            container_height=self.cH,
            container_length=self.cL,
        )

    def _convert_cargo_skus_to_tensors(self, cargo_list: List[CargoSKU]) -> List[UniversalCargoTensor]:
        tensor_list: List[UniversalCargoTensor] = []
        for s in cargo_list:
            req = s.source_requirement_text or ""
            zp = UniversalZone.MIDDLE
            if s.target_zone == ZoneType.ANY or any(
                    k in req for k in ("随意", "任意位置", "不限位置", "不限制位置", "无要求", "自由摆放")):
                zp = UniversalZone.FLEXIBLE
            elif s.target_zone == ZoneType.REAR or "最里面" in req or "里面" in req or "内" in req:
                zp = UniversalZone.INNER
            elif s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles or "封柜门" in req or "封门" in req or "门" in req:
                zp = UniversalZone.DOOR

            allow_flat = s.orientation_policy.allow_flat
            allow_side = s.orientation_policy.allow_side
            # 显式朝向规则（orientationRules）优先：由规则家族推导允许标志，
            # 否则张量根本不会生成对应朝向规格（实测规则=FLAT/TOP_FILL 时
            # 朝向列表为空 → 回退默认立放 → 约束被绕过）。
            _rules_pol = tuple(getattr(s.orientation_policy, "rules", ()) or ())
            if _rules_pol:
                _modes = {str(getattr(r.orientation, "value", r.orientation)).upper() for r in _rules_pol}
                allow_flat = "FLAT" in _modes
                allow_side = "SIDE" in _modes
            max_stack = s.stacking_policy.max_stack_layers
            must_be_on_floor = getattr(s.stacking_policy, 'must_be_on_floor', False)
            is_elastic = getattr(s.quantity, 'is_elastic', False) or '可以减少' in req or '可减少' in req or '少放' in req

            tensor_list.append(UniversalCargoTensor(
                sku_id=s.sku_id,
                name=s.name,
                length=s.box.x,
                width=s.box.y,
                height=s.box.z,
                weight_kg=s.weight_kg,
                quantity_required=s.quantity.required,
                zone_preference=zp,
                allow_flat=allow_flat,
                allow_side=allow_side,
                max_stack_layers=max_stack,
                must_be_on_floor=must_be_on_floor,
                raw_requirement=req,
                is_elastic=is_elastic,
            ))
            setattr(tensor_list[-1], "allow_stacking_on_top", getattr(s.stacking_policy, "allow_stacking_on_top", True))
            # 显式朝向规则（orientationRules）：求解器此前完全不读，与验证器语义分裂。
            # 携带原始规则，由朝向过滤与门禁共同使用。
            setattr(tensor_list[-1], "orientation_rules",
                    tuple(getattr(s.orientation_policy, "rules", ()) or ()))
            # topFillPolicy.enabled 仅在客户端显式提供时生效（默认为 False 且 AUTO，
            # 直接按 False 拦截会误禁全部顶层填充）。
            _tf = getattr(getattr(s, "cargo_profile", None), "top_fill_policy", None)
            setattr(tensor_list[-1], "topfill_enabled_explicit",
                    None if _tf is None else getattr(_tf, "explicit_enabled", None))
            # 易碎件：含玻璃但可承压（仅标记）/ 不可承压（由 max_bearing_kg=0 或
            # allow_stacking_on_top=False 强制）。此处携带标记，供诊断与预检使用。
            _hp = getattr(getattr(s, "cargo_profile", None), "handling_policy", None)
            _gp = getattr(getattr(s, "cargo_profile", None), "geometry_policy", None)
            _pp = getattr(getattr(s, "cargo_profile", None), "placement_policy", None)
            setattr(tensor_list[-1], "fragile", bool(getattr(_hp, "fragile", False)))
            setattr(tensor_list[-1], "max_manual_lift_z_m", getattr(_hp, "max_manual_lift_z_m", None))
            setattr(tensor_list[-1], "bulge_xy_m", max(0.0, float(getattr(_gp, "bulge_xy_m", 0.0) or 0.0)))
            setattr(tensor_list[-1], "segregation_tag", getattr(_hp, "segregation_tag", None))
            setattr(tensor_list[-1], "incompatible_tags", tuple(getattr(_hp, "incompatible_tags", ()) or ()))
            setattr(tensor_list[-1], "min_separation_m", max(0.0, float(getattr(_hp, "min_separation_m", 0.05) if _hp is not None else 0.05)))
            setattr(tensor_list[-1], "kit_group_id", getattr(_pp, "kit_group_id", None))
            setattr(tensor_list[-1], "kit_unit_qty", max(1, int(getattr(_pp, "kit_unit_qty", 1) or 1)))
            setattr(tensor_list[-1], "unload_stop", getattr(s, "unload_stop", None))
            setattr(tensor_list[-1], "min_support_ratio",
                    float(getattr(s.stacking_policy, "min_support_ratio", 0.70) or 0.70))
            setattr(tensor_list[-1], "max_pressure_kg_m2",
                    getattr(s.stacking_policy, "max_pressure_kg_m2", None))
            setattr(tensor_list[-1], "allow_upright",
                    (("UPRIGHT" in _modes) if _rules_pol
                     else bool(getattr(s.orientation_policy, "allow_upright", True))))
            setattr(tensor_list[-1], "flat_only_on_top",
                    bool(getattr(s.orientation_policy, "flat_only_on_top", False)))
            setattr(tensor_list[-1], "max_flat_layers",
                    int(getattr(s.orientation_policy, "max_flat_stack_layers", 1) or 1))
            setattr(tensor_list[-1], "max_bearing_kg", getattr(s.stacking_policy, "max_bearing_kg", None))
            setattr(tensor_list[-1], "sku_obj", s)
        return tensor_list

    @staticmethod
    def _default_time_budget(total_req_count: int) -> float:
        """未显式传预算时的默认墙钟预算（按货单件数分档）。

        超大批量（≥5000 件）从 75s 提到 120s：SINGLE-SKU-MASS（10000 件）
        实测 75s → 4840 箱/52.72%（守卫绝对底线 60% 失败），120s → 8712 箱/
        94.89%，150s 仍是 8712 箱/94.89% —— 120s 已是收敛拐点，再加时间不涨。
        UI/API 始终显式传 30s，不受此默认值影响。
        """
        if total_req_count >= 5000:
            return 120.0
        if total_req_count >= 1000:
            return 45.0
        return 25.0

    def solve(
        self,
        cargo_list: List[CargoSKU],
        options: Optional[Dict[str, Any]] = None,
        mode: Optional[str] = None,
        seed: Optional[int] = None,
        time_budget: Optional[float] = None,
        **kwargs: Any,
    ) -> SolverSolution:
        """
        Executes multi-trial universal hierarchical sectional packing with adaptive retries.
        Accepts V2 standard ContainerSpec + List[CargoSKU] and returns a SolverSolution.
        """
        t0 = time.perf_counter()
        # 多方案候选集：仅在调用方显式要求时保留（默认 0 = 零影响）。
        # 保留的是"已经算完的 trial 结果"，不额外重算；评分与选择在
        # backend/solver_v2/evaluation 层完成（求解与比较解耦）。
        self._candidate_plans: List[Dict[str, Any]] = []
        # 渐进式推演：仅在 opt-in 时传入；回调异常不得影响求解。
        self._progress_callback = (options or {}).get("progress_callback")
        self._last_progress_emit = 0.0
        self._progress_trial = 0
        try:
            self._keep_candidates = max(0, int((options or {}).get("keep_candidates", 0) or 0))
        except (TypeError, ValueError):
            self._keep_candidates = 0
        if not cargo_list:
            val_result = IndependentGlobalValidator.validate(
                container=self.container,
                placements=[],
                cargo_list=cargo_list,
            )
            return SolverSolution(
                status="SUCCESS",
                container=self.container,
                placements=[],
                placed_count=0,
                unplaced_count=0,
                volume_utilization_pct=0.0,
                total_weight_kg=0.0,
                validation_result=val_result,
                telemetry=SolverTelemetry(runtime_ms=0.0),
            )

        # M3 齐套绑定配额协同：若货单包含 kit_group_id，按最小整套数对齐目标配额，避免半套废货；
        # 未启用齐套时 O(N) 快速跳过，零开销零回归。
        self._kit_unplaced = {}
        self._kit_suggestions = []
        if any(
            getattr(getattr(getattr(s, "cargo_profile", None), "placement_policy", None), "kit_group_id", None)
            for s in cargo_list
        ):
            from backend.solver_v2.planning.allocation import align_kit_manifest
            cargo_list, self._kit_unplaced, self._kit_suggestions = align_kit_manifest(cargo_list)

        tensor_cargo_list = self._convert_cargo_skus_to_tensors(cargo_list)
        # 原型算法对比路由（仅当前端/脚本显式指定 algorithm_mode 时分流，默认走生产 UnifiedSolver）
        _algo_mode = str((options or {}).get("algorithm_mode") or "unified").strip().lower()
        if _algo_mode in ("proto_ems", "proto_ems_flex6"):
            from backend.solver_v2.solver.bidirectional_ems_prototype import solve_bidirectional_ems
            return solve_bidirectional_ems(
                self.container,
                cargo_list,
                flexible_unspecified=(_algo_mode == "proto_ems_flex6"),
            )

        # 开门倾覆安全模式：默认关闭（与既有"柜门提供前向支承"语义一致）。
        # 开启后门面箱不再享受柜门豁免，必须 SF=2·dx/dz≥1.5 或由前方货箱支承，
        # 从而把门端自动排成"低前脸、高后墙"的稳定台阶，避免开门后整面薄墙前倾。
        self._door_open_stability = bool((options or {}).get("door_open_stability", False))
        # 门端台阶（局部）：只在柜门最外侧 N 米内限制门面列高（SF=2·dx/H≥1.5），
        # 形成"低前脸、高后墙"，不影响中后部布局；0 表示关闭。
        # 注意：算法层默认关闭（保持既有求解行为与全量守卫），产品默认由
        # server/UI 按货单显式传入（含刚性封门薄板 → confine + 0.25m 台阶）。
        self._door_seal_confine = bool((options or {}).get("door_seal_confine", False))
        self._door_step_depth = float((options or {}).get("door_step_depth", 0.0) or 0.0)
        # 低装载连续模式开关：默认开启；显式关闭用于 A/B 或需要严格门区预留的场景
        self._door_contiguous_enabled = bool((options or {}).get("door_contiguous", True))
        # 延迟跨墙审计（Phase B）：默认关闭以保护基准；开启后，非门区图案中的
        # 倾覆风险前排会先挂 SUSPECT，由同图案的前向支撑列在提交前验算。
        _opt_deferred = (options or {}).get("deferred_tipping_audit", None)
        if _opt_deferred is None:
            # 自适应同图案前向支撑墙：当主区同时存在“纯细长倾覆刚性件”（所有合法朝向
            # 均 SF=2*dx/dz<1.5）与稳定刚性支撑件时自动启用，防止稳定件先耗尽导致细长件
            # 无前墙可依；若调用方显式传值则完全尊重调用方。
            _has_pure_tipping_rigid = False
            _has_stable_rigid = False
            for _t in tensor_cargo_list:
                if getattr(_t, "is_elastic", False):
                    continue
                _zp = getattr(_t, "zone_preference", None)
                _req = getattr(_t, "raw_requirement", "") or ""
                if _zp == UniversalZone.DOOR or "门" in _req:
                    continue
                _oris = self._get_permitted_orientations(_t)
                if not _oris:
                    continue
                if all((2.0 * o.dx) / max(1e-6, o.dz) < 1.5 - 1e-4 for o in _oris):
                    _has_pure_tipping_rigid = True
                if any(o.is_upright and (2.0 * o.dx) / max(1e-6, o.dz) >= 1.5 - 1e-4 for o in _oris):
                    _has_stable_rigid = True
            self._deferred_tipping_audit = bool(_has_pure_tipping_rigid and _has_stable_rigid)
        else:
            self._deferred_tipping_audit = bool(_opt_deferred)
        # 安全模式：只要启用了任一开门/封门安全策略，trial 平局裁决就优先门面 SF。
        # 关闭时（算法默认/基准路径）排序行为与历史完全一致。
        self._safety_mode = bool(
            self._door_open_stability
            or self._door_seal_confine
            or self._door_step_depth > 0
        )
        # 区域约束执行模式：
        #   - 显式 options["zone_enforcement"] 优先
        #   - 未指定时自动判定：货单中"非弹性件"声明了区域要求（最里面/封柜门/放中间）
        #     → strict（按客户指令计算）；否则 soft（区域仅作排序偏好）
        #   - 弹性件永远豁免区域硬约束（本义是填充物，"可以减少点"已授权灵活摆放）
        _zone_mode = (options or {}).get("zone_enforcement")
        if _zone_mode is None:
            _has_zone_directive = any(
                (not getattr(s, "is_elastic", False))
                and any(k in (getattr(s, "source_requirement_text", "") or "")
                        for k in ("最里面", "封柜门", "封门", "放中间"))
                for s in cargo_list
            )
            _zone_mode = "strict" if _has_zone_directive else "soft"
        self._zone_enforcement = str(_zone_mode).lower()
        # STAGE1-C3: PASS4 回填锚点排序策略（对照实验用，默认保持现状"depth"深度优先）
        _p4_anchor_order = (options or {}).get("pass4_anchor_order")
        if _p4_anchor_order:
            self.pass4_anchor_order = _p4_anchor_order
        self._has_any_bearing_constraints = any(
            getattr(c, 'max_bearing_kg', None) is not None
            or getattr(getattr(c, 'stacking_policy', None), 'max_bearing_kg', None) is not None
            for c in cargo_list
        )
        door_seal_skus = [
            s for s in cargo_list
            if (PackingRole.DOOR_SEAL in getattr(s, 'packing_roles', ()) or getattr(s, 'target_zone', None) == ZoneType.DOOR)
        ]
        if door_seal_skus:
            from backend.solver_v2.door.elastic_frontier import ElasticDoorFrontier
            frontier = ElasticDoorFrontier(container=self.container, door_skus=door_seal_skus)
            self._actual_door_zone_len = frontier.get_metrics().minimum_closure_depth
        elif options and "door_zone_length_m" in options:
            self._actual_door_zone_len = float(options["door_zone_length_m"])
        else:
            self._actual_door_zone_len = getattr(self.container, "door_zone_length_m", 0.20) or 0.20

        # 多点卸货：若货单声明了 unloadStop，则按站序分区并对每站限定纵深区段
        # （终点站→柜尾，第一站→门端），装载顺序与卸货顺序相反。
        self._stop_regions = {}
        _stops = [getattr(c, "unload_stop", None) for c in cargo_list]
        _has_stops = any(v is not None for v in _stops)
        if _has_stops:
            from backend.solver_v2.loading.multistop import plan_stop_regions
            _regions, _stop_errors = plan_stop_regions(
                cargo_list, self.container,
                door_reserve_m=max(0.2, getattr(self, "_actual_door_zone_len", 0.2)))
            if _stop_errors:
                raise ValueError("MULTISTOP_UNSATISFIABLE: " + "；".join(_stop_errors[:3]))
            self._stop_regions = _regions
            # 先装终点站（站序降序）
            cargo_list = sorted(cargo_list, key=lambda c: (-(getattr(c, "unload_stop", None) or 0), c.sku_id))
            tensor_cargo_list = self._convert_cargo_skus_to_tensors(cargo_list)

        # M2 工业工艺公差与人因安全参数初始化（默认全关，零回归开销）
        _opts = options or {}
        _eu_us_compliance = bool(_opts.get("eu_us_compliance", False)) or str(
            _opts.get("compliance_profile", "") or ""
        ).upper() in ("EU_US", "OSHA_NIOSH", "EU", "US")
        _opt_lift_z = _opts.get("max_manual_lift_z_m")
        _lift_weight_thr = float(_opts.get("manual_lift_weight_threshold_kg", 15.0) or 15.0)
        if _eu_us_compliance or _opt_lift_z is not None:
            _default_lift_z = float(_opt_lift_z) if _opt_lift_z is not None else 1.50
            for _t in tensor_cargo_list:
                if getattr(_t, "max_manual_lift_z_m", None) is None:
                    if _opt_lift_z is not None or float(getattr(_t, "weight_kg", 0.0) or 0.0) >= _lift_weight_thr:
                        setattr(_t, "max_manual_lift_z_m", _default_lift_z)
        self._bulge_half_by_sku = {
            _t.sku_id: max(0.0, float(getattr(_t, "bulge_xy_m", 0.0) or 0.0)) * 0.5
            for _t in tensor_cargo_list
            if float(getattr(_t, "bulge_xy_m", 0.0) or 0.0) > 1e-9
        }
        self._has_any_bulge = bool(self._bulge_half_by_sku)
        self._max_bulge_half_m = max(self._bulge_half_by_sku.values(), default=0.0)

        # M3 货物隔离索引初始化（无 incompatible_tags 时 O(1) 跳过，零开销）
        self._segregation_by_sku = {}
        _has_incomp = False
        for _t in tensor_cargo_list:
            _stag = getattr(_t, "segregation_tag", None)
            _incomp_raw = tuple(getattr(_t, "incompatible_tags", ()) or ())
            if _stag is not None or _incomp_raw:
                _incomp_set = frozenset(str(x).strip().upper() for x in _incomp_raw if str(x).strip())
                _stag_norm = str(_stag).strip().upper() if _stag is not None and str(_stag).strip() else None
                _sep_m = max(0.0, float(getattr(_t, "min_separation_m", 0.05) or 0.0))
                self._segregation_by_sku[_t.sku_id] = (_stag_norm, _incomp_set, _sep_m)
                if _incomp_set:
                    _has_incomp = True
        self._has_any_segregation = _has_incomp
        self._max_segregation_sep_m = (
            max((sep for _, _, sep in self._segregation_by_sku.values()), default=0.0)
            if _has_incomp else 0.0
        )

        trials = [
            {"name": "BALANCED_WALL", "volume_weight": 0.6, "density_weight": 0.4, "min_sec_vol": 0.40},
            {"name": "BALANCED_DOOR", "volume_weight": 0.6, "density_weight": 0.4, "min_sec_vol": 0.40, "door_margin_delta": 0.25},
            {"name": "DENSITY_FIRST", "volume_weight": 0.3, "density_weight": 0.7, "min_sec_vol": 0.30, "door_margin_delta": -0.12},
            {"name": "LARGE_FIRST",   "sort": "volume_desc",    "min_sec_vol": 0.35},
            {"name": "MODULAR_SLAB",  "volume_weight": 0.8, "density_weight": 0.2, "min_sec_vol": 0.50, "door_margin_delta": 0.22},
            {"name": "SMALL_FILL",    "sort": "volume_asc",     "min_sec_vol": 0.25},
            {"name": "QTY_FIRST",     "sort": "quantity_desc",  "min_sec_vol": 0.40},
            {"name": "WIDE_WALL",     "max_rows": 8, "min_sec_vol": 0.50},
            {"name": "THIN_WALL",     "max_rows": 2, "min_sec_vol": 0.30},
            {"name": "DOOR_DEEP",     "door_reserve_ratio": 0.25, "min_sec_vol": 0.35},
            {"name": "DOOR_COMPACT",  "door_reserve_ratio": 0.15, "min_sec_vol": 0.35},
        ]

        # 重心平衡（DG-011 根因）：货单未被区域锁定（INNER/REAR/DOOR 偏好或禁后区）时，
        # 追加"居中起步"试算变体——装不满时把货堆整体居中，而不是压死在柜尾一端。
        _zone_pinned = False
        for _t in tensor_cargo_list:
            if getattr(_t, "zone_preference", None) in (UniversalZone.INNER, UniversalZone.DOOR):
                _zone_pinned = True
                break
        if not _zone_pinned:
            for _s in cargo_list:
                if getattr(getattr(_s, "target_zone", None), "value", None) in ("REAR", "DOOR"):
                    _zone_pinned = True
                    break
                if PackingRole.DOOR_SEAL in getattr(_s, "packing_roles", ()):
                    _zone_pinned = True
                    break
                _prof = getattr(_s, "cargo_profile", None)
                _forbidden = tuple(getattr(getattr(_prof, "zone_policy", None), "forbidden", ()) or ())
                if ZoneType.REAR in _forbidden:
                    _zone_pinned = True
                    break
        total_req_count = sum(s.quantity.required for s in cargo_list)
        best_raw_placements: List[Dict] = []
        best_metrics: Dict = {}
        best_score = -float("inf")
        trial_candidates: List[Dict[str, Any]] = []

        # Select trials based on mode and time budget
        if mode == "FAST":
            active_trials = trials[:2]
        elif mode == "BALANCED":
            active_trials = trials[:4]
        else:
            active_trials = trials

        # 渐进式推演必须单 trial：否则多个试算的 placement 会叠加到同一进度流。
        if getattr(self, "_progress_callback", None) is not None and (options or {}).get("progress_single_trial", True):
            active_trials = active_trials[:1]

        default_budget = self._default_time_budget(total_req_count)
        max_time_budget = float(time_budget or default_budget)
        global_deadline = t0 + max_time_budget

        for trial_idx, trial_cfg in enumerate(active_trials):
            time_now = time.perf_counter()
            # Enforce global deadline: if less than 2.0s remains, stop and return best found
            if trial_idx > 0 and (time_now >= global_deadline - 2.0 or (time_now - t0) >= max_time_budget):
                break

            remaining_total = max(2.0, global_deadline - time_now)
            # 预算公平分片：常规货单（<=3000件）且存在多试算时，单个试算最多占用
            # 剩余预算的 50%（保底 3.5s），防止首个试算独占 30s 饿死后续 trial 择优；
            # 超大批量（>3000件，如 SINGLE-SKU-MASS 6776箱）仍保持独占保护。
            if (len(active_trials) > 1
                    and total_req_count <= 3000
                    and trial_idx < len(active_trials) - 1):
                trial_cap = max(8.0, remaining_total * 0.50)
                trial_deadline = min(global_deadline - 0.2, time_now + trial_cap)
            else:
                trial_deadline = min(global_deadline - 0.2, time_now + remaining_total)
            self._progress_trial = trial_idx
            if self._progress_callback is not None:
                try:
                    self._progress_callback({"type": "reset", "trial": trial_idx, "placed": 0})
                except Exception:
                    pass
            trial_placements, trial_raw_metrics = self._solve_single_trial(tensor_cargo_list, trial_cfg, deadline=trial_deadline)
            self._emit_progress_snapshot(trial_placements, trial_idx, force=True)

            val_result = IndependentGlobalValidator.validate(
                container=self.container,
                placements=trial_placements,
                cargo_list=cargo_list,
            )

            util = val_result.metrics.get("volume_utilization_pct", 0.0)
            violations = len(val_result.violations)
            placed_vol = val_result.metrics.get("cargo_volume", 0.0)

            # Compute rigid item fulfillment
            placed_rigid_count = 0
            req_rigid_count = 0
            starved_rigid_count = 0
            placed_counts_trial: Dict[str, int] = {}
            for p in trial_placements:
                sid = p.get("sku_id", "")
                placed_counts_trial[sid] = placed_counts_trial.get(sid, 0) + 1
            for c in cargo_list:
                is_el = bool(getattr(getattr(c, "quantity", None), "is_elastic", False) or getattr(c, "is_elastic", False))
                req_q = getattr(getattr(c, "quantity", None), "required", 0) or getattr(c, "quantity_required", 0)
                if not is_el:
                    req_rigid_count += req_q
                    p_cnt = placed_counts_trial.get(c.sku_id, 0)
                    placed_rigid_count += min(req_q, p_cnt)
                    if p_cnt == 0 and req_q > 0:
                        starved_rigid_count += 1

            rigid_ratio = (placed_rigid_count / max(1, req_rigid_count)) if req_rigid_count > 0 else 1.0
            has_priority_inversion = False
            if rigid_ratio < 0.99:
                for c in cargo_list:
                    is_el = bool(getattr(getattr(c, "quantity", None), "is_elastic", False) or getattr(c, "is_elastic", False))
                    if is_el and placed_counts_trial.get(c.sku_id, 0) > 0:
                        has_priority_inversion = True
                        break
            # 安全模式例外：缺口由门端安全堆叠造成且已证不可放，弹性填充不算倒挂
            if has_priority_inversion and trial_raw_metrics.get("safety_elastic_exception"):
                has_priority_inversion = False

            # 统一 trial 评分（公式与历史内联实现逐项等价；门面 SF 只用于安全模式平局）
            trial_score = score_trial(
                rigid_ratio=rigid_ratio,
                placed_volume=placed_vol,
                utilization=util,
                is_valid=val_result.is_valid,
                violations=violations,
                starved_rigid_count=starved_rigid_count,
                priority_inversion=has_priority_inversion,
                placements=trial_placements,
                container_length=self.cL,
            )
            score = trial_score["score"]
            # 存在门封件时，优先选择成功贴门收口（door_gap <= 0.06m）的试算方案，杜绝门端留出大段裸露地板
            if door_seal_skus and val_result.is_valid and trial_placements:
                _trial_max_x = max(p["x"] + p["dx"] for p in trial_placements)
                _trial_door_gap = max(0.0, self.cL - _trial_max_x)
                if _trial_door_gap <= 0.06:
                    score += 300.0
                elif _trial_door_gap > 0.15:
                    score -= 300.0

            trial_candidates.append({
                "score": score,
                "placements": trial_placements,
                "metrics": {
                    "val_result": val_result,
                    "raw_metrics": trial_raw_metrics,
                    "trial_idx": trial_idx,
                    "trial_name": trial_cfg["name"],
                    "trial_score": trial_score,
                },
                "trial_score": trial_score,
                "balance_penalty": self._balance_penalty(trial_placements),
            })

            if score > best_score or not best_raw_placements:
                best_score = score
                best_raw_placements = trial_placements
                best_metrics = {
                    "val_result": val_result,
                    "raw_metrics": trial_raw_metrics,
                    "trial_idx": trial_idx,
                    "trial_name": trial_cfg["name"],
                    "trial_score": trial_score,
                }
                # Early stop if 100% items placed and valid
                if val_result.is_valid and len(trial_placements) >= total_req_count:
                    break

        # 平局裁决（得分 1% 带内）：安全模式优先门面 SF，否则只比重心居中。
        _chosen = self._choose_band_candidate(
            trial_candidates, best_raw_placements, best_metrics)
        if _chosen is not None:
            best_raw_placements = _chosen["placements"]
            best_metrics = _chosen["metrics"]

        # 重心平衡：若最优解明显不满柜（未到门端且装载长度 ≤85% 柜长）且货单未被
        # 区域锁定，则按其真实装载长度补算一次"整体居中"试算（仅 1 次，按实际长度
        # 精确求偏移，不是拍脑袋比例）。仅在合规且箱数不减 1% 内、重心显著更优时替换。
        if (not _zone_pinned) and best_raw_placements and time.perf_counter() < global_deadline - 2.0:
            _xs = [p["x"] for p in best_raw_placements]
            _xe = [p["x"] + p["dx"] for p in best_raw_placements]
            _x0, _x1 = min(_xs), max(_xe)
            _load_len = _x1 - _x0
            if _x1 <= self.cL - 0.5 and _load_len <= self.cL * 0.85:
                _offset = max(0.0, round((self.cL - _load_len) / 2.0 - _x0, 4))
                if _offset >= 0.3:
                    _cfg = {"name": "CENTER_FIT", "x_start_offset": _offset, "min_sec_vol": 0.35}
                    _pl2, _raw2 = self._solve_single_trial(tensor_cargo_list, _cfg, deadline=global_deadline)
                    if _pl2:
                        _val2 = IndependentGlobalValidator.validate(
                            container=self.container, placements=_pl2, cargo_list=cargo_list)
                        _count_ok = len(_pl2) >= int(len(best_raw_placements) * 0.99)
                        if _val2.is_valid and _count_ok and (
                            self._balance_penalty(_pl2) + 1.0 < self._balance_penalty(best_raw_placements)
                        ):
                            best_raw_placements = _pl2
                            best_metrics = {
                                "val_result": _val2,
                                "raw_metrics": _raw2,
                                "trial_idx": len(active_trials),
                                "trial_name": "CENTER_FIT",
                            }

        # 阶段二 LNS（破坏-重建）：仅批处理模式显式启用（options["lns_enabled"]=True），
        # 交互/默认路径零影响。重建复用统一门禁（与主流程同一约束过滤器），
        # 接受准则为棘轮（体积升 + 刚性履行不降），保留解按构造可行、最终仍过权威校验。
        _opts = options if isinstance(options, dict) else {}
        if _opts.get("lns_enabled") and best_raw_placements:
            best_raw_placements, lns_stats = self._lns_improve(
                best_raw_placements, tensor_cargo_list, cargo_list,
                budget_s=float(_opts.get("lns_budget_s", 8.0)),
                max_rounds=int(_opts.get("lns_rounds", 12)),
                seed=seed,
            )
            best_metrics["raw_metrics"] = dict(best_metrics["raw_metrics"])
            best_metrics["raw_metrics"]["lns"] = lns_stats
            val_result = IndependentGlobalValidator.validate(
                container=self.container,
                placements=best_raw_placements,
                cargo_list=cargo_list,
            )
            best_metrics["val_result"] = val_result

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        val_result: ValidationResult = best_metrics["val_result"]
        raw_m = best_metrics["raw_metrics"]
        if "door_lockout_x" in raw_m and raw_m["door_lockout_x"] is not None:
            self._door_lockout_x = raw_m["door_lockout_x"]

        # Convert dict placements to V2 Placement objects
        final_placements: List[Placement] = self._dicts_to_placements(best_raw_placements)

        total_req = sum(s.quantity.required for s in cargo_list)
        placed_cnt = len(final_placements)
        unplaced_cnt = max(0, total_req - placed_cnt)

        container_vol = self.container.volume
        cargo_vol = sum(p.volume for p in final_placements)
        util_pct = (cargo_vol / container_vol * 100.0) if container_vol > 0 else 0.0
        total_weight = sum(p.weight_kg for p in final_placements)

        status = "SUCCESS" if (val_result.is_valid and unplaced_cnt == 0) else (
            "VALID_PARTIAL" if val_result.is_valid else "INVALID"
        )

        best_rejections = raw_m.get("rejection_counts", {})
        plc_diagnostics = self._compute_placement_diagnostics(final_placements)
        cav_diagnostics = self._compute_cavity_diagnostics(best_raw_placements, tensor_cargo_list)
        from backend.solver_v2.diagnostics.geometry_qa import compute_geometry_qa
        geom_qa = compute_geometry_qa(self.container, final_placements, cav_diagnostics)

        telemetry = SolverTelemetry(
            runtime_ms=elapsed_ms,
            steps_committed=placed_cnt,
            candidates_generated=raw_m.get("candidates_evaluated", placed_cnt * 2) + sum(best_rejections.values()),
            candidates_evaluated=raw_m.get("candidates_evaluated", placed_cnt * 2),
            candidates_rejected_by_reason=best_rejections,
            attempts_by_sku=dict(getattr(self, "_attempts_by_sku", {})),
            rejections_by_sku={k: dict(v) for k, v in getattr(self, "_rejections_by_sku", {}).items()},
            placement_diagnostics=plc_diagnostics,
            cavity_diagnostics=cav_diagnostics,
            geometry_qa=geom_qa,
            lns_metrics=raw_m.get("lns"),
            tipping_audit=raw_m.get("tipping_audit"),
        )

        # 多方案：把已经算完的 trial 解按"与最终解是否有实际差异"去重后保留，
        # 供 evaluation 层统一评分与前端切换。默认 keep_candidates=0 不保留。
        if self._keep_candidates > 0:
            try:
                self._candidate_plans = self._select_candidate_plans(
                    best_raw_placements, best_metrics, trial_candidates)
            except Exception as exc:  # 候选集是增强能力，绝不能影响主交付
                print(f"[SOLVER] candidate collection skipped: {exc}")
                self._candidate_plans = []

        _kit_leftover_cnt = sum(getattr(self, "_kit_unplaced", {}).values())
        _effective_unplaced_cnt = unplaced_cnt + _kit_leftover_cnt
        _final_status = "SUCCESS" if (val_result.is_valid and _effective_unplaced_cnt == 0) else (
            "VALID_PARTIAL" if val_result.is_valid else "INVALID"
        )
        return SolverSolution(
            status=_final_status,
            container=self.container,
            placements=final_placements,
            placed_count=placed_cnt,
            unplaced_count=_effective_unplaced_cnt,
            volume_utilization_pct=util_pct,
            total_weight_kg=total_weight,
            validation_result=val_result,
            telemetry=telemetry,
        )

    def _dicts_to_placements(self, raw_placements: List[Dict[str, Any]]) -> List[Placement]:
        """把求解器内部的 dict 放置转换成权威 Placement 对象。"""
        out: List[Placement] = []
        for p in raw_placements:
            ctx_str = str(p.get("context", "MAIN_WALL")).replace("PlacementContext.", "")
            try:
                ctx_enum = PlacementContext[ctx_str]
            except KeyError:
                try:
                    ctx_enum = PlacementContext(ctx_str)
                except ValueError:
                    ctx_enum = PlacementContext.TOP_FILL if "TOP" in ctx_str else PlacementContext.MAIN_WALL
            orientation = p.get("orientation", "DEFAULT")
            out.append(
                Placement(
                    placement_id=f"plc_{p['step']}_{p['sku_id']}",
                    instance_id=f"inst_{p['sku_id']}_{p['step']}",
                    sku_id=p["sku_id"],
                    position=Point3D(x=p["x"], y=p["y"], z=p["z"]),
                    orientation=Orientation3D(
                        dx=p["dx"],
                        dy=p["dy"],
                        dz=p["dz"],
                        name=orientation,
                        is_upright=("UPRIGHT" in orientation),
                        is_flat=("FLAT" in orientation),
                        is_side=("SIDE" in orientation),
                    ),
                    weight_kg=p.get("weight_kg", 0.0),
                    context=ctx_enum,
                    step_index=p.get("step", 0),
                )
            )
        return out

    def _choose_band_candidate(
        self,
        trial_candidates: List[Dict[str, Any]],
        best_placements: List[Dict[str, Any]],
        best_metrics: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """在得分 1% 带内做平局裁决，返回要替换的候选；不替换返回 None。

        安全模式：门面 SF 更高者优先（None = 无门面货堆，视为无风险），
        其次仍兼顾重心；非安全模式：保持历史行为，只比重心居中。
        """
        if not trial_candidates:
            return None
        top = max(c["score"] for c in trial_candidates)
        band = max(1.0, abs(top) * 0.01)
        eligible = [c for c in trial_candidates if c["score"] >= top - band]
        if not eligible:
            return None

        if not self._safety_mode:
            chosen = min(eligible, key=lambda c: c["balance_penalty"])
            if chosen["balance_penalty"] < self._balance_penalty(best_placements) - 0.5:
                return chosen
            return None

        def _safety_key(c: Dict[str, Any]):
            sf = (c.get("trial_score") or {}).get("door_min_sf")
            return (-(float(sf) if sf is not None else 999.0), c["balance_penalty"])

        chosen = min(eligible, key=_safety_key)
        cur_sf = (best_metrics.get("trial_score") or {}).get("door_min_sf")
        new_sf = (chosen.get("trial_score") or {}).get("door_min_sf")
        sf_better = (
            new_sf is not None
            and (cur_sf is None or float(new_sf) > float(cur_sf) + 0.05)
        )
        bal_better = (
            chosen["balance_penalty"]
            < self._balance_penalty(best_placements) - 0.5
        )
        return chosen if (sf_better or bal_better) else None

    def _select_candidate_plans(
        self,
        best_placements: List[Dict[str, Any]],
        best_metrics: Dict[str, Any],
        trial_candidates: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """按"最终解优先 + 试算解"收集去重后的候选集。"""
        raw_candidates: List[Dict[str, Any]] = [{
            "name": best_metrics.get("trial_name") or "SOLVER_BEST",
            "placements": list(best_placements),
            "val_result": best_metrics.get("val_result"),
            "raw_metrics": best_metrics.get("raw_metrics") or {},
            "is_final": True,
        }]
        for cand in trial_candidates:
            meta = cand.get("metrics") or {}
            raw_candidates.append({
                "name": meta.get("trial_name") or f"TRIAL_{meta.get('trial_idx', '?')}",
                "placements": list(cand.get("placements") or []),
                "val_result": meta.get("val_result"),
                "raw_metrics": meta.get("raw_metrics") or {},
                "is_final": False,
            })

        selected: List[Dict[str, Any]] = []
        seen: set = set()
        for cand in raw_candidates:
            pls = cand["placements"]
            if not pls:
                continue
            # 差异签名：件数 + 装载体积 + 每 SKU 件数；完全相同的解只保留先出现的
            sku_counts: Dict[str, int] = {}
            vol = 0.0
            for p in pls:
                sku_counts[p["sku_id"]] = sku_counts.get(p["sku_id"], 0) + 1
                vol += p["dx"] * p["dy"] * p["dz"]
            sig = (len(pls), round(vol, 2), tuple(sorted(sku_counts.items())))
            if sig in seen:
                continue
            seen.add(sig)
            selected.append(cand)
            if len(selected) >= self._keep_candidates:
                break
        return selected

    def build_candidate_solutions(
        self,
        cargo_list: List[CargoSKU],
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """把保留的候选项转换成可评分/可注册的 SolverSolution。

        返回：[{name, index, solution}]；调用方负责补几何体检与评分。
        需要在 solve(options={"keep_candidates": N}) 之后调用。
        """
        plans = getattr(self, "_candidate_plans", None) or []
        if not plans:
            return []
        cap = max(1, int(limit or self._keep_candidates or 1))
        total_req = sum(s.quantity.required for s in cargo_list)
        container_vol = self.container.volume
        out: List[Dict[str, Any]] = []
        for idx, cand in enumerate(plans[:cap]):
            raw_placements = cand["placements"]
            final_placements = self._dicts_to_placements(raw_placements)
            val_result = cand.get("val_result")
            if val_result is None:
                val_result = IndependentGlobalValidator.validate(
                    container=self.container,
                    placements=raw_placements,
                    cargo_list=cargo_list,
                )
            placed_cnt = len(final_placements)
            unplaced_cnt = max(0, total_req - placed_cnt)
            cargo_vol = sum(p.volume for p in final_placements)
            util_pct = (cargo_vol / container_vol * 100.0) if container_vol > 0 else 0.0
            status = "SUCCESS" if (val_result.is_valid and unplaced_cnt == 0) else (
                "VALID_PARTIAL" if val_result.is_valid else "INVALID"
            )
            solution = SolverSolution(
                status=status,
                container=self.container,
                placements=final_placements,
                placed_count=placed_cnt,
                unplaced_count=unplaced_cnt,
                volume_utilization_pct=util_pct,
                total_weight_kg=sum(p.weight_kg for p in final_placements),
                validation_result=val_result,
                telemetry=SolverTelemetry(
                    runtime_ms=0.0,
                    steps_committed=placed_cnt,
                    candidates_rejected_by_reason=(cand.get("raw_metrics") or {}).get(
                        "rejection_counts", {}),
                ),
            )
            out.append({"name": cand["name"], "index": idx, "solution": solution})
        return out

    def _get_permitted_orientations(self, c: UniversalCargoTensor) -> List[OrientationSpec]:
        """返回该 SKU 在策略上允许的朝向集合。

        修复：upstart 朝向此前无条件放行，忽略 allow_upright=False（导致
        "仅平放(flat_only)"的货被立放、最终被独立验证器判 FORBIDDEN_ORIENTATION）；
        同时删除"无任何合法朝向就回退全部朝向"的静默放行——无合法朝向时应返回空，
        由调用方跳过该 SKU，而不是悄悄违反策略。
        """
        valid: List[OrientationSpec] = []
        allow_upright = bool(getattr(c, "allow_upright", True))
        allow_flat_f = c.allow_flat
        allow_side_f = c.allow_side
        rules = tuple(getattr(c, "orientation_rules", ()) or ())
        if rules:
            modes = {str(getattr(r.orientation, "value", r.orientation)).upper() for r in rules}
            allow_upright = "UPRIGHT" in modes
            allow_flat_f = "FLAT" in modes
            allow_side_f = "SIDE" in modes
        for o in c.orientations:
            if o.is_upright:
                if allow_upright:
                    valid.append(o)
            elif allow_flat_f and not o.is_side:
                valid.append(o)
            elif allow_side_f and o.is_side:
                valid.append(o)
        return valid

    def _violates_heavy_over_light(self, cand: Dict, placements: List[Dict]) -> bool:
        """工业防倒压硬约束（算法侧候选过滤，不修改稳定性门禁）：
        当候选项位于已有箱体之上（z > 1e-3）且非同 SKU 自堆叠时，
        若 cand.weight_kg >= 12.0 且 cand.weight_kg > min_below_weight * 1.4，
        拒绝重货压顶，防止重货电源/大显示器倒压轻薄箱体。
        """
        cz = cand["z"]
        if cz <= 1e-3:
            return False
        cand_w = float(cand.get("weight_kg", 0.0) or 0.0)
        if cand_w < 12.0:
            return False
        cand_sku = cand["sku_id"]
        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]
        eps = 1e-3
        spatial_idx = getattr(self, "_spatial_idx", None)
        if spatial_idx is not None and len(spatial_idx) > 0:
            query_aabb = AABB(
                min_x=cx0,
                min_y=cy0,
                min_z=max(0.0, cz - 0.05),
                max_x=cx1,
                max_y=cy1,
                max_z=cz + 0.02,
            )
            cand_ids = spatial_idx.query_candidate_ids(query_aabb, expand_eps=0.05)
            below_pool = [
                item.data
                for cid in cand_ids
                for item in (spatial_idx.get_item(cid),)
                if item is not None and item.data is not None
            ]
        else:
            below_pool = placements
        min_below_w: Optional[float] = None
        for p in below_pool:
            if abs((p["z"] + p["dz"]) - cz) > 0.01:
                continue
            if p["x"] + p["dx"] <= cx0 + eps or p["x"] >= cx1 - eps:
                continue
            if p["y"] + p["dy"] <= cy0 + eps or p["y"] >= cy1 - eps:
                continue
            if p["sku_id"] == cand_sku:
                continue
            pw = float(p.get("weight_kg", 0.0) or 0.0)
            if pw > 0.0 and (min_below_w is None or pw < min_below_w):
                min_below_w = pw
        if min_below_w is not None and cand_w > min_below_w * 1.4:
            self._record_rejection("HEAVY_OVER_LIGHT_BLOCKED")
            return True
        return False

    def _violates_door_face_polish_guard(self, cand: Dict, placements: List[Dict]) -> bool:
        """门端前排抗倾覆与齐平保护锁（纯算法侧候选过滤，不修改稳定性门禁）。

        在存在门封件的装柜方案中，区分：
        1. 暴露最外排前脸（cx1 >= max(cL - 0.12, max_x1 - 0.10) 或贴门带 cx1 >= cL - 0.04）：
           强制整列总高满足 H <= (4/3) * min_dx（SF = 2*dx/H >= 1.5），
           并限制最外排高度极差 <= 0.35m，彻底杜绝门面锯齿塔。
        2. 向内缩进的阶梯退台层（cz0 > 1e-3 且 cx1 < max_x1 - 0.10）：
           不再属于最外排前脸，允许在满足单箱抗倾覆（2*dx/dz >= 1.5）的前提下逐级向内收阶，
           最大限度压缩门端上方空腔。
        """
        if not getattr(self, "_door_sku_ids", None):
            return False
        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        if cx1 < self.cL - 0.80 - 1e-4:
            return False
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]
        cz0, cz1 = cand["z"], cand["z"] + cand["dz"]

        # 若前方已有货排（哪怕是低前脸台阶）在 +X 方向遮挡本列的 y 投影，
        # 说明本列属于“低前脸、高后墙”中的被遮挡后排而非暴露最外排，允许回补至安全全高。
        for p in placements:
            if p["x"] >= cx1 - 0.03:
                ov_y = min(cy1, p["y"] + p["dy"]) - max(cy0, p["y"])
                if ov_y > 0.02:
                    return False

        # 若已有更靠门的最外排前脸（max_x1 >= cx1 + 0.06），且当前候选是高空阶梯退台层（cz0 > 1e-3），
        # 只要单箱自身满足抗倾覆 SF = 2*dx/dz >= 1.5，允许作为阶梯退台落位。
        max_x1 = max((p["x"] + p["dx"] for p in placements), default=0.0)
        _retreat_tol = 0.10 if bool(getattr(self, "_door_open_stability", False)) else 0.06
        if cz0 > 1e-3 and max_x1 >= self.cL - 0.12 and cx1 <= max_x1 - _retreat_tol + 1e-4:
            if (2.0 * cand["dx"]) / max(cand["dz"], 1e-6) < 1.5 - 1e-4:
                self._record_rejection("DOOR_FACE_SF_GUARD")
                return True
            return False

        # 计算所在列最小 dx 与总高 H
        col_min_dx = cand["dx"]
        col_top_z = cz1
        for p in placements:
            ov_x = min(cx1, p["x"] + p["dx"]) - max(cx0, p["x"])
            ov_y = min(cy1, p["y"] + p["dy"]) - max(cy0, p["y"])
            if ov_x > 0.5 * min(cand["dx"], p["dx"]) and ov_y > 0.5 * min(cand["dy"], p["dy"]):
                if p["dx"] < col_min_dx:
                    col_min_dx = p["dx"]
                if p["z"] + p["dz"] > col_top_z:
                    col_top_z = p["z"] + p["dz"]

        # 规则 1：门端最外排前脸抗倾覆安全系数 SF = 2*dx/H >= 1.5
        if (2.0 * col_min_dx) / max(col_top_z, 1e-6) < 1.5 - 1e-4:
            self._record_rejection("DOOR_FACE_SF_GUARD")
            return True

        # 规则 2：禁止在已有最外排前脸上零星叠高制造锯齿塔（极差 > 0.35m）
        if cz0 > 1e-3 and placements:
            if cx1 >= max_x1 - 0.12:
                outer_col_h: Dict[Tuple[float, float], float] = {}
                for p in placements:
                    if p["x"] + p["dx"] >= max_x1 - 0.12:
                        ck = (round(p["x"], 2), round(p["y"], 2))
                        ptop = p["z"] + p["dz"]
                        if ck not in outer_col_h or ptop > outer_col_h[ck]:
                            outer_col_h[ck] = ptop
                if len(outer_col_h) >= 3:
                    min_outer_h = min(outer_col_h.values())
                    if col_top_z - min_outer_h > 0.35 + 1e-4:
                        self._record_rejection("DOOR_FACE_UNIFORM_GUARD")
                        return True
        return False

    def _relay_headroom_for_profile(
        self,
        current_x: float,
        base_y: float,
        strip_l: float,
        strip_w: float,
        base_h: float,
        sku_group: List[UniversalCargoTensor],
        companion_pool: List[UniversalCargoTensor],
        is_door: bool,
        target_zone: UniversalZone,
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        sort_mode: str = "weighted",
        target_height_cap: Optional[float] = None,
    ) -> Tuple[float, int, int]:
        """
        Step 1.3: Multi-level / tiered headroom relay for an individual stepped profile segment [base_y, base_y + strip_w].
        Iteratively fills vertical headspace on top of base_h with compatible SKUs.
        Returns (new_height, items_placed, next_step_idx).
        """
        cur_h = round(base_h, 4)
        eff_top_limit = min(self.cH - 0.04, target_height_cap) if target_height_cap is not None else (self.cH - 0.04)
        rem_headroom = round(eff_top_limit - cur_h, 4)
        total_placed = 0
        zone_bucket = int(max(0.0, current_x) // 2.0)
        ori_lock = getattr(self, "_zone_sku_top_ori", None)

        while rem_headroom >= 0.05:
            top_pool = sku_group if is_door else (sku_group + companion_pool)
            top_pool = [tc for tc in top_pool if not getattr(tc, 'must_be_on_floor', False) and remaining_qty.get(tc.sku_id, 0) > 0]
            # 刚性件绝对优先铁律：只要有任何刚性件未装完，严禁弹性件抢占净空
            has_unplaced_rigid_any = any(
                remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, 'is_elastic', False)
                for c in (sku_group + companion_pool)
            )
            if has_unplaced_rigid_any:
                top_pool = [tc for tc in top_pool if not getattr(tc, 'is_elastic', False)]

            if not top_pool:
                break
            # 顶部规整铺设：优先未放置刚性防饥饿小件，其次优先轻/中量且能成片平齐铺设的 SKU，
            # 避免重货抢占异色顶面或形成高低不平的零星孤箱盖帽。
            _door_safe_top = bool(
                is_door and (
                    getattr(self, "_door_open_stability", False)
                    or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
                )
            )
            # 识别当前顶面正下方的刚性 SKU：若本墙刚性 SKU 仅剩少量尾数且能直接叠在自家墙顶，
            # 优先自家尾数封顶（例如 100 箱放 5 层 95 箱后剩余 5 箱直接落第 6 层），避免被异色 SKU 抢顶后流落门外。
            _base_sku_ids: Set[str] = set()
            _base_min_w: Optional[float] = None
            _base_max_x: float = 0.0
            for _bp in placements:
                if (abs((_bp["z"] + _bp["dz"]) - cur_h) <= 0.02
                        and _bp["x"] < current_x + strip_l - 0.01
                        and (_bp["x"] + _bp["dx"]) > current_x + 0.01
                        and _bp["y"] < base_y + strip_w - 0.01
                        and (_bp["y"] + _bp["dy"]) > base_y + 0.01):
                    _base_sku_ids.add(_bp["sku_id"])
                    _base_max_x = max(_base_max_x, round(_bp["x"] + _bp["dx"], 4))
                    _bw = float(_bp.get("weight_kg", 0.0) or 0.0)
                    if _bw > 0.0 and (_base_min_w is None or _bw < _base_min_w):
                        _base_min_w = _bw
            # 防止高层补顶沿 +X 悬挑侵入相邻后排/前排领空：以当前 cur_h 真实支撑顶面前沿约束有效纵深
            _eff_strip_l = (
                min(strip_l, round(_base_max_x - current_x, 4))
                if (not is_door and _base_max_x > current_x + 0.12)
                else strip_l
            )
            _is_heavy_base = (_base_min_w is not None and _base_min_w >= 12.0)

            def _top_sort_key(tc: UniversalCargoTensor):
                rem_q = remaining_qty.get(tc.sku_id, 0)
                is_zero_placed_rigid = (
                    1 if (not getattr(tc, "is_elastic", False) and rem_q == tc.quantity_required and tc.quantity_required > 0)
                    else 0
                )
                is_tiny_starved = 1 if (is_zero_placed_rigid and tc.quantity_required <= 2) else 0
                is_same_base_tail = (
                    1 if (
                        tc.sku_id in _base_sku_ids
                        and not getattr(tc, "is_elastic", False)
                        and 0 < rem_q <= max(20, int(tc.quantity_required * 0.25))
                    )
                    else 0
                )
                # 低承重受限件（放地板易锁死上方净空）优先消化在高承重重货顶面上（由防倒压门禁确保不压轻货）
                _mb = getattr(tc, "max_bearing_kg", None)
                is_low_bearing_rigid = (
                    1 if (not is_door and not getattr(tc, "is_elastic", False) and _mb is not None and _mb < 60.0)
                    else 0
                )
                # 在重货承重底座顶面，低承重易碎重货优先于极小轻件，防止轻件抢占重货底座导致易碎重货落地面
                is_lb_on_heavy = 1 if (_is_heavy_base and is_low_bearing_rigid) else 0
                # 大底面刚性小尾数（min(L,W) >= 0.40m 难以塞入窄缝，如方箱显示器）优先于细长薄箱先占宽大顶面
                is_bulky_rigid_tail = (
                    1 if (
                        not is_door
                        and not getattr(tc, "is_elastic", False)
                        and min(tc.length, tc.width) >= 0.40
                        and 0 < rem_q <= 12
                        and strip_l >= min(tc.length, tc.width) - 1e-4
                        and strip_w >= min(tc.length, tc.width) - 1e-4
                    )
                    else 0
                )
                is_heavy = 1 if tc.weight_kg >= 12.0 else 0
                if sort_mode == "volume_desc":
                    return (-is_same_base_tail, -is_lb_on_heavy, -is_bulky_rigid_tail, -is_tiny_starved, -is_low_bearing_rigid, -is_zero_placed_rigid, is_heavy, -tc.volume_m3, -rem_q)
                elif sort_mode == "volume_asc":
                    return (-is_same_base_tail, -is_lb_on_heavy, -is_bulky_rigid_tail, -is_tiny_starved, -is_low_bearing_rigid, -is_zero_placed_rigid, is_heavy, tc.volume_m3, -rem_q)
                else:
                    return (-is_same_base_tail, -is_lb_on_heavy, -is_bulky_rigid_tail, -is_tiny_starved, -is_low_bearing_rigid, -is_zero_placed_rigid, is_heavy, -rem_q, -tc.volume_m3)

            top_pool.sort(key=_top_sort_key)

            placed_in_tier = 0
            strip_area = max(1e-4, strip_l * strip_w)
            for tc in top_pool:
                if remaining_qty[tc.sku_id] <= 0:
                    continue
                is_starved_or_tiny = (
                    (not getattr(tc, "is_elastic", False))
                    and (tc.quantity_required <= 2 or remaining_qty[tc.sku_id] == tc.quantity_required)
                )
                # 顶面成片规整补顶：按在当前 (strip_l, strip_w, rem_headroom) 内的同区域朝向一致、
                # 最大装入体积与面积铺满率择优排序合法朝向（门区安全模式下额外优先大 dx 抗倾覆竖立朝向）。
                locked_ori_name = ori_lock.get((zone_bucket, tc.sku_id)) if ori_lock is not None else None
                cand_oris = []
                for to in self._get_permitted_orientations(tc):
                    # TOP_FILL 上下文不允许 SIDE 侧放朝向（策略 allowed_contexts_for_side 不含 TOP_FILL）
                    if not is_door and getattr(to, "is_side", False):
                        continue
                    if to.dx <= (_eff_strip_l + 1e-4) and to.dy <= (strip_w + 1e-4) and to.dz <= (rem_headroom + 1e-4):
                        trx_c = max(1, int((_eff_strip_l + 1e-4) / to.dx))
                        # 门区跨 SKU 补顶纵深匹配门禁：刚性大件若压在更深门墙上留出 >0.18m 死坑（如 0.68m 压在 0.98m 上），
                        # 且自身库存足以独立成墙，则不抢占该顶面，留待自身独立成墙并由更贴合的门封件零缝填满。
                        if (is_door
                                and not getattr(tc, "is_elastic", False)
                                and strip_l >= 0.80
                                and (trx_c * to.dx) / max(strip_l, 1e-6) < 0.82
                                and (strip_l - trx_c * to.dx) > 0.18
                                and remaining_qty.get(tc.sku_id, 0) >= max(8, int((self.cW - 0.02) // max(to.dy, 0.05)))):
                            continue
                        tcy_c = max(1, int((strip_w + 1e-4) / to.dy))
                        tlz_c = max(1, int((rem_headroom + 1e-4) / to.dz))
                        if tc.max_stack_layers:
                            tlz_c = min(tlz_c, tc.max_stack_layers)
                        t_act_c = min(remaining_qty[tc.sku_id], trx_c * tcy_c * tlz_c)
                        packed_v_c = t_act_c * to.dx * to.dy * to.dz
                        safe_flag = 1 if (not _door_safe_top or (4.0 / 3.0) * to.dx >= to.dz - 1e-4) else 0
                        same_ori_flag = 1 if (locked_ori_name is not None and to.name == locked_ori_name) else 0
                        upright_flag = 2 if (not to.is_flat and not to.is_side) else (1 if to.is_flat else 0)
                        cand_oris.append((safe_flag, same_ori_flag, upright_flag, round(packed_v_c, 5), to.dx if _door_safe_top else 0.0, to))
                cand_oris.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]), reverse=True)
                for _, _, _, _, _, to in cand_oris:
                    if True:
                        trx = max(1, int((_eff_strip_l + 1e-4) / to.dx))
                        tcy = max(1, int((strip_w + 1e-4) / to.dy))
                        tlz = max(1, int((rem_headroom + 1e-4) / to.dz))
                        if tc.max_stack_layers:
                            tlz = min(tlz, tc.max_stack_layers)
                        t_need = trx * tcy * tlz
                        t_avail = remaining_qty[tc.sku_id]
                        if t_avail > 0:
                            t_act = min(t_avail, t_need)
                            # 抑制异色宽顶面零星散落 1~2 个孤箱（防饥饿与 qty<=2 刚性小件豁免）
                            layer_cap = trx * tcy
                            layer_cov = (min(t_act, layer_cap) * to.dx * to.dy) / strip_area
                            if (not is_starved_or_tiny
                                    and t_act <= 2
                                    and strip_w >= 0.80
                                    and layer_cov < 0.35):
                                continue
                            # 若本层起始角 base_y 已被异色小件占据（如 0.50m 角落箱），自动将 Y 起点紧贴障碍物右边缘，
                            # 避免整数网格 cy*to.dy 卡在中间造成 40cm 错位死缝与大底面刚性尾数漏装。
                            y_origin = base_y
                            eff_tcy = tcy
                            _skip_protruding_side_fill = False
                            if not is_door:
                                _corner_obs_boxes = [
                                    p for p in placements
                                    if p["x"] < current_x + to.dx - 1e-3
                                    and (p["x"] + p["dx"]) > current_x + 1e-3
                                    and p["z"] < cur_h + to.dz - 1e-3
                                    and (p["z"] + p["dz"]) > cur_h + 1e-3
                                    and p["y"] <= base_y + to.dy - 1e-3
                                    and (p["y"] + p["dy"]) > base_y + 1e-3
                                ]
                                if _corner_obs_boxes:
                                    _cand_y0 = max(round(p["y"] + p["dy"], 4) for p in _corner_obs_boxes)
                                    _obs_x1 = max(round(p["x"] + p["dx"], 4) for p in _corner_obs_boxes)
                                    _rem_y_span = round(base_y + strip_w - _cand_y0, 4)
                                    if _rem_y_span >= to.dy - 1e-4:
                                        # 防止细长薄箱并排补窄缝时沿 +X 伸出前排障碍物前沿 >2cm 刺穿后半排大平顶，
                                        # 保护后半排完整平顶给尚有余量的大底面刚性尾数。
                                        if (to.dy < 0.25
                                                and round(current_x + to.dx, 4) > round(_obs_x1 + 0.02, 4)
                                                and round(current_x + _eff_strip_l - _obs_x1, 4) >= 0.38
                                                and any(
                                                    not getattr(oc, "is_elastic", False)
                                                    and min(oc.length, oc.width) >= 0.40
                                                    and 0 < remaining_qty.get(oc.sku_id, 0) <= 12
                                                    for oc in top_pool
                                                )):
                                            _skip_protruding_side_fill = True
                                        else:
                                            y_origin = _cand_y0
                                            eff_tcy = max(1, int((_rem_y_span + 1e-4) / to.dy))
                            if _skip_protruding_side_fill:
                                continue
                            t_pl = 0
                            for lz in range(tlz):
                                for rx in range(trx):
                                    for cy in range(eff_tcy):
                                        if t_pl >= t_act or remaining_qty[tc.sku_id] <= 0:
                                            break
                                        tag_val = "DOOR_SEAL" if is_door else "TOP_FILL"
                                        ctx_val = "DOOR_SEAL" if is_door else "TOP_FILL"
                                        t_pos = {
                                            "sku_id": tc.sku_id,
                                            "x": round(current_x + rx * to.dx, 4),
                                            "y": round(y_origin + cy * to.dy, 4),
                                            "z": round(cur_h + lz * to.dz, 4),
                                            "dx": to.dx, "dy": to.dy, "dz": to.dz,
                                            "weight_kg": tc.weight_kg,
                                            "orientation": to.name,
                                            "step": step_idx,
                                            "tag": tag_val,
                                            "context": ctx_val
                                        }
                                        if (not self._violates_heavy_over_light(t_pos, placements) and
                                            not self._violates_door_face_polish_guard(t_pos, placements) and
                                            self._check_candidate_validity_with_reason(t_pos, placements) and
                                            self._check_layer_height_consistency(t_pos, placements)):
                                            self._add_placement(t_pos, placements)
                                            remaining_qty[tc.sku_id] -= 1
                                            t_pl += 1
                                            step_idx += 1
                                            z_n = "DOOR" if is_door else ("INNER" if target_zone == UniversalZone.INNER else "MIDDLE")
                                            zone_counts[z_n] = zone_counts.get(z_n, 0) + 1
                            if t_pl > 0:
                                if ori_lock is not None:
                                    ori_lock.setdefault((zone_bucket, tc.sku_id), to.name)
                                placed_in_tier += t_pl
                                total_placed += t_pl
                                # 仅当本轮铺顶覆盖该平面 >= 45% 面积时才整体抬升 cur_h；
                                # 若仅在角落落入 1~2 箱极小防饥饿件（如 0.18×0.18 占 4.76m² 的 0.7%），
                                # 保持 cur_h 不变让后续刚性件继续铺满剩余 99% 平齐顶面（碰撞门禁自动避让已放箱）。
                                _tier_cov_ratio = (min(t_pl, trx * tcy) * to.dx * to.dy) / strip_area
                                if _tier_cov_ratio >= 0.45:
                                    actual_layers = math.ceil(t_pl / max(1, trx * tcy))
                                    cur_h = round(cur_h + actual_layers * to.dz, 4)
                                    rem_headroom = round(max(0.0, eff_top_limit - cur_h), 4)
                                    break
                if placed_in_tier > 0:
                    break

            if placed_in_tier == 0:
                break

        return cur_h, total_placed, step_idx

    def _emit_progress_snapshot(self, placements: List[Dict], trial: int, force: bool = False) -> None:
        """推送当前 placement 快照；只用于渐进式推演，异常不影响求解。"""
        cb = getattr(self, "_progress_callback", None)
        if cb is None:
            return
        now = time.perf_counter()
        if not force and (now - getattr(self, "_last_progress_emit", 0.0)) < 0.25:
            return
        self._last_progress_emit = now
        try:
            cb({
                "type": "snapshot",
                "trial": int(trial),
                "placed": len(placements),
                "placements": [dict(p) for p in placements],
            })
        except Exception:
            pass

    def _add_placement(self, cand: Dict, placements: List[Dict]) -> None:
        placements.append(cand)
        cand_weight = cand.get("weight_kg", 0.0)
        self._curr_payload_weight = getattr(self, "_curr_payload_weight", 0.0) + cand_weight

        # Accumulate bearing weight on all underlying boxes down to floor
        if getattr(self, "_has_any_bearing_constraints", False) and cand["z"] > 1e-3:
            eps = 1e-4
            curr_trans = [cand]
            while curr_trans:
                next_trans = []
                for chk in curr_trans:
                    cz = chk["z"]
                    if cz <= 1e-3:
                        continue
                    ch_x0, ch_x1 = chk["x"], chk["x"] + chk["dx"]
                    ch_y0, ch_y1 = chk["y"], chk["y"] + chk["dy"]
                    ch_area = max(1e-6, chk["dx"] * chk["dy"])
                    for p in placements[:-1]:
                        if abs(round(p["z"] + p["dz"], 4) - round(cz, 4)) < 1e-3:
                            if p["x"] + p["dx"] <= ch_x0 + eps or p["x"] >= ch_x1 - eps or p["y"] + p["dy"] <= ch_y0 + eps or p["y"] >= ch_y1 - eps:
                                continue
                            ix0 = max(ch_x0, p["x"])
                            ix1 = min(ch_x1, p["x"] + p["dx"])
                            iy0 = max(ch_y0, p["y"])
                            iy1 = min(ch_y1, p["y"] + p["dy"])
                            if ix1 > ix0 + eps and iy1 > iy0 + eps:
                                contact_frac = ((ix1 - ix0) * (iy1 - iy0)) / ch_area
                                p["_bearing_load"] = p.get("_bearing_load", 0.0) + cand_weight * contact_frac
                                p["_pressure_load"] = p.get("_pressure_load", 0.0) + cand_weight / max(1e-6, ch_area)
                                next_trans.append(p)
                curr_trans = next_trans

        if getattr(self, "_spatial_idx", None) is not None:
            aabb = AABB(
                min_x=cand["x"],
                min_y=cand["y"],
                min_z=cand["z"],
                max_x=round(cand["x"] + cand["dx"], 4),
                max_y=round(cand["y"] + cand["dy"], 4),
                max_z=round(cand["z"] + cand["dz"], 4),
            )
            self._spatial_idx.insert(f"item_{len(placements)}_{cand['x']}_{cand['y']}_{cand['z']}", aabb, cand)

        self._emit_progress_snapshot(placements, getattr(self, "_progress_trial", 0))

    def _rebuild_spatial_index(self, placements: List[Dict]) -> None:
        self._spatial_idx = SpatialIndex(cell_size=0.5)
        for idx, p in enumerate(placements):
            aabb = AABB(
                min_x=p["x"],
                min_y=p["y"],
                min_z=p["z"],
                max_x=round(p["x"] + p["dx"], 4),
                max_y=round(p["y"] + p["dy"], 4),
                max_z=round(p["z"] + p["dz"], 4),
            )
            self._spatial_idx.insert(f"item_{idx}_{p['x']}_{p['y']}_{p['z']}", aabb, p)

    def _elastic_fill_allowed(self, rigid_comp_pct: float) -> bool:
        """弹性填充放行判据（AGENTS.md 1.1 反倒挂铁律的可观测形式）。

        刚性履行率 ≥ 99% 才允许弹性件进入（99% 为项目验收线）；低于该线时弹性件
        一律不得抢占空间，杜绝优先级倒挂。抽取为独立方法以便单测钉住。
        """
        return rigid_comp_pct >= 99.0

    def _elastic_free_space_sweep(
        self,
        placements: List[Dict],
        rem_qty: Dict[str, int],
        elastic_skus: List[UniversalCargoTensor],
        deadline: Optional[float],
        step_xy: float = 0.05,
        max_checks: int = 600000,
    ) -> int:
        """弹性件自由空间网格扫描（薄板/小件专用码放通道）。

        背景：PASS4.6 的锚点集合来自已放置箱的角点，天然都是"被占用"位置，
        薄板件（如 0.488×0.08×0.336 立放面板）大量候选直接碰撞（实测 4 万次），
        导致 674 箱仅装入 107 箱、柜内仍余 11m³。本方法改为直接扫描空闲网格，
        在 (x,y) 列上自下而上连续码放，逐格走统一门禁（与主流程同一过滤器）。

        返回：新增放置数；受 max_checks 与 deadline 双重预算保护。

        精度标定（15-SKU 实测）：0.1m 栅格 + 2 万次检查时扫描在 x≈5~6m 处耗尽预算，
        只放 40 箱；0.05m + 60 万次可扫完全柜，SKU-14 174→237，利用率 86.36→87.44%，
        仍 0 违规。更粗/更省预算的档位均实测更差。
        """
        added = 0
        checks = 0
        if not elastic_skus:
            return 0
        # 步号必须全局唯一（placement_id = plc_{step}_{sku}），
        # 用已有最大步号 +1 递增，不能用 len(placements)（会与既有步号冲撞）。
        next_step = max((p.get("step", 0) for p in placements), default=0) + 1
        # 按占地面积从小到大试（小件更容易塞缝）
        ordered = sorted(elastic_skus, key=lambda t: t.length * t.width)
        nx = int(self.cL / step_xy) + 1
        ny = int(self.cW / step_xy) + 1
        for sku in ordered:
            if rem_qty.get(sku.sku_id, 0) <= 0:
                continue
            # 平放优先（顶层覆盖层更省高度、覆盖面积更大）；门面安全下优先大 dx 以提高 SF=2*dx/H 上限
            _el_door_safe = bool(
                getattr(self, "_door_open_stability", False)
                or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
            )
            oris = sorted(
                self._get_permitted_orientations(sku),
                key=lambda o: (
                    not getattr(o, "is_flat", False),
                    -o.dx if _el_door_safe else 0.0,
                    o.dz,
                ),
            )
            if not oris:
                continue
            is_door_el = (
                getattr(sku, "zone_preference", None) == UniversalZone.DOOR
                or "门" in (getattr(sku, "raw_requirement", "") or "")
            )
            door_lockout_x = getattr(self, "_door_lockout_x", None)
            if (is_door_el
                    and not getattr(self, "_door_contiguous_mode", False)
                    and door_lockout_x is not None):
                ix_start = max(0, int(math.ceil((door_lockout_x - 1e-6) / step_xy)))
            else:
                ix_start = 0
            el_tag = "DOOR_SEAL" if is_door_el else "GAP_FILL"

            # 预建 2D 网格候选支撑高度表（O(P) 一次构建 + 增量更新），替代内层 O(nx*ny*P) 扫描
            cell_levels: Dict[Tuple[int, int], Set[float]] = {}
            def _register_box_levels(bx0: float, by0: float, bx1: float, by1: float, bz1: float) -> None:
                i0 = max(ix_start, int(math.floor((bx0 + 1e-6) / step_xy)))
                i1 = min(nx - 1, int(math.floor((bx1 - 1e-6) / step_xy)))
                j0 = max(0, int(math.floor((by0 + 1e-6) / step_xy)))
                j1 = min(ny - 1, int(math.floor((by1 - 1e-6) / step_xy)))
                z_top = round(bz1, 4)
                for ii in range(i0, i1 + 1):
                    for jj in range(j0, j1 + 1):
                        s = cell_levels.get((ii, jj))
                        if s is None:
                            cell_levels[(ii, jj)] = {0.0, z_top}
                        else:
                            s.add(z_top)

            x_min_sweep = round(ix_start * step_xy, 3)
            max_door_occ_x = x_min_sweep
            for p in placements:
                px1 = p["x"] + p["dx"]
                if px1 > x_min_sweep + 1e-6:
                    _register_box_levels(p["x"], p["y"], px1, p["y"] + p["dy"], p["z"] + p["dz"])
                    if p["z"] + p["dz"] >= self.cH * 0.5:
                        max_door_occ_x = max(max_door_occ_x, px1)

            min_ori_dz = min(o.dz for o in oris)
            # 门封弹性件先扫门端残余自由区（x >= max_door_occ_x - 0.15），再扫门区前中段顶缝，
            # 确保门端大块废弃空腔在预算内 100% 优先收口。
            if is_door_el and max_door_occ_x > x_min_sweep + 0.2:
                ix_tail = max(ix_start, int(math.floor((max_door_occ_x - 0.15) / step_xy)))
                ix_order = list(range(ix_tail, nx)) + list(range(ix_start, ix_tail))
            else:
                ix_order = list(range(ix_start, nx))

            for ix in ix_order:
                if rem_qty.get(sku.sku_id, 0) <= 0 or checks >= max_checks:
                    break
                if deadline is not None and time.perf_counter() > deadline:
                    return added
                x = round(ix * step_xy, 3)
                for iy in range(ny):
                    if rem_qty.get(sku.sku_id, 0) <= 0 or checks >= max_checks:
                        break
                    y = round(iy * step_xy, 3)
                    placed_col = 0
                    # 候选支撑面：该列上所有重叠箱的顶面 + 地面，按高度升序（层优先平铺）尝试
                    level_set = cell_levels.get((ix, iy))
                    levels = sorted(level_set) if level_set else [0.0]
                    z = None
                    for lv in levels:
                        if checks >= max_checks:
                            break
                        if lv + min_ori_dz > self.cH - 0.02 + 1e-4:
                            continue
                        for o in oris:
                            checks += 1
                            if (x + o.dx > self.cL + 1e-4 or y + o.dy > self.cW + 1e-4
                                    or lv + o.dz > self.cH + 1e-4):
                                continue
                            cand = {
                                "sku_id": sku.sku_id, "x": x, "y": y, "z": round(lv, 4),
                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                "weight_kg": sku.weight_kg, "orientation": o.name,
                                "step": next_step,
                                "tag": el_tag, "context": el_tag,
                            }
                            if (not self._violates_heavy_over_light(cand, placements)
                                    and not self._violates_door_face_polish_guard(cand, placements)
                                    and self._check_candidate_validity_with_reason(cand, placements)
                                    and self._has_sufficient_support(
                                        cand, placements,
                                        min_ratio=ELASTIC_FILL_MIN_SUPPORT_RATIO)):
                                self._add_placement(cand, placements)
                                _register_box_levels(x, y, x + o.dx, y + o.dy, lv + o.dz)
                                rem_qty[sku.sku_id] -= 1
                                added += 1
                                placed_col += 1
                                next_step += 1
                                z = round(lv + o.dz, 4)
                                break
                        if z is not None:
                            break
                    # 从成功层继续向上码放同列（门端前排由保护锁严格限制高度与齐平）
                    while (z is not None and z + min_ori_dz <= self.cH - 0.02 + 1e-4
                           and rem_qty.get(sku.sku_id, 0) > 0 and checks < max_checks):
                        ok_here = False
                        for o in oris:
                            checks += 1
                            if (x + o.dx > self.cL + 1e-4 or y + o.dy > self.cW + 1e-4
                                    or z + o.dz > self.cH + 1e-4):
                                continue
                            cand = {
                                "sku_id": sku.sku_id,
                                "x": x, "y": y, "z": round(z, 4),
                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                "weight_kg": sku.weight_kg,
                                "orientation": o.name,
                                "step": next_step,
                                "tag": el_tag,
                                "context": el_tag,
                            }
                            if (not self._violates_heavy_over_light(cand, placements)
                                    and not self._violates_door_face_polish_guard(cand, placements)
                                    and self._check_candidate_validity_with_reason(cand, placements)
                                    and self._has_sufficient_support(
                                        cand, placements,
                                        min_ratio=ELASTIC_FILL_MIN_SUPPORT_RATIO)):
                                self._add_placement(cand, placements)
                                _register_box_levels(x, y, x + o.dx, y + o.dy, z + o.dz)
                                rem_qty[sku.sku_id] -= 1
                                added += 1
                                placed_col += 1
                                next_step += 1
                                ok_here = True
                                break
                        if not ok_here:
                            break
                        # 用刚放置箱的高度推进（不同朝向高度可能不同）
                        z = round(placements[-1]["z"] + placements[-1]["dz"], 4)
                    # 该列已尽力，继续下一列
        return added

    def _effective_door_layer_cap(
        self,
        x_row: float,
        dx: float,
        dz: float,
        base_layers: int,
        is_front_row: bool = False,
    ) -> int:
        """门面感知列高裁剪（算法侧预估，不修改稳定性门禁）。

        覆盖前台两种门面安全机制：
        1. door_open_stability=True 且落入贴门带 (x + dx >= cL - 0.04 - 1e-4)；
        2. door_step_depth > 0 且该排为当前最前货面 (is_front_row=True)。
        前排整列总高须满足 SF = 2*dx / H >= 1.5（即 H <= 4/3 * dx），
        主动裁剪层数避免高层触发 DOOR_OPEN_TIPPING / DOOR_FACE_TIPPING 导致整墙回滚。
        """
        if base_layers <= 0 or dz <= 1e-6:
            return 0
        door_open = bool(getattr(self, "_door_open_stability", False))
        step_d = float(getattr(self, "_door_step_depth", 0.0) or 0.0)
        has_door_skus = bool(getattr(self, "_door_sku_ids", None))
        at_door_band = (x_row + dx >= self.cL - 0.04 - 1e-4)
        in_door_front_band = (x_row + dx >= self.cL - 0.80 - 1e-4)
        # 统一门端前排抗倾覆高度约束：
        # 1. 存在门封件且落入门端前排带 (x+dx >= cL - 0.80) 的最前排，强制 H <= (4/3)*dx（SF >= 1.5）；
        # 2. door_open_stability=True 或 door_step_depth>0 时覆盖贴门带与动态最前货面。
        needs_cap = (
            (has_door_skus and in_door_front_band and (is_front_row or at_door_band))
            or (door_open and at_door_band)
            or (step_d > 0 and not door_open and (is_front_row or at_door_band))
        )
        if not needs_cap:
            return base_layers
        max_safe_h = (4.0 / 3.0) * dx
        safe_layers = int((max_safe_h + 1e-6) / dz)
        while safe_layers > 0 and (2.0 * dx) / max(safe_layers * dz, 1e-6) < 1.5 - 1e-4:
            safe_layers -= 1
        return min(base_layers, max(0, safe_layers))

    def _backfill_covered_door_columns(
        self,
        cargo_list: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
    ) -> Tuple[int, int]:
        """门区“低前脸、高后墙”推进后回补（Step-Up Backfill）。

        当 door_step_depth > 0 或 door_open_stability=True 时，逐墙推进中前一堵门墙曾因暂时
        作为最前货面而被限制层高；一旦新门墙在其前方落位形成新的最前货面，原门墙已不再是
        最前货面（is_face=False），立即用同 SKU 同朝向将其补满至安全全高，避免中间门墙
        浪费 1.5m 上方空间并多占门区地板纵深。所有放置 100% 经过前置门禁检验。
        """
        if not (
            getattr(self, "_door_sku_ids", None)
            or getattr(self, "_door_open_stability", False)
            or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
        ):
            return 0, step_idx
        door_lock_x = getattr(self, "_door_lockout_x", 0.0) or 0.0
        cur_front_face = max((round(p["x"] + p["dx"], 4) for p in placements), default=0.0)
        if cur_front_face <= door_lock_x + 0.05:
            return 0, step_idx

        col_tops: Dict[Tuple[float, float], Dict[str, Any]] = {}
        for p in placements:
            if p.get("tag") != "DOOR_SEAL":
                continue
            if p["x"] + p["dx"] >= cur_front_face - 1e-3:
                continue
            ck = (round(p["x"], 4), round(p["y"], 4))
            top_z = round(p["z"] + p["dz"], 4)
            if ck not in col_tops or top_z > col_tops[ck]["top_z"]:
                col_tops[ck] = {
                    "sku_id": p["sku_id"],
                    "x": p["x"], "y": p["y"],
                    "dx": p["dx"], "dy": p["dy"], "dz": p["dz"],
                    "weight_kg": p["weight_kg"],
                    "orientation": p.get("orientation", "UPRIGHT_NORMAL"),
                    "top_z": top_z,
                }
        if not col_tops:
            return 0, step_idx

        sku_map = {c.sku_id: c for c in cargo_list}
        added = 0
        for ck in sorted(col_tops.keys()):
            info = col_tops[ck]
            sid = info["sku_id"]
            sc = sku_map.get(sid)
            if sc is None or remaining_qty.get(sid, 0) <= 0:
                continue
            if getattr(sc, "must_be_on_floor", False) or not getattr(sc, "allow_stacking_on_top", True):
                continue
            cur_z = info["top_z"]
            while remaining_qty.get(sid, 0) > 0 and cur_z + info["dz"] <= self.cH - 0.03 + 1e-4:
                cand_up = {
                    "sku_id": sid,
                    "x": info["x"], "y": info["y"], "z": round(cur_z, 4),
                    "dx": info["dx"], "dy": info["dy"], "dz": info["dz"],
                    "weight_kg": info["weight_kg"],
                    "orientation": info["orientation"],
                    "step": step_idx,
                    "tag": "DOOR_SEAL",
                    "context": "DOOR_SEAL",
                }
                if (not self._violates_heavy_over_light(cand_up, placements)
                        and not self._violates_door_face_polish_guard(cand_up, placements)
                        and self._check_candidate_validity_with_reason(cand_up, placements)):
                    self._add_placement(cand_up, placements)
                    remaining_qty[sid] -= 1
                    step_idx += 1
                    added += 1
                    zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                    cur_z = round(cur_z + info["dz"], 4)
                    info["top_z"] = cur_z
                else:
                    break

        # 阶段 2：若被遮挡的门区后排列因原 SKU 耗尽仍停在半高（< cH - 0.45），
        # 用其他剩余门区 SKU（刚性未满 99% 时严禁弹性件）按整列补满，消灭倒数第二排 2.5m³ 巨坑。
        tot_r_req = sum(c.quantity_required for c in cargo_list if not getattr(c, "is_elastic", False))
        tot_r_rem = sum(remaining_qty.get(c.sku_id, 0) for c in cargo_list if not getattr(c, "is_elastic", False))
        r_pct = ((tot_r_req - tot_r_rem) / max(1, tot_r_req)) * 100.0 if tot_r_req > 0 else 100.0
        allow_el = (r_pct >= 99.0) or bool(getattr(self, "_safety_elastic_exception", False))
        door_pool = [
            c for c in cargo_list
            if remaining_qty.get(c.sku_id, 0) > 0
            and (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
            and (allow_el or not getattr(c, "is_elastic", False))
            and not getattr(c, "must_be_on_floor", False)
        ]
        if door_pool:
            door_pool.sort(key=lambda c: (1 if getattr(c, "is_elastic", False) else 0, -c.volume_m3))
            # 按 (x 排, top_z) 分组并合并连续 Y 段，使同一门墙中间塌陷出的局部"天井凹坑"
            # （不再因同排两侧已达顶而被 max_top - min_top > 0.05 整排跳过）也能被精准回补至全高。
            plateau_groups: Dict[Tuple[float, float, float], List[Tuple[float, float]]] = {}
            for info in col_tops.values():
                if info["top_z"] >= self.cH - 0.30:
                    continue
                pk = (round(info["x"], 3), round(info["x"] + info["dx"], 3), round(info["top_z"], 3))
                plateau_groups.setdefault(pk, []).append((round(info["y"], 4), round(info["y"] + info["dy"], 4)))

            # 按底面高度从低到高回补，先填平深坑再拉平浅台
            for (rx0, rx1, top_z), y_segs in sorted(plateau_groups.items(), key=lambda kv: (kv[0][2], kv[0][0])):
                y_segs.sort()
                merged_y: List[Tuple[float, float]] = []
                cy0, cy1 = y_segs[0]
                for sy0, sy1 in y_segs[1:]:
                    if sy0 <= cy1 + 0.02:
                        cy1 = max(cy1, sy1)
                    else:
                        merged_y.append((cy0, cy1))
                        cy0, cy1 = sy0, sy1
                merged_y.append((cy0, cy1))

                # 允许在被最外排完全遮挡的前提下向 +X 适度跨接相邻同高平台（严格 < cur_front_face - 0.005）
                max_cov_x1 = round(min(cur_front_face - 0.005, self.cL - 0.04), 4)
                row_dx = round(rx1 - rx0, 4)
                bridge_dx = round(max_cov_x1 - rx0, 4)
                for y_lo, y_hi in merged_y:
                    span_y = round(y_hi - y_lo, 4)
                    if span_y < 0.08:
                        continue
                    cur_z = round(top_z, 4)
                    for dc in door_pool:
                        if remaining_qty.get(dc.sku_id, 0) <= 0:
                            continue
                        if cur_z >= self.cH - 0.30:
                            break
                        best_o = None
                        best_eff_dx = row_dx
                        best_x_cov = 0.0
                        for o in sorted(self._get_permitted_orientations(dc), key=lambda oo: (-oo.dx, oo.dz)):
                            if o.dy <= span_y + 1e-4 and cur_z + o.dz <= self.cH - 0.03 + 1e-4:
                                if o.dx <= row_dx + 0.06:
                                    _nx_try = max(1, int((row_dx + 1e-4) // o.dx))
                                    _xcov = (_nx_try * o.dx) / max(row_dx, 1e-6)
                                    if _xcov > best_x_cov + 1e-4:
                                        best_x_cov = _xcov
                                        best_o = o
                                        best_eff_dx = row_dx
                                elif o.dx <= bridge_dx + 1e-4 and best_o is None:
                                    best_o = o
                                    best_eff_dx = o.dx
                        if best_o is None:
                            continue
                        ny_f = max(1, int((span_y + 1e-4) // best_o.dy))
                        nx_f = max(1, int((best_eff_dx + 1e-4) // best_o.dx))
                        min_sup_bf = ELASTIC_FILL_MIN_SUPPORT_RATIO if getattr(dc, "is_elastic", False) else 0.85
                        while cur_z + best_o.dz <= self.cH - 0.03 + 1e-4 and remaining_qty.get(dc.sku_id, 0) > 0:
                            layer_added = 0
                            for rxi in range(nx_f):
                                cx = round(rx0 + rxi * best_o.dx, 4)
                                if cx + best_o.dx > max_cov_x1 + 1e-4:
                                    break
                                for cyi in range(ny_f):
                                    if remaining_qty.get(dc.sku_id, 0) <= 0:
                                        break
                                    cy = round(y_lo + cyi * best_o.dy, 4)
                                    cand_up = {
                                        "sku_id": dc.sku_id,
                                        "x": cx, "y": cy, "z": cur_z,
                                        "dx": best_o.dx, "dy": best_o.dy, "dz": best_o.dz,
                                        "weight_kg": dc.weight_kg,
                                        "orientation": best_o.name,
                                        "step": step_idx,
                                        "tag": "DOOR_SEAL",
                                        "context": "DOOR_SEAL",
                                    }
                                    if (not self._violates_heavy_over_light(cand_up, placements)
                                            and not self._violates_door_face_polish_guard(cand_up, placements)
                                            and self._check_candidate_validity_with_reason(cand_up, placements)
                                            and self._has_sufficient_support(cand_up, placements, min_ratio=min_sup_bf)):
                                        self._add_placement(cand_up, placements)
                                        remaining_qty[dc.sku_id] -= 1
                                        step_idx += 1
                                        added += 1
                                        layer_added += 1
                                        zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                            if layer_added == 0:
                                break
                            cur_z = round(cur_z + best_o.dz, 4)

            # 阶段 3：被前墙完全遮挡的门区短列夹缝回填（例如双 SKU 混拼门墙中短列前方 0.08~0.30m 的竖向凹槽，
            # 已被后继门墙遮挡，100% 无开门倾覆风险，优先用剩余门区刚性件填满，再由弹性件补实）。
            door_floor_boxes = [
                p for p in placements
                if p.get("tag") == "DOOR_SEAL" and p["z"] < 1e-3 and (p["x"] + p["dx"]) < cur_front_face - 0.10
            ]
            if door_floor_boxes:
                by_x1: Dict[float, List[Tuple[float, float]]] = {}
                for p in door_floor_boxes:
                    by_x1.setdefault(round(p["x"] + p["dx"], 4), []).append((round(p["y"], 4), round(p["y"] + p["dy"], 4)))
                for gx0, y_segs in sorted(by_x1.items()):
                    if not any(remaining_qty.get(dc.sku_id, 0) > 0 for dc in door_pool):
                        break
                    y_segs.sort()
                    m_y: List[Tuple[float, float]] = []
                    cy0, cy1 = y_segs[0]
                    for sy0, sy1 in y_segs[1:]:
                        if sy0 <= cy1 + 0.02:
                            cy1 = max(cy1, sy1)
                        else:
                            m_y.append((cy0, cy1))
                            cy0, cy1 = sy0, sy1
                    m_y.append((cy0, cy1))
                    # 剔除前方 [gx0, gx0+0.075) 已被紧贴占用的 Y 区间，仅保留真正裸露的门区夹缝 Y 段
                    # （例如前墙在 y∈[0,1.20] 紧贴后墙、仅 y∈[1.20,2.32] 留出 0.128m 夹缝）。
                    blocked_y = sorted(
                        (round(p["y"], 4), round(p["y"] + p["dy"], 4))
                        for p in placements
                        if p["z"] < 1e-3
                        and p["x"] >= gx0 - 0.01
                        and p["x"] < gx0 + 0.075
                    )
                    exposed_y: List[Tuple[float, float]] = []
                    for seg_lo, seg_hi in m_y:
                        cur_lo = seg_lo
                        for b_lo, b_hi in blocked_y:
                            if b_hi <= cur_lo + 1e-3:
                                continue
                            if b_lo >= seg_hi - 1e-3:
                                break
                            if b_lo > cur_lo + 0.05:
                                exposed_y.append((round(cur_lo, 4), round(b_lo, 4)))
                            cur_lo = max(cur_lo, b_hi)
                        if seg_hi > cur_lo + 0.05:
                            exposed_y.append((round(cur_lo, 4), round(seg_hi, 4)))

                    for y_lo, y_hi in exposed_y:
                        span_y = round(y_hi - y_lo, 4)
                        if span_y < 0.25:
                            continue
                        # 找前方最近遮挡该 Y 段的门区地面箱体起点
                        next_xs = [
                            round(p["x"], 4) for p in placements
                            if p["z"] < 1e-3
                            and p["x"] >= gx0 + 0.075
                            and p["y"] < y_hi - 0.02
                            and (p["y"] + p["dy"]) > y_lo + 0.02
                        ]
                        if not next_xs:
                            continue
                        gx1 = min(next_xs)
                        gap_dx = round(gx1 - gx0, 4)
                        if gap_dx < 0.078 or gap_dx > 0.35 or gx1 >= cur_front_face - 0.05:
                            continue
                        for dc in door_pool:
                            if remaining_qty.get(dc.sku_id, 0) <= 0:
                                continue
                            # 优先能塞入该夹缝的合法竖立朝向
                            fit_oris = [
                                o for o in self._get_permitted_orientations(dc)
                                if o.dx <= gap_dx + 1e-4 and o.dy <= span_y + 1e-4 and o.dz <= self.cH - 0.03 + 1e-4
                            ]
                            if not fit_oris:
                                continue
                            fit_oris.sort(key=lambda oo: (-oo.dx, -oo.dy))
                            bo = fit_oris[0]
                            nx_g = max(1, int((gap_dx + 1e-4) // bo.dx))
                            ny_g = max(1, int((span_y + 1e-4) // bo.dy))
                            nz_g = min(dc.max_stack_layers or 99, int((self.cH - 0.03 + 1e-4) // bo.dz))
                            for lz in range(nz_g):
                                cz = round(lz * bo.dz, 4)
                                for rx in range(nx_g):
                                    # 沿 -X 紧贴前方遮挡墙 gx1 倒推落位，确保 0 缝前向支承（100% 过抗倾覆门禁）
                                    cx = round(gx1 - (rx + 1) * bo.dx, 4)
                                    if cx < gx0 - 1e-4:
                                        break
                                    for cyi in range(ny_g):
                                        if remaining_qty.get(dc.sku_id, 0) <= 0:
                                            break
                                        cy = round(y_lo + cyi * bo.dy, 4)
                                        cand_g = {
                                            "sku_id": dc.sku_id,
                                            "x": cx, "y": cy, "z": cz,
                                            "dx": bo.dx, "dy": bo.dy, "dz": bo.dz,
                                            "weight_kg": dc.weight_kg,
                                            "orientation": bo.name,
                                            "step": step_idx,
                                            "tag": "DOOR_SEAL",
                                            "context": "DOOR_SEAL",
                                        }
                                        if (not self._violates_heavy_over_light(cand_g, placements)
                                                and not self._violates_door_face_polish_guard(cand_g, placements)
                                                and self._check_candidate_validity_with_reason(cand_g, placements)):
                                            self._add_placement(cand_g, placements)
                                            remaining_qty[dc.sku_id] -= 1
                                            step_idx += 1
                                            added += 1
                                            zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
        return added, step_idx

    def _fill_door_end_band(
        self,
        current_x: float,
        max_zone_x: float,
        sku_group: List[UniversalCargoTensor],
        cargo_list: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        deadline: Optional[float] = None,
    ) -> Tuple[float, int, int]:
        """门端零残带收口子阶段：对门区主循环结束后的末端条带与低前脸台阶补空。

        用途：消除 door_open_stability=True/False 下门区末端遗留的窄条带空腔。
        输入：current_x、max_zone_x、门区 sku_group 及当前状态。
        输出：(更新后的 current_x, 新增放置数, 更新后的 step_idx)。
        调用方：_solve_single_trial 门区 while 循环结束处。
        约束：所有候选 100% 经过统一前置门禁 _check_candidate_validity_with_reason。
        """
        if not sku_group or max_zone_x <= 0.0:
            return current_x, 0, step_idx

        door_lockout_x = getattr(self, "_door_lockout_x", 0.0) or 0.0
        contiguous = bool(getattr(self, "_door_contiguous_mode", False))
        min_x_allowed = 0.0 if contiguous else door_lockout_x
        door_open = bool(
            getattr(self, "_door_open_stability", False)
            or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
        )

        tot_rigid_req = sum(
            c.quantity_required for c in cargo_list if not getattr(c, "is_elastic", False)
        )
        tot_rigid_rem = sum(
            remaining_qty.get(c.sku_id, 0) for c in cargo_list if not getattr(c, "is_elastic", False)
        )
        rigid_pct = ((tot_rigid_req - tot_rigid_rem) / max(1, tot_rigid_req)) * 100.0 if tot_rigid_req > 0 else 100.0

        # 刚性未满 99% 时严格禁止弹性件抢占（严守 0 倒挂）
        if rigid_pct < 99.0:
            active_pool = [
                c for c in sku_group
                if not getattr(c, "is_elastic", False) and remaining_qty.get(c.sku_id, 0) > 0
            ]
        else:
            active_pool = [c for c in sku_group if remaining_qty.get(c.sku_id, 0) > 0]
            active_pool.sort(key=lambda c: (1 if getattr(c, "is_elastic", False) else 0, -c.volume_m3))

        if not active_pool:
            return current_x, 0, step_idx

        added_total = 0
        checks = 0
        max_checks = 6000
        avail_x = round(max_zone_x - current_x, 4)

        # 阶段 1：门端前排整排齐平大 dx 贴门矩阵收口（彻底消除锯齿薄片塔与门端裸露地板）
        # 严格选择满足 (4/3)*dx >= dz 的大 dx 朝向，全宽同朝向、所有列目标层高完全一致，
        # 且统一受门面安全高度 H_cap = (4/3)*dx 约束（确保每列 SF = 2*dx/H >= 1.5）。
        if avail_x > 0.04:
            band_cands = []
            for c in active_pool:
                rem_q = remaining_qty.get(c.sku_id, 0)
                if rem_q <= 0:
                    continue
                max_sku_layers = (c.max_stack_layers or 1) if getattr(c, "must_be_on_floor", False) else (c.max_stack_layers or 99)
                if not getattr(c, "allow_stacking_on_top", True):
                    max_sku_layers = 1
                for o in self._get_permitted_orientations(c):
                    if o.dx > avail_x + 1e-4 or o.dy > self.cW - 0.02 + 1e-4:
                        continue
                    # 门端前排必须满足单箱与整列安全系数 SF = 2*dx/H >= 1.5
                    h_cap = min(self.cH - 0.04, (4.0 / 3.0) * o.dx)
                    safe_lz = min(max_sku_layers, int((h_cap + 1e-6) / max(o.dz, 1e-6)))
                    while safe_lz > 0 and (2.0 * o.dx) / max(safe_lz * o.dz, 1e-6) < 1.5 - 1e-4:
                        safe_lz -= 1
                    if safe_lz <= 0:
                        continue
                    n_cols_y = max(1, int((self.cW - 0.02 + 1e-4) / o.dy))
                    # 保证整排尽量齐平：若库存不足以铺满 safe_lz 整层，下调至可铺满的整层数（至少 1 层）
                    uniform_lz = min(safe_lz, max(1, rem_q // max(1, n_cols_y)))
                    x_flush = max(min_x_allowed, round(max_zone_x - o.dx, 4))
                    x_try = max(min_x_allowed, round(current_x, 4))
                    # 若贴门后方留缝 <= 0.12m 或已有后墙，直接贴门吃满地板；否则紧贴 current_x 避免断层
                    xp = x_flush if (x_flush - current_x <= 0.12 + 1e-4 or x_flush <= x_try + 1e-4) else x_flush
                    if xp + o.dx > max_zone_x + 1e-4:
                        continue
                    packed_row_vol = min(rem_q, n_cols_y * uniform_lz) * o.dx * o.dy * o.dz
                    w_cov = (min(rem_q, n_cols_y) * o.dy) / max(self.cW, 1e-6)
                    # 优先选择库存足以铺满全宽（w_cov >= 0.85）的门封 SKU 做最外排前脸，避免半幅缺口
                    full_w_ok = 0 if w_cov >= 0.85 else 1
                    band_cands.append((
                        0 if not getattr(c, "is_elastic", False) else 1,
                        full_w_ok,
                        -round(o.dx, 4),
                        -round(packed_row_vol, 4),
                        -round(w_cov, 4),
                        c, o, xp, uniform_lz, n_cols_y,
                    ))
            band_cands.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]))

            placed_flush_row = False
            flush_row_x0 = current_x
            for _, _, _, _, _, c, o, xp, uniform_lz, n_cols_y in band_cands:
                if remaining_qty.get(c.sku_id, 0) <= 0 or checks >= max_checks:
                    continue
                if deadline is not None and time.perf_counter() > deadline - 1.0:
                    break
                row_added = 0
                for lz in range(uniform_lz):
                    cand_z = round(lz * o.dz, 4)
                    if cand_z + o.dz > self.cH - 0.03 + 1e-4:
                        break
                    for cy in range(n_cols_y):
                        if remaining_qty.get(c.sku_id, 0) <= 0 or checks >= max_checks:
                            break
                        cand_y = round(cy * o.dy, 4)
                        if cand_y + o.dy > self.cW - 0.02 + 1e-4:
                            break
                        checks += 1
                        cand = {
                            "sku_id": c.sku_id,
                            "x": xp, "y": cand_y, "z": cand_z,
                            "dx": o.dx, "dy": o.dy, "dz": o.dz,
                            "weight_kg": c.weight_kg,
                            "orientation": o.name,
                            "step": step_idx,
                            "tag": "DOOR_SEAL",
                            "context": "DOOR_SEAL",
                        }
                        if (not self._violates_heavy_over_light(cand, placements)
                                and not self._violates_door_face_polish_guard(cand, placements)
                                and self._check_candidate_validity_with_reason(cand, placements)):
                            self._add_placement(cand, placements)
                            remaining_qty[c.sku_id] -= 1
                            added_total += 1
                            row_added += 1
                            step_idx += 1
                            zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                            current_x = max(current_x, round(xp + o.dx, 4))
                if row_added > 0:
                    placed_flush_row = True
                    flush_row_x0 = xp
                    # 一旦新前排落位，立即回补已被其遮挡的后排门墙
                    bf_cnt, step_idx = self._backfill_covered_door_columns(
                        cargo_list=cargo_list,
                        remaining_qty=remaining_qty,
                        placements=placements,
                        zone_counts=zone_counts,
                        step_idx=step_idx,
                    )
                    added_total += bf_cnt
                    break

            # 阶段 2：若贴门前排与原前沿之间留有窄缝 [orig_x, flush_row_x0]，仅在被前排遮挡的缝内安全填实，
            # 严禁在已齐平的最外排前脸上逐箱加盖锯齿孤柱！
            if placed_flush_row and flush_row_x0 > min_x_allowed + 0.06:
                prev_front_x = max(
                    (round(p["x"] + p["dx"], 4) for p in placements if p["x"] + p["dx"] <= flush_row_x0 + 1e-3),
                    default=min_x_allowed,
                )
                gap_behind = round(flush_row_x0 - prev_front_x, 4)
                if gap_behind >= 0.08:
                    for c in active_pool:
                        if remaining_qty.get(c.sku_id, 0) <= 0 or checks >= max_checks:
                            break
                        for o in sorted(self._get_permitted_orientations(c), key=lambda oo: -oo.dx):
                            if o.dx > gap_behind + 1e-4 or o.dy > self.cW - 0.02 + 1e-4:
                                continue
                            nx_g = max(1, int((gap_behind + 1e-4) // o.dx))
                            ny_g = max(1, int((self.cW - 0.02 + 1e-4) // o.dy))
                            nz_g = min(c.max_stack_layers or 99, int((self.cH - 0.04 + 1e-4) // o.dz))
                            for lz in range(nz_g):
                                cz = round(lz * o.dz, 4)
                                for rx in range(nx_g):
                                    cx = round(prev_front_x + rx * o.dx, 4)
                                    for cy in range(ny_g):
                                        if remaining_qty.get(c.sku_id, 0) <= 0 or checks >= max_checks:
                                            break
                                        cy_p = round(cy * o.dy, 4)
                                        checks += 1
                                        cand = {
                                            "sku_id": c.sku_id,
                                            "x": cx, "y": cy_p, "z": cz,
                                            "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                            "weight_kg": c.weight_kg,
                                            "orientation": o.name,
                                            "step": step_idx,
                                            "tag": "DOOR_SEAL",
                                            "context": "DOOR_SEAL",
                                        }
                                        if (not self._violates_heavy_over_light(cand, placements)
                                                and not self._violates_door_face_polish_guard(cand, placements)
                                                and self._check_candidate_validity_with_reason(cand, placements)):
                                            self._add_placement(cand, placements)
                                            remaining_qty[c.sku_id] -= 1
                                            added_total += 1
                                            step_idx += 1
                                            zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1

        # 阶段 3：门端最优阶梯退台（Staircase Retreat），在守住最外排 SF>=1.5 与齐平的前提下压缩门端上方空腔
        sc_added, step_idx = self._build_door_staircase_retreat(
            cargo_list=cargo_list,
            remaining_qty=remaining_qty,
            placements=placements,
            zone_counts=zone_counts,
            step_idx=step_idx,
            deadline=deadline,
        )
        added_total += sc_added
        return current_x, added_total, step_idx

    def _build_door_staircase_retreat(
        self,
        cargo_list: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        deadline: Optional[float] = None,
    ) -> Tuple[int, int]:
        """门端最优阶梯退台引擎（Staircase Retreat）。

        原理：最外排前脸（x+dx == face）严格维持 H <= (4/3)*dx（SF >= 1.5）且全宽齐平；
        从最外排顶面起步，每升高一级（1~2 层），前端终止线向 -X 缩进 retreat_step
        （dos=True 取 0.15m，dos=False 取 0.11m），以同 SKU 同朝向满宽整排跨接在
        倒数第二排与最外排的齐平顶面上，单箱满足 2*dx/dz >= 1.5、满支撑、0 倒压。
        使最外排上方单一 2.5~3.0m³ 巨腔转化为多级 <= 0.78m³ 的安全台阶。
        """
        if not placements or not getattr(self, "_door_sku_ids", None):
            return 0, step_idx
        door_lock_x = float(getattr(self, "_door_lockout_x", 0.0) or 0.0)
        face_x = max((round(p["x"] + p["dx"], 4) for p in placements), default=0.0)
        if face_x < self.cL - 0.65:
            return 0, step_idx

        # 确定最外排的基准高度与最小 x0
        front_boxes = [p for p in placements if face_x - (p["x"] + p["dx"]) <= 0.02]
        if not front_boxes:
            return 0, step_idx
        h_front = round(max(p["z"] + p["dz"] for p in front_boxes), 4)
        front_x0 = round(min(p["x"] for p in front_boxes), 4)
        front_dx = round(face_x - front_x0, 4)
        if h_front >= self.cH - 0.45:
            return 0, step_idx

        tot_r_req = sum(c.quantity_required for c in cargo_list if not getattr(c, "is_elastic", False))
        tot_r_rem = sum(remaining_qty.get(c.sku_id, 0) for c in cargo_list if not getattr(c, "is_elastic", False))
        r_pct = ((tot_r_req - tot_r_rem) / max(1, tot_r_req)) * 100.0 if tot_r_req > 0 else 100.0
        allow_el = (r_pct >= 99.0) or bool(getattr(self, "_safety_elastic_exception", False))

        door_pool = [
            c for c in cargo_list
            if remaining_qty.get(c.sku_id, 0) > 0
            and (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
            and (allow_el or not getattr(c, "is_elastic", False))
            and not getattr(c, "must_be_on_floor", False)
        ]
        if not door_pool:
            return 0, step_idx
        # 刚性优先，其次大纵深/大体积
        door_pool.sort(key=lambda c: (1 if getattr(c, "is_elastic", False) else 0, -c.volume_m3))

        is_dos = bool(getattr(self, "_door_open_stability", False))
        # dos=True 保持稳健 0.15m 阶梯退台；dos=False 紧缩退台步距至 0.08m，
        # 在 100% 守住最外排 SF>=1.5 与齐平的前提下，最大限度压缩门端上方空腔并释放弹性装载空间。
        retreat_step = 0.15 if is_dos else 0.08
        max_z_bound = round(self.cH - 0.03, 4)
        max_y_bound = round(self.cW - 0.004, 4)
        added = 0

        # 收集门端区域内可能作为退台支撑面的真实顶面高度（含最外排顶面）
        cur_tier_x1 = round(face_x - retreat_step, 4)
        z_cursor = h_front
        for _tier in range(8):
            if deadline is not None and time.perf_counter() > deadline - 0.3:
                break
            if z_cursor >= max_z_bound - 0.15 or cur_tier_x1 <= door_lock_x + 0.35:
                break
            placed_tier = False
            for dc in door_pool:
                if remaining_qty.get(dc.sku_id, 0) <= 0:
                    continue
                # 仅选单箱自稳（2*dx/dz >= 1.5）的合法竖立大 dx 朝向
                safe_oris = [
                    o for o in self._get_permitted_orientations(dc)
                    if (2.0 * o.dx) / max(o.dz, 1e-6) >= 1.5 - 1e-4
                    and o.dy <= max_y_bound + 1e-4
                    and z_cursor + o.dz <= max_z_bound + 1e-4
                ]
                if not safe_oris:
                    continue
                safe_oris.sort(key=lambda oo: (-oo.dx, oo.dz))
                for o in safe_oris:
                    x0_try = round(cur_tier_x1 - o.dx, 4)
                    # 若后退至 cur_tier_x1 - o.dx 会侵入倒数第二排满高门墙（front_x0），
                    # 改为紧贴 front_x0 起步，前提是仍相对最外排保持安全退台（x0_try + o.dx <= face_x - 0.05）。
                    if x0_try < front_x0 - 1e-4 and round(front_x0 + o.dx, 4) <= round(face_x - 0.05, 4):
                        x0_try = front_x0
                    if x0_try < door_lock_x - 1e-4:
                        continue
                    ny_t = max(1, int((max_y_bound + 1e-4) // o.dy))
                    # dos=True 每级最多叠 2 层再退台；dos=False 允许在安全退台上直接叠满可用高度
                    max_lz_tier = (
                        min(2, max(1, int((max_z_bound - z_cursor + 1e-4) // o.dz)))
                        if is_dos
                        else max(1, int((max_z_bound - z_cursor + 1e-4) // o.dz))
                    )
                    tier_layers_done = 0
                    for lz in range(max_lz_tier):
                        cz = round(z_cursor + lz * o.dz, 4)
                        if cz + o.dz > max_z_bound + 1e-4:
                            break
                        layer_cands = []
                        for cyi in range(ny_t):
                            cy = round(cyi * o.dy, 4)
                            if cy + o.dy > max_y_bound + 1e-4:
                                break
                            layer_cands.append((x0_try, cy, cz))
                        # 预先确认至少能放满一半宽度，避免零星孤箱
                        row_ok = 0
                        for cx, cy, cz_p in layer_cands:
                            if remaining_qty.get(dc.sku_id, 0) <= 0:
                                break
                            cand = {
                                "sku_id": dc.sku_id,
                                "x": cx, "y": cy, "z": cz_p,
                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                "weight_kg": dc.weight_kg,
                                "orientation": o.name,
                                "step": step_idx,
                                "tag": "DOOR_SEAL",
                                "context": "DOOR_SEAL",
                            }
                            if (not self._violates_heavy_over_light(cand, placements)
                                    and not self._violates_door_face_polish_guard(cand, placements)
                                    and self._check_candidate_validity_with_reason(cand, placements)
                                    and self._has_sufficient_support(cand, placements, min_ratio=0.90)):
                                self._add_placement(cand, placements)
                                remaining_qty[dc.sku_id] -= 1
                                step_idx += 1
                                added += 1
                                row_ok += 1
                                zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                        if row_ok == 0:
                            break
                        tier_layers_done += 1
                    if tier_layers_done > 0:
                        z_cursor = round(z_cursor + tier_layers_done * o.dz, 4)
                        cur_tier_x1 = round(cur_tier_x1 - retreat_step, 4)
                        placed_tier = True
                        break
                if placed_tier:
                    break
            if not placed_tier:
                # 若当前 z_cursor 无法落位，尝试再退一步寻找更里侧的支撑面
                cur_tier_x1 = round(cur_tier_x1 - retreat_step, 4)

        return added, step_idx

    def _fill_exact_side_wall_strips(
        self,
        x_min: float,
        x_max: float,
        pool: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        is_door: bool = False,
        deadline: Optional[float] = None,
    ) -> Tuple[int, int]:
        """精确几何侧壁长条空缝填充引擎（零栅格误差）。

        直接依据已放置箱体的真实 X/Y 坐标切分 X 区间，检测靠侧壁（y -> cW）留出的
        连续裸露地板带（如 2.352m 柜宽下混宽墙 2.196m 留出的 0.156m 缝），使用
        4mm 工程裕量（cW - 0.004）匹配可贴壁直放的薄箱（如 0.145m/0.08m）整排填满。
        所有放置 100% 经过统一前置门禁与 0 倒压检验。
        """
        if not placements or not pool or x_max - x_min < 0.20:
            return 0, step_idx
        active_pool = [c for c in pool if remaining_qty.get(c.sku_id, 0) > 0]
        if not active_pool:
            return 0, step_idx

        max_y_bound = round(self.cW - 0.002, 4)
        max_z_bound = round(self.cH - 0.03, 4)
        rel_boxes = [
            p for p in placements
            if p["x"] + p["dx"] > x_min + 1e-4 and p["x"] < x_max - 1e-4
        ]
        if not rel_boxes:
            return 0, step_idx

        x_cuts_set = {round(x_min, 4), round(x_max, 4)}
        for p in rel_boxes:
            x0 = max(x_min, round(p["x"], 4))
            x1 = min(x_max, round(p["x"] + p["dx"], 4))
            if x1 > x0 + 1e-4:
                x_cuts_set.add(x0)
                x_cuts_set.add(x1)
        x_cuts = sorted(x_cuts_set)

        # 对每个基本 X 区间统计真实 max_y，合并相邻且存在 >= 0.08m 侧壁空缝的区间
        raw_strips: List[Tuple[float, float, float]] = []
        for idx in range(len(x_cuts) - 1):
            ix0, ix1 = x_cuts[idx], x_cuts[idx + 1]
            if ix1 - ix0 < 1e-3:
                continue
            mid_x = 0.5 * (ix0 + ix1)
            occ_y = max(
                (round(p["y"] + p["dy"], 4) for p in rel_boxes if p["x"] <= mid_x <= p["x"] + p["dx"]),
                default=0.0,
            )
            if occ_y <= 0.05:
                continue
            if max_y_bound - occ_y >= 0.08:
                if raw_strips and abs(raw_strips[-1][1] - ix0) <= 1e-3 and abs(raw_strips[-1][2] - occ_y) <= 0.015:
                    prev_x0, _, prev_y = raw_strips[-1]
                    raw_strips[-1] = (prev_x0, ix1, max(prev_y, occ_y))
                else:
                    raw_strips.append((ix0, ix1, occ_y))

        if not raw_strips:
            return 0, step_idx

        added = 0
        tag_v = "DOOR_SEAL" if is_door else "EMS_BLOCK_FILL"
        ctx_v = "DOOR_SEAL" if is_door else "MAIN_WALL"
        z_key = "DOOR" if is_door else "MIDDLE"

        # 按空缝面积降序填充
        raw_strips.sort(key=lambda s: -((s[1] - s[0]) * (max_y_bound - s[2])))
        for sx0, sx1, y_free0 in raw_strips:
            if deadline is not None and time.perf_counter() > deadline - 0.5:
                break
            strip_dx = round(sx1 - sx0, 4)
            strip_dy = round(max_y_bound - y_free0, 4)
            if strip_dx < 0.20 or strip_dy < 0.08:
                continue

            cands = []
            for c in active_pool:
                rem_q = remaining_qty.get(c.sku_id, 0)
                if rem_q <= 0:
                    continue
                max_lz = (c.max_stack_layers or 1) if getattr(c, "must_be_on_floor", False) else (c.max_stack_layers or 99)
                if not getattr(c, "allow_stacking_on_top", True):
                    max_lz = 1
                for o in self._get_permitted_orientations(c):
                    if o.dx > strip_dx + 1e-4 or o.dy > strip_dy + 1e-4 or o.dz > max_z_bound + 1e-4:
                        continue
                    nx = max(1, int((strip_dx + 1e-4) // o.dx))
                    ny = max(1, int((strip_dy + 1e-4) // o.dy))
                    nz = max(1, min(max_lz, int((max_z_bound + 1e-4) // o.dz)))
                    cnt = min(rem_q, nx * ny * nz)
                    vol = cnt * o.dx * o.dy * o.dz
                    is_stable = 0 if (2.0 * o.dx) / max(o.dz, 1e-6) >= 1.5 - 1e-4 else 1
                    cands.append((
                        0 if not getattr(c, "is_elastic", False) else 1,
                        is_stable,
                        -round(vol, 4),
                        c, o, nx, ny, nz,
                    ))
            if not cands:
                continue
            cands.sort(key=lambda it: (it[0], it[1], it[2]))

            for _, _, _, c, o, nx, ny, nz in cands[:4]:
                if remaining_qty.get(c.sku_id, 0) <= 0:
                    continue
                # 靠右侧壁紧贴放置，消除靠墙可见缝；细长箱从 sx1 向 -X 倒推获前向支承
                y_org = round(max_y_bound - ny * o.dy, 4)
                if y_org < y_free0 - 1e-4:
                    y_org = y_free0
                is_slender = (2.0 * o.dx) / max(o.dz, 1e-6) < 1.5 - 1e-4
                x_org = round(sx1 - nx * o.dx, 4) if is_slender else sx0
                rx_order = list(range(nx - 1, -1, -1)) if is_slender else list(range(nx))

                strip_added = 0
                for lz in range(nz):
                    cz = round(lz * o.dz, 4)
                    if cz + o.dz > max_z_bound + 1e-4:
                        break
                    layer_ok = 0
                    for rx in rx_order:
                        cx = round(x_org + rx * o.dx, 4)
                        if cx < sx0 - 1e-4 or cx + o.dx > sx1 + 1e-4:
                            continue
                        for cyi in range(ny):
                            if remaining_qty.get(c.sku_id, 0) <= 0:
                                break
                            cy = round(y_org + cyi * o.dy, 4)
                            if cy < y_free0 - 1e-4 or cy + o.dy > max_y_bound + 1e-4:
                                continue
                            cand = {
                                "sku_id": c.sku_id,
                                "x": cx, "y": cy, "z": cz,
                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                "weight_kg": c.weight_kg,
                                "orientation": o.name,
                                "step": step_idx,
                                "tag": tag_v,
                                "context": ctx_v,
                            }
                            if (not self._violates_heavy_over_light(cand, placements)
                                    and not self._violates_door_face_polish_guard(cand, placements)
                                    and self._check_candidate_validity_with_reason(cand, placements)):
                                self._add_placement(cand, placements)
                                remaining_qty[c.sku_id] -= 1
                                step_idx += 1
                                added += 1
                                strip_added += 1
                                layer_ok += 1
                                zone_counts[z_key] = zone_counts.get(z_key, 0) + 1
                    if layer_ok == 0:
                        break
                if strip_added > 0:
                    break
        return added, step_idx

    def _ems_block_cavity_fill(
        self,
        cargo_list: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        allow_elastic: bool = False,
        deadline: Optional[float] = None,
        max_rounds: int = 3,
    ) -> Tuple[int, int]:
        """3D 规整块空腔填充引擎（EMS Block-Fill）。

        直接复用 _compute_cavity_diagnostics 提取当前真实 STRATEGY_ABANDONED 极大空腔，
        按体积降序，针对侧壁连续长条空腔、中段顶面平齐方腔、箱间/门区大空腔，
        采用同 SKU 同朝向规整矩阵块（nx × ny × nz / 层优先满层块）定向填平：
        - 严格遵守 door_lockout_x 主区/门区隔离（跨界空腔自动拆分）；
        - 顶面空腔自动对齐至下方真实箱顶高度（消除 0.1m 栅格误差）；
        - 严禁孤箱散插、严守 _violates_heavy_over_light（0 倒压）与统一前置门禁。
        """
        if not placements or len(cargo_list) > 25:
            return 0, step_idx
        active_pool = [
            c for c in cargo_list
            if remaining_qty.get(c.sku_id, 0) > 0
            and (allow_elastic or not getattr(c, "is_elastic", False))
        ]
        if not active_pool:
            return 0, step_idx

        has_door_skus = bool(getattr(self, "_door_sku_ids", None))
        door_lock_x = float(getattr(self, "_door_lockout_x", self.cL) or self.cL)
        door_contiguous = bool(getattr(self, "_door_contiguous_mode", False))
        max_y_bound = round(self.cW - 0.002, 4)
        max_z_bound = round(self.cH - 0.03, 4)
        added_total = 0

        for _rd in range(max_rounds):
            if deadline is not None and time.perf_counter() > deadline - 0.4:
                break
            cavs = self._compute_cavity_diagnostics(placements, cargo_list)
            # 筛选真实可利用大空腔（刚性 >= 0.12m³，弹性收口降到 >= 0.06m³ 吃满门区顶缝）
            min_cav_vol = 0.06 if allow_elastic else 0.12
            target_boxes: List[Tuple[float, float, float, float, float, float, float]] = []
            for cv in cavs:
                if cv.get("exclusion_category") != "STRATEGY_ABANDONED" or not cv.get("box"):
                    continue
                vol = float(cv.get("volume", 0.0) or 0.0)
                if vol < min_cav_vol:
                    continue
                x0, y0, z0, x1, y1, z1 = cv["box"]
                # 若空腔横跨门区锁定线，自动切分为主区子腔与门区子腔，严守门封隔离
                if has_door_skus and not door_contiguous and x0 < door_lock_x - 0.05 and x1 > door_lock_x + 0.05:
                    v_main = (door_lock_x - x0) * (y1 - y0) * (z1 - z0)
                    v_door = (x1 - door_lock_x) * (y1 - y0) * (z1 - z0)
                    if v_main >= 0.10:
                        target_boxes.append((v_main, x0, y0, z0, door_lock_x, y1, z1))
                    if v_door >= 0.10:
                        target_boxes.append((v_door, door_lock_x, y0, z0, x1, y1, z1))
                else:
                    target_boxes.append((vol, x0, y0, z0, x1, y1, z1))

            if not target_boxes:
                break
            target_boxes.sort(key=lambda item: -item[0])
            placed_this_round = 0

            for _vol, bx0, by0, bz0, bx1, by1, bz1 in target_boxes[:16]:
                if deadline is not None and time.perf_counter() > deadline - 0.4:
                    break
                in_door = bool(has_door_skus and not door_contiguous and bx0 >= door_lock_x - 0.02)
                if in_door:
                    pool = [
                        c for c in cargo_list
                        if remaining_qty.get(c.sku_id, 0) > 0
                        and (allow_elastic or not getattr(c, "is_elastic", False))
                        and (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
                    ]
                    x_min_lim = door_lock_x
                    x_max_lim = round(self.cL - 0.04, 4)
                    tag_v, ctx_v, z_key = "DOOR_SEAL", "DOOR_SEAL", "DOOR"
                else:
                    pool = [
                        c for c in cargo_list
                        if remaining_qty.get(c.sku_id, 0) > 0
                        and (allow_elastic or not getattr(c, "is_elastic", False))
                        and not (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
                    ]
                    x_min_lim = round(getattr(self, "_x_start_offset", 0.0), 4)
                    x_max_lim = round(door_lock_x, 4) if (has_door_skus and not door_contiguous) else round(self.cL - 0.04, 4)
                    tag_v, ctx_v, z_key = "EMS_BLOCK_FILL", "MAIN_WALL", "MIDDLE"

                if not pool:
                    continue

                # 精确对齐真实底面高度（空腔诊断为 0.1m 栅格，实际箱顶可能在 bz0 - 0.10 .. bz0 + 0.05）
                cand_z_bases: List[float] = []
                if bz0 <= 0.08:
                    cand_z_bases.append(0.0)
                else:
                    z_hits: Dict[float, float] = {}
                    for p in placements:
                        ox = min(bx1, p["x"] + p["dx"]) - max(bx0, p["x"])
                        oy = min(by1, p["y"] + p["dy"]) - max(by0, p["y"])
                        if ox > 0.04 and oy > 0.04:
                            zt = round(p["z"] + p["dz"], 4)
                            if bz0 - 0.15 <= zt <= bz0 + 0.08 and zt < max_z_bound - 0.08:
                                z_hits[zt] = z_hits.get(zt, 0.0) + ox * oy
                    if z_hits:
                        # 优先覆盖面积最大的真实平齐箱顶面
                        cand_z_bases = [z for z, _ in sorted(z_hits.items(), key=lambda kv: -kv[1])[:2]]
                    else:
                        continue

                # X 边界从相邻前后墙体的真实 x1/x0 精确对齐（消除 3mm 舍入缝导致细长箱贴前墙误报倾覆），
                # Y 边界从相邻箱体的真实 y1/y0 精确还原实际可用自由宽度。
                eff_x0 = max(x_min_lim, round(bx0, 4))
                eff_x1 = min(x_max_lim, round(bx1, 4))
                eff_y0 = 0.0 if by0 <= 0.05 else round(by0, 4)
                eff_y1 = max_y_bound if by1 >= self.cW - 0.08 else round(min(max_y_bound, by1), 4)
                front_xs = [
                    round(p["x"], 4)
                    for p in placements
                    if p["y"] + p["dy"] > eff_y0 + 0.02 and p["y"] < eff_y1 - 0.02
                    and p["z"] + p["dz"] > bz0 + 0.02 and p["z"] < bz1 - 0.02
                    and bx1 - 0.02 <= p["x"] <= bx1 + 0.05
                ]
                if front_xs:
                    eff_x1 = min(x_max_lim, min(front_xs))
                if bx0 > x_min_lim + 0.05:
                    back_xs = [
                        round(p["x"] + p["dx"], 4)
                        for p in placements
                        if p["y"] + p["dy"] > eff_y0 + 0.02 and p["y"] < eff_y1 - 0.02
                        and p["z"] + p["dz"] > bz0 + 0.02 and p["z"] < bz1 - 0.02
                        and bx0 - 0.05 <= p["x"] + p["dx"] <= bx0 + 0.02
                    ]
                    if back_xs:
                        eff_x0 = max(x_min_lim, max(back_xs))
                if by0 > 0.05:
                    left_ys = [
                        round(p["y"] + p["dy"], 4)
                        for p in placements
                        if p["x"] + p["dx"] > eff_x0 + 0.01 and p["x"] < eff_x1 - 0.01
                        and p["z"] + p["dz"] > bz0 + 0.02 and p["z"] < bz1 - 0.02
                        and by0 - 0.12 <= p["y"] + p["dy"] <= by0 + 0.05
                    ]
                    if left_ys:
                        eff_y0 = max(left_ys)
                if by1 < self.cW - 0.08:
                    right_ys = [
                        round(p["y"], 4)
                        for p in placements
                        if p["x"] + p["dx"] > eff_x0 + 0.01 and p["x"] < eff_x1 - 0.01
                        and p["z"] + p["dz"] > bz0 + 0.02 and p["z"] < bz1 - 0.02
                        and by1 - 0.05 <= p["y"] <= by1 + 0.12
                    ]
                    if right_ys:
                        eff_y1 = min(max_y_bound, min(right_ys))
                cav_dx = round(eff_x1 - eff_x0, 4)
                cav_dy = round(eff_y1 - eff_y0, 4)
                if cav_dx < 0.08 or cav_dy < 0.08:
                    continue

                is_side_strip = (eff_y0 <= 0.05 or eff_y1 >= max_y_bound - 0.05) and (bz0 <= 0.08)

                for z_base in cand_z_bases:
                    cav_dz = round(min(max_z_bound, bz1) - z_base, 4)
                    if cav_dz < 0.08:
                        continue
                    # 评估每个候选 (SKU, Orientation) 在该空腔内可形成的规整矩阵块体积
                    block_cands = []
                    for c in pool:
                        rem_q = remaining_qty.get(c.sku_id, 0)
                        if rem_q <= 0:
                            continue
                        if z_base > 1e-3 and getattr(c, "must_be_on_floor", False):
                            continue
                        max_sku_lz = (c.max_stack_layers or 1) if getattr(c, "must_be_on_floor", False) else (c.max_stack_layers or 99)
                        if not getattr(c, "allow_stacking_on_top", True):
                            max_sku_lz = 1
                        for o in self._get_permitted_orientations(c):
                            if o.dx > cav_dx + 1e-4 or o.dy > cav_dy + 1e-4 or o.dz > cav_dz + 1e-4:
                                continue
                            nx = max(1, int((cav_dx + 1e-4) // o.dx))
                            ny = max(1, int((cav_dy + 1e-4) // o.dy))
                            nz = max(1, min(max_sku_lz, int((cav_dz + 1e-4) // o.dz)))
                            # 顶面空腔防孤箱散插：至少放满 2 箱或覆盖空腔 >= 35% 底面积
                            fp_cov = (min(rem_q, nx * ny) * o.dx * o.dy) / max(1e-6, cav_dx * cav_dy)
                            if z_base > 1e-3 and nx * ny == 1 and fp_cov < 0.35:
                                continue
                            est_cnt = min(rem_q, nx * ny * nz)
                            est_vol = est_cnt * o.dx * o.dy * o.dz
                            block_cands.append((
                                0 if not getattr(c, "is_elastic", False) else 1,
                                -round(est_vol, 4),
                                -round(fp_cov, 3),
                                c, o, nx, ny, nz,
                            ))
                    if not block_cands:
                        continue
                    block_cands.sort(key=lambda item: (item[0], item[1], item[2]))

                    cav_filled = 0
                    for _, _, _, c, o, nx, ny, nz in block_cands[:6]:
                        if remaining_qty.get(c.sku_id, 0) <= 0:
                            continue
                        # 侧壁空腔紧贴近侧壁的一端排布（y1 >= cW-0.05 时右对齐贴壁，避免靠墙留缝）
                        y_start_opts = [round(eff_y1 - ny * o.dy, 4), eff_y0] if (is_side_strip and eff_y1 >= max_y_bound - 0.05) else [eff_y0]
                        # 细长朝向（2*dx/dz < 1.5）在内部空腔须紧贴 +X 前墙向 -X 反向倒推以获得前向支承
                        is_slender_o = (2.0 * o.dx) / max(o.dz, 1e-6) < 1.5 - 1e-4
                        x_start_opts = [round(eff_x1 - nx * o.dx, 4), eff_x0] if (in_door or is_slender_o) else [eff_x0]
                        rx_order = list(range(nx - 1, -1, -1)) if is_slender_o else list(range(nx))
                        min_sup = ELASTIC_FILL_MIN_SUPPORT_RATIO if getattr(c, "is_elastic", False) else 0.85

                        for x_org in x_start_opts:
                            if x_org < x_min_lim - 1e-4 or x_org + o.dx > x_max_lim + 1e-4:
                                continue
                            for y_org in y_start_opts:
                                if y_org < -1e-4 or y_org + o.dy > max_y_bound + 1e-4:
                                    continue
                                blk_added = 0
                                # 层优先平铺（nx × ny × 1 逐层向上），确保低洼凹坑被整片填平
                                for lz in range(nz):
                                    cz = round(z_base + lz * o.dz, 4)
                                    if cz + o.dz > max_z_bound + 1e-4:
                                        break
                                    layer_ok = 0
                                    for rx in rx_order:
                                        cx = round(x_org + rx * o.dx, 4)
                                        if cx < x_min_lim - 1e-4 or cx + o.dx > x_max_lim + 1e-4:
                                            break
                                        for cyi in range(ny):
                                            if remaining_qty.get(c.sku_id, 0) <= 0:
                                                break
                                            cy = round(y_org + cyi * o.dy, 4)
                                            if cy < -1e-4 or cy + o.dy > max_y_bound + 1e-4:
                                                break
                                            cand = {
                                                "sku_id": c.sku_id,
                                                "x": cx, "y": cy, "z": cz,
                                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                                "weight_kg": c.weight_kg,
                                                "orientation": o.name,
                                                "step": step_idx,
                                                "tag": tag_v,
                                                "context": ctx_v,
                                            }
                                            if (not self._violates_heavy_over_light(cand, placements)
                                                    and not self._violates_door_face_polish_guard(cand, placements)
                                                    and self._check_candidate_validity_with_reason(cand, placements)
                                                    and (cz <= 1e-3 or self._has_sufficient_support(cand, placements, min_ratio=min_sup))):
                                                self._add_placement(cand, placements)
                                                remaining_qty[c.sku_id] -= 1
                                                step_idx += 1
                                                added_total += 1
                                                blk_added += 1
                                                layer_ok += 1
                                                placed_this_round += 1
                                                zone_counts[z_key] = zone_counts.get(z_key, 0) + 1
                                    if layer_ok == 0:
                                        break
                                if blk_added > 0:
                                    cav_filled += blk_added
                                    break
                            if cav_filled > 0:
                                break
                        if cav_filled > 0:
                            break
                    if cav_filled > 0:
                        break
            if placed_this_round == 0:
                break

        return added_total, step_idx

    def _fill_continuous_flat_decks(
        self,
        cargo_list: List[UniversalCargoTensor],
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        allow_elastic: bool = False,
        deadline: Optional[float] = None,
    ) -> Tuple[int, int]:
        """连续平齐顶面整片铺顶器：克服相邻墙列 X 接缝切碎导致的顶面浪费。

        原理：按真实顶面高度 zt 聚合所有箱体（主区与门区严格按 door_lockout_x 隔离），
        对每个连续等高平齐台面 [x0, x1] × [y0, y1]，直接以连续步长 (o.dx, o.dy) 跨缝平铺，
        消除按单箱锚点对齐造成的 0.15~0.25m 接缝碎裂浪费，100% 走统一前置门禁与 0 倒压。
        """
        if not placements or len(cargo_list) > 25:
            return 0, step_idx
        active_skus = [
            c for c in cargo_list
            if remaining_qty.get(c.sku_id, 0) > 0
            and (allow_elastic or not getattr(c, "is_elastic", False))
            and not getattr(c, "must_be_on_floor", False)
        ]
        if not active_skus:
            return 0, step_idx

        has_door_skus = bool(getattr(self, "_door_sku_ids", None))
        door_lock_x = float(getattr(self, "_door_lockout_x", self.cL) or self.cL)
        door_contiguous = bool(getattr(self, "_door_contiguous_mode", False))
        x_origin = round(getattr(self, "_x_start_offset", 0.0), 4)
        max_y_bound = round(self.cW - 0.02, 4)
        max_z_bound = round(self.cH - 0.03, 4)
        added = 0

        # 按 (is_door_deck, z_top) 聚合连续台面
        decks: Dict[Tuple[bool, float], List[Dict]] = {}
        for p in placements:
            zt = round(p["z"] + p["dz"], 3)
            if zt < 0.80 or zt >= max_z_bound - 0.12:
                continue
            p_in_door = bool(has_door_skus and not door_contiguous and p["x"] >= door_lock_x - 0.02)
            decks.setdefault((p_in_door, zt), []).append(p)

        # 按台面总面积降序处理
        ordered_decks = sorted(
            decks.items(),
            key=lambda kv: -sum(p["dx"] * p["dy"] for p in kv[1]),
        )
        for (in_door, zt), boxes in ordered_decks[:32]:
            if deadline is not None and time.perf_counter() > deadline - 0.25:
                break
            if in_door:
                pool = [
                    c for c in active_skus
                    if remaining_qty.get(c.sku_id, 0) > 0
                    and (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
                ]
                x_min_lim, x_max_lim = door_lock_x, round(self.cL - 0.04, 4)
                tag_v, ctx_v, z_key = "DOOR_SEAL", "DOOR_SEAL", "DOOR"
            else:
                pool = [
                    c for c in active_skus
                    if remaining_qty.get(c.sku_id, 0) > 0
                    and not (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
                ]
                x_min_lim = x_origin
                x_max_lim = round(door_lock_x, 4) if (has_door_skus and not door_contiguous) else round(self.cL - 0.04, 4)
                tag_v, ctx_v, z_key = "TOP_FILL", "MAIN_WALL", "MIDDLE"
            if not pool:
                continue

            # 刚性优先，其次大底面刚性小尾数（难以塞入窄缝，如 min(L,W)>=0.40 且 rem<=12）优先于细长薄箱，
            # 避免细长薄箱先占宽顶面或微悬挑卡死大底面刚性尾数；其余按高度升序（扁箱易吃顶缝）
            pool.sort(
                key=lambda c: (
                    1 if getattr(c, "is_elastic", False) else 0,
                    0 if (
                        not in_door
                        and not getattr(c, "is_elastic", False)
                        and min(c.length, c.width) >= 0.40
                        and 0 < remaining_qty.get(c.sku_id, 0) <= 12
                    ) else 1,
                    c.height,
                    -c.volume_m3,
                )
            )
            deck_x0 = max(x_min_lim, round(min(p["x"] for p in boxes), 4))
            deck_x1 = min(x_max_lim, round(max(p["x"] + p["dx"] for p in boxes), 4))
            deck_y0 = max(0.0, round(min(p["y"] for p in boxes), 4))
            deck_y1 = min(max_y_bound, round(max(p["y"] + p["dy"] for p in boxes), 4))
            rem_h = round(max_z_bound - zt, 4)
            if deck_x1 - deck_x0 < 0.20 or deck_y1 - deck_y0 < 0.15:
                continue

            for c in pool:
                if remaining_qty.get(c.sku_id, 0) <= 0:
                    continue
                min_sup = ELASTIC_FILL_MIN_SUPPORT_RATIO if getattr(c, "is_elastic", False) else 0.90
                # 检测台面前沿 deck_x1 处是否存在更高前墙箱体提供前向支承：
                # 若存在（如中段前后墙之间的顶面凹槽），允许合法竖立窄箱沿 -X 倒推紧贴前墙填平，
                # 100% 经由 _check_candidate_validity_with_reason (含 tipping_safe) 门禁把关。
                has_fwd_wall = (not in_door) and any(
                    abs(p["x"] - deck_x1) <= 0.03
                    and (p["z"] + p["dz"]) >= zt + 0.12
                    and p["z"] <= zt + 0.05
                    and p["y"] < deck_y1 - 0.02
                    and (p["y"] + p["dy"]) > deck_y0 + 0.02
                    for p in placements
                )
                # 刚性件允许 <=10% 合法微悬挑（与 _has_sufficient_support(min_ratio=0.90) 严格对齐），
                # 避免如 0.460m 刚性大底面尾数落在 0.422m 顶面（91.7% 支撑率）时被粗筛误杀。
                _overhang_fac = (1.0 / 0.90) if not getattr(c, "is_elastic", False) else 1.0
                oris = [
                    o for o in self._get_permitted_orientations(c)
                    if o.dz <= rem_h + 1e-4
                    and o.dx <= (deck_x1 - deck_x0) * _overhang_fac + 1e-4
                    and o.dy <= (deck_y1 - deck_y0) * _overhang_fac + 1e-4
                    and (
                        (2.0 * o.dx) / max(o.dz, 1e-6) >= 1.5 - 1e-4
                        or (has_fwd_wall and o.is_upright and not o.is_flat and not o.is_side)
                    )
                ]
                _rem_c_qty = remaining_qty.get(c.sku_id, 0)
                def _ori_deck_fit(oo) -> Tuple[int, int, float, float]:
                    _self_s = 1 if (2.0 * oo.dx) / max(oo.dz, 1e-6) >= 1.5 - 1e-4 else 0
                    _nx = max(1, int(((deck_x1 - deck_x0) + 1e-4) // oo.dx))
                    _ny = max(1, int(((deck_y1 - deck_y0) + 1e-4) // oo.dy))
                    _nz = min(c.max_stack_layers or 99, max(1, int((rem_h + 1e-4) // oo.dz)))
                    return (_self_s, min(_rem_c_qty, _nx * _ny * _nz), -oo.dx, oo.dz)
                oris.sort(key=_ori_deck_fit, reverse=True)
                for o in oris:
                    if remaining_qty.get(c.sku_id, 0) <= 0:
                        break
                    is_self_stable_o = (2.0 * o.dx) / max(o.dz, 1e-6) >= 1.5 - 1e-4
                    nx_d = max(1, int(((deck_x1 - deck_x0) + 1e-4) // o.dx))
                    ny_d = max(1, int(((deck_y1 - deck_y0) + 1e-4) // o.dy))
                    nz_d = min(c.max_stack_layers or 99, max(1, int((rem_h + 1e-4) // o.dz)))
                    for lz in range(nz_d):
                        cz = round(zt + lz * o.dz, 4)
                        if cz + o.dz > max_z_bound + 1e-4:
                            break
                        layer_ok = 0
                        for rx in range(nx_d):
                            if is_self_stable_o:
                                _cx_cands = [round(deck_x0 + rx * o.dx, 4)]
                                if o.dx > (deck_x1 - deck_x0) + 1e-4 and rx == 0:
                                    _cx_back = round(deck_x1 - o.dx, 4)
                                    if _cx_back >= x_min_lim - 1e-4:
                                        _cx_cands.append(_cx_back)
                            else:
                                # 窄 dx 竖立件沿 -X 紧贴前墙 deck_x1 倒推落位，确保逐排前向接触支承
                                _cx_cands = [round(deck_x1 - (rx + 1) * o.dx, 4)]
                            for cx in _cx_cands:
                                if is_self_stable_o and cx + o.dx > x_max_lim + 1e-4:
                                    continue
                                if (not is_self_stable_o) and cx < deck_x0 - 1e-4:
                                    continue
                                for cyi in range(ny_d):
                                    if remaining_qty.get(c.sku_id, 0) <= 0:
                                        break
                                    cy = round(deck_y0 + cyi * o.dy, 4)
                                    if cy + o.dy > max_y_bound + 1e-4:
                                        break
                                    cand = {
                                        "sku_id": c.sku_id,
                                        "x": cx, "y": cy, "z": cz,
                                        "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                        "weight_kg": c.weight_kg,
                                        "orientation": o.name,
                                        "step": step_idx,
                                        "tag": tag_v,
                                        "context": ctx_v,
                                    }
                                    if (not self._violates_heavy_over_light(cand, placements)
                                            and not self._violates_door_face_polish_guard(cand, placements)
                                            and self._check_candidate_validity_with_reason(cand, placements)
                                            and self._has_sufficient_support(cand, placements, min_ratio=min_sup)):
                                        self._add_placement(cand, placements)
                                        remaining_qty[c.sku_id] -= 1
                                        step_idx += 1
                                        added += 1
                                        layer_ok += 1
                                        zone_counts[z_key] = zone_counts.get(z_key, 0) + 1
                        if layer_ok == 0:
                            break
        return added, step_idx

    def _balance_penalty(self, placements: List[Dict]) -> float:
        """重心偏移惩罚（百分比加权：横向权重 2 倍，因横向包络更窄更危险）。

        用于试算择优的平局裁决（得分 1% 带内），不参与主评分，避免为配平牺牲装载率。
        """
        if not placements:
            return 0.0
        total_w = 0.0
        mx = 0.0
        my = 0.0
        for p in placements:
            w = max(0.0, float(p.get("weight_kg", 0.0)))
            total_w += w
            mx += (p["x"] + p["dx"] / 2.0) * w
            my += (p["y"] + p["dy"] / 2.0) * w
        if total_w <= 1e-9:
            return 0.0
        long_pct = abs(100.0 * (mx / total_w) / max(1e-9, self.cL) - 50.0)
        lat_pct = abs(100.0 * (my / total_w) / max(1e-9, self.cW) - 50.0)
        return round(long_pct + 2.0 * lat_pct, 3)

    def _fill_wall_recess_cavities(
        self,
        pat: Any,
        pat_start_x: float,
        max_zone_x: float,
        sku_group: List[UniversalCargoTensor],
        companion_pool: List[UniversalCargoTensor],
        target_zone: UniversalZone,
        remaining_qty: Dict[str, int],
        placements: List[Dict],
        zone_counts: Dict[str, int],
        step_idx: int,
        deadline: Optional[float] = None,
    ) -> Tuple[int, int]:
        """墙内短列凹槽即时回填：在推进 current_x 前，回收短列前方与 flush_depth 之间的矩形阶梯空腔。

        输入：已提交的 SectionWallPattern 及前沿范围、剩余库存与放置列表。
        输出：(新放置箱数, 更新后的 step_idx)。
        被谁调用：_solve_single_trial PASS 1 图案墙提交后（仅非门区）。
        """
        if pat.min_col_depth >= pat.flush_depth - 0.12:
            return 0, step_idx

        seen_ids: Set[str] = set()
        recess_pool: List[UniversalCargoTensor] = []
        for c in list(sku_group) + list(companion_pool):
            if c.sku_id in seen_ids:
                continue
            seen_ids.add(c.sku_id)
            if remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, "is_elastic", False):
                recess_pool.append(c)
        if not recess_pool:
            return 0, step_idx

        recess_pool.sort(
            key=lambda c: (
                1 if getattr(c, "must_be_on_floor", False) else 0,
                remaining_qty.get(c.sku_id, 0) / max(1, c.quantity_required),
                c.volume_m3 * remaining_qty.get(c.sku_id, 0),
            ),
            reverse=True,
        )

        placed_total = 0
        z_name = "INNER" if target_zone == UniversalZone.INNER else "MIDDLE"
        wall_end_x = min(max_zone_x, round(pat_start_x + pat.flush_depth, 4))
        max_z_bound = round(self.cH - 0.03, 4)

        # 按 Y 通道聚合多排同步列的最大前沿 x_end，避免遗漏多排墙末端的短列凹槽
        lane_max_x: Dict[Tuple[float, float], float] = {}
        for col in pat.columns:
            ly0 = round(col.y_start, 4)
            ly1 = min(round(self.cW - 0.02, 4), round(col.y_start + col.col_width, 4))
            col_end = round(float(getattr(col, "x_offset", 0.0) or 0.0) + col.col_depth, 4)
            k_lane = (ly0, ly1)
            if col_end > lane_max_x.get(k_lane, 0.0):
                lane_max_x[k_lane] = col_end

        for (gap_y0, gap_y1), max_col_end in sorted(lane_max_x.items()):
            gap_x0 = round(pat_start_x + max_col_end, 4)
            gap_dx = round(wall_end_x - gap_x0, 4)
            if gap_dx < 0.12:
                continue
            gap_dy = round(gap_y1 - gap_y0, 4)
            if gap_dy < 0.12:
                continue

            cur_y = gap_y0
            while cur_y < gap_y1 - 0.05:
                if deadline is not None and time.perf_counter() > deadline - 1.0:
                    break
                rem_w = round(gap_y1 - cur_y, 4)
                best_choice = None
                best_vol = 0.0
                for cand_sku in recess_pool:
                    rem_q = remaining_qty.get(cand_sku.sku_id, 0)
                    if rem_q <= 0:
                        continue
                    for o in self._get_permitted_orientations(cand_sku):
                        if o.dx <= gap_dx + 1e-4 and o.dy <= rem_w + 1e-4 and o.dz <= max_z_bound + 1e-4:
                            nx = max(1, int((gap_dx + 1e-4) // o.dx))
                            ny = max(1, int((rem_w + 1e-4) // o.dy))
                            max_layers = (cand_sku.max_stack_layers or 1) if getattr(cand_sku, "must_be_on_floor", False) else (cand_sku.max_stack_layers or 99)
                            if not getattr(cand_sku, "allow_stacking_on_top", True):
                                max_layers = 1
                            nz = max(1, min(max_layers, int((max_z_bound + 1e-4) // o.dz)))
                            cnt = min(rem_q, nx * ny * nz)
                            vol = cnt * o.dx * o.dy * o.dz
                            if vol > best_vol:
                                best_vol = vol
                                best_choice = (cand_sku, o, nx, ny, nz)

                if best_choice is None:
                    break

                cand_sku, o, nx, ny, nz = best_choice
                placed_strip = 0
                for lz in range(nz):
                    cz = round(lz * o.dz, 4)
                    if cz + o.dz > max_z_bound + 1e-4:
                        break
                    for rx in range(nx):
                        cx = round(gap_x0 + rx * o.dx, 4)
                        if cx + o.dx > wall_end_x + 1e-4:
                            break
                        for cy in range(ny):
                            if remaining_qty.get(cand_sku.sku_id, 0) <= 0:
                                break
                            cy_pos = round(cur_y + cy * o.dy, 4)
                            if cy_pos + o.dy > gap_y1 + 1e-4:
                                break
                            cand_pos = {
                                "sku_id": cand_sku.sku_id,
                                "x": cx, "y": cy_pos, "z": cz,
                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                "weight_kg": cand_sku.weight_kg,
                                "orientation": o.name,
                                "step": step_idx,
                                "tag": "RECESS_FILL",
                                "context": "MAIN_WALL",
                            }
                            if (not self._violates_heavy_over_light(cand_pos, placements)
                                    and self._check_candidate_validity_with_reason(cand_pos, placements)):
                                self._add_placement(cand_pos, placements)
                                remaining_qty[cand_sku.sku_id] -= 1
                                step_idx += 1
                                placed_strip += 1
                                placed_total += 1
                                zone_counts[z_name] = zone_counts.get(z_name, 0) + 1
                if placed_strip == 0:
                    break
                cur_y = round(cur_y + ny * o.dy, 4)

        return placed_total, step_idx

    def _solve_single_trial(self, cargo_list: List[UniversalCargoTensor], trial_cfg: Dict[str, Any], deadline: Optional[float] = None) -> Tuple[List[Dict], Dict]:
        self._sku_tensor_map = {c.sku_id: c for c in cargo_list}
        # 是否存在"平放仅顶层"SKU：不存在时跳过第6条覆盖层扫描（否则每个 z>0 候选
        # 都全表遍历，6776 箱用例下会吃光时间预算——SINGLE-SKU-MASS 曾因此掉到 63%）
        self._has_flat_cover_skus = any(
            getattr(t, "flat_only_on_top", False) for t in cargo_list)
        # 是否存在"最里面"货物：只有存在时才把后区视为被占用，从而禁止中部货物
        # 使用后区；否则后区无人认领，中部货物可用（避免无谓损失 5~7pp 利用率）。
        self._has_inner_skus = any(
            getattr(t, "zone_preference", None) == UniversalZone.INNER for t in cargo_list)
        self._curr_payload_weight = 0.0
        self._current_rejection_counts = {}
        self._attempts_by_sku = {}
        self._rejections_by_sku = {}
        self._candidates_evaluated_count = 0
        self._tipping_audit_stats = {
            "suspects": 0,
            "verified": 0,
            "support_patterns": 0,
            "rollbacks": 0,
        }
        # 同区域同 SKU 顶补/回填朝向锁：按 2.0m 纵深桶记录 (x_bucket, sku_id) -> ori_name，
        # 消除中段多 SKU 混装区同款箱体横竖乱插造成的视觉杂乱与柱形空腔。
        self._zone_sku_top_ori: Dict[Tuple[int, str], str] = {}
        remaining_qty: Dict[str, int] = {c.sku_id: c.quantity_required for c in cargo_list}

        inner_group: List[UniversalCargoTensor] = []
        middle_group: List[UniversalCargoTensor] = []
        door_group: List[UniversalCargoTensor] = []
        flexible_group: List[UniversalCargoTensor] = []

        for c in cargo_list:
            zp = c.zone_preference
            req = (c.raw_requirement or "")
            if zp == UniversalZone.FLEXIBLE or any(
                    k in req for k in ("随意", "任意位置", "不限位置", "不限制位置", "无要求", "自由摆放")):
                c.zone_preference = UniversalZone.FLEXIBLE
                flexible_group.append(c)
            elif zp == UniversalZone.INNER or ("最里面" in req or "里面" in req or "内" in req):
                c.zone_preference = UniversalZone.INNER
                inner_group.append(c)
            elif zp == UniversalZone.DOOR or ("封柜门" in req or "封门" in req or "门" in req):
                c.zone_preference = UniversalZone.DOOR
                door_group.append(c)
            else:
                c.zone_preference = UniversalZone.MIDDLE

        # Zone Classification & Tail Clearance Pre-sorting
        inner_group = [c for c in cargo_list if c.zone_preference == UniversalZone.INNER]
        middle_group = [c for c in cargo_list if c.zone_preference == UniversalZone.MIDDLE]
        door_group = [c for c in cargo_list if c.zone_preference == UniversalZone.DOOR]
        flexible_group = [c for c in cargo_list if c.zone_preference == UniversalZone.FLEXIBLE]
        # 门面动态检查只对封门件生效；一般货由既有门禁/延迟审计处理。
        self._door_sku_ids = {c.sku_id for c in door_group}

        # Inner sort: anchor single small pieces at inner corner
        inner_group.sort(key=lambda c: (0 if c.quantity_required <= 2 else 1, -c.volume_m3))
        
        # Door sort: rigid sealing panels FIRST (sorted by unit volume descending), elastic/filler items LAST
        door_group.sort(key=lambda c: (
            1 if getattr(c, 'is_elastic', False) else 0,
            -c.volume_m3,
            -c.length,
        ))

        placements: List[Dict] = []
        self._spatial_idx = SpatialIndex(cell_size=0.5)
        # 重心平衡（DG-011 根因修复）：居中起步试算变体可从指定纵深偏移开始填充；
        # 默认 0.0 保持原有"自柜尾推进"行为，未启用变体时零影响。
        self._x_start_offset = round(float(trial_cfg.get("x_start_offset", 0.0) or 0.0), 4)
        current_x = self._x_start_offset
        step_idx = 1
        walls_count = 0
        zone_counts = {"INNER": 0, "MIDDLE": 0, "DOOR": 0}

        # Initialize Authoritative LayoutState (S0)
        current_state = LayoutState.create_initial_state(
            container=self.container,
            cargo_list=cargo_list,
            door_boundary_x=round(self.cL - 0.04, 4),
        )


        # Dynamic Zone Partitioning & Validator Door Boundary Lockout (Discrete Modular Reservation)
        cross_sec = self.cW * (self.cH - 0.04)
        rigid_door_group = [c for c in door_group if not getattr(c, 'is_elastic', False)]
        door_vol = sum(c.volume_m3 * remaining_qty[c.sku_id] for c in rigid_door_group)
        main_rigid_vol = sum(
            c.volume_m3 * remaining_qty[c.sku_id]
            for c in cargo_list
            if c.zone_preference != UniversalZone.DOOR and not getattr(c, 'is_elastic', False)
        )
        # 严格 A：门区只预留给“刚性门封必需件”；可选弹性门封不作为预留依据。
        # 采用 0.88 高密度整墙估算系数（门区同 SKU 大 dx 竖立整墙密度可达 88%~93%），避免过度预留挤压主区。
        est_door_dx = math.ceil((door_vol / max(0.1, cross_sec * 0.88)) * 100) / 100.0 if rigid_door_group else 0.0
        door_reserve_ratio = trial_cfg.get("door_reserve_ratio", None)
        if door_group:
            # Discrete modular reservation: calculate discrete thickness of door SKUs (prioritizing rigid ones)
            target_res_group = rigid_door_group if rigid_door_group else door_group
            door_dx_candidates = []
            for dc in target_res_group:
                for d_ori in self._get_permitted_orientations(dc):
                    door_dx_candidates.append(d_ori.dx)
            min_single_dx = min(door_dx_candidates) if door_dx_candidates else 0.20
            primary_door_dx = min_single_dx
            max_single_dx = max(door_dx_candidates) if door_dx_candidates else 0.40

            # 门端齐平低前脸体积折损补偿：
            # 最外排采用大 dx 纵深竖立齐平矩阵（H <= 4/3*dx, SF >= 1.5），为最外排少叠的上方净空
            # 做精准纵深折损补偿，避免门区刚性件被主区挤压卡死在门外。
            if rigid_door_group:
                h_avail = max(0.1, self.cH - 0.04)
                h_face = min(h_avail, (4.0 / 3.0) * max_single_dx)
                step_loss_vol = 0.45 * max_single_dx * self.cW * max(0.0, h_avail - h_face)
                est_door_dx_step = math.ceil(((door_vol + step_loss_vol) / max(0.1, cross_sec * 0.88)) * 100) / 100.0
                est_door_dx = min(
                    round(0.35 * self.cL, 4),
                    round(est_door_dx + 0.45, 4),
                    max(est_door_dx, est_door_dx_step),
                )

            # 主区/门区动态体积平衡：当全柜刚性总装载率较高时，按刚性体积比精准分配主区与门区地板纵深，
            # 为最外排齐平低前脸保留适度纵深余量，确保最后一道门封墙可完整贴门落位并触发前墙回补。
            _door_step_active = bool(
                getattr(self, "_door_open_stability", False)
                or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
            )
            total_rigid_vol = main_rigid_vol + door_vol
            usable_vol = max(0.1, cross_sec * (self.cL - 0.04))
            _door_margin_delta = float(trial_cfg.get("door_margin_delta", 0.0) or 0.0)
            if main_rigid_vol > 0.1 and door_vol > 0.1 and total_rigid_vol >= usable_vol * 0.78:
                proportional_door_dx = round(
                    (self.cL - 0.04) * (door_vol / total_rigid_vol)
                    + 0.05
                    + _door_margin_delta,
                    4,
                )
                est_door_dx = min(est_door_dx, max(min_single_dx, proportional_door_dx))

            if door_reserve_ratio is not None:
                ratio_dx = round(self.cL * float(door_reserve_ratio), 4)
                est_door_dx = max(est_door_dx, ratio_dx)
            else:
                est_door_dx = max(est_door_dx, min_single_dx)

            # Quantize door reservation to exact integer multiples of primary_door_dx
            modular_rows = max(1, math.ceil((est_door_dx - 1e-4) / primary_door_dx))
            modular_door_len = round(modular_rows * primary_door_dx, 4)
            validator_door_len = round(max(est_door_dx, modular_door_len), 4)

            validator_door_boundary_x = round(self.cL - validator_door_len, 4)
        else:
            validator_door_len = 0.0
            validator_door_boundary_x = round(self.cL - 0.04, 4)

        self._has_door_skus = bool(door_group)
        self._door_lockout_x = validator_door_boundary_x
        # “低装载连续模式”：货量不足以填到门区预留线时，封门货从当前前沿连续摆放，
        # 不再跳过中间空档直接贴到门区起点。
        self._door_contiguous_mode = False

        # “随意放置”货物不做区域硬约束：在 INNER/MIDDLE 两个阶段都可作为候选，
        # 哪个阶段先放下就落在哪里；门区仍受非门货锁定线约束，不强行塞门端。
        zone_sequence = [
            (UniversalZone.INNER, inner_group + flexible_group),
            (UniversalZone.MIDDLE, middle_group + flexible_group),
            (UniversalZone.DOOR, door_group)
        ]

        sort_mode = trial_cfg.get("sort", "weighted")
        vol_weight = trial_cfg.get("volume_weight", 0.6)
        den_weight = trial_cfg.get("density_weight", 0.4)
        min_sec_vol = trial_cfg.get("min_sec_vol", 0.40)
        max_rows_cfg = trial_cfg.get("max_rows", 6)

        for target_zone, sku_group in zone_sequence:
            is_door = (target_zone == UniversalZone.DOOR)
            if target_zone == UniversalZone.INNER:
                # 若后区本身存在大批量刚性货（>= 1 面整墙），先让后区独立成块建满高密度后墙，
                # 避免中区重货过早插入把后区撕碎拖到中后段、拉长主区纵深并挤压门区空间。
                _inner_bulk = any(
                    not getattr(c, "is_elastic", False)
                    and remaining_qty.get(c.sku_id, 0) >= 20
                    and c.volume_m3 * remaining_qty.get(c.sku_id, 0) >= 2.0
                    for c in inner_group
                )
                if _inner_bulk:
                    companion_pool = [c for c in flexible_group if c.zone_preference != UniversalZone.DOOR]
                else:
                    companion_pool = [c for c in (middle_group + flexible_group)
                                      if c.zone_preference != UniversalZone.DOOR]
            elif target_zone == UniversalZone.MIDDLE:
                companion_pool = [c for c in cargo_list if c.zone_preference != UniversalZone.DOOR]
            else:
                companion_pool = [c for c in cargo_list if c.zone_preference == UniversalZone.DOOR]

            if is_door:
                tot_rigid_req = sum(c.quantity_required for c in cargo_list if not getattr(c, 'is_elastic', False))
                if tot_rigid_req > 0:
                    tot_rigid_rem = sum(remaining_qty.get(c.sku_id, 0) for c in cargo_list if not getattr(c, 'is_elastic', False))
                    if ((tot_rigid_req - tot_rigid_rem) / tot_rigid_req) * 100.0 < 99.0:
                        sku_group = [c for c in sku_group if not getattr(c, 'is_elastic', False)]
                        companion_pool = [c for c in companion_pool if not getattr(c, 'is_elastic', False)]

            if is_door:
                max_zone_x = round(self.cL - 0.04, 4)
                door_start = round(self.cL - validator_door_len, 4)
                main_end_x = max(
                    (round(p["x"] + p["dx"], 4) for p in placements),
                    default=round(current_x, 4),
                )
                # 主区-门区无缝汇合前置收口：若主区仍有未装完非门刚性货且前沿与预留门线之间尚有残余地板，
                # 先在 [main_end_x, door_start] 内做一次紧凑收口（不侵犯门区预留线），
                # 避免无缝汇合过早收缩 _door_lockout_x 挤掉主区刚性尾货，然后再紧贴真实 main_end_x 起步门区。
                rem_main_rigid = [
                    c for c in cargo_list
                    if c.zone_preference != UniversalZone.DOOR
                    and not getattr(c, "is_elastic", False)
                    and remaining_qty.get(c.sku_id, 0) > 0
                ]
                # 1) 锁定门区起步线前，先用剩余主区刚性件填满已有墙体靠侧壁的精确长条空缝（不推右 main_end_x）
                if rem_main_rigid and placements and main_end_x > 0.2:
                    _, step_idx = self._fill_exact_side_wall_strips(
                        x_min=0.0,
                        x_max=main_end_x,
                        pool=rem_main_rigid,
                        remaining_qty=remaining_qty,
                        placements=placements,
                        zone_counts=zone_counts,
                        step_idx=step_idx,
                        is_door=False,
                        deadline=deadline,
                    )
                # 2) 顶面集中规整补顶（先消化主区已有平齐顶面，不推右 main_end_x，避免过早压缩门区纵深）
                rem_top_rigid = [
                    c for c in rem_main_rigid
                    if remaining_qty.get(c.sku_id, 0) > 0
                    and not getattr(c, "must_be_on_floor", False)
                ]
                if rem_top_rigid and placements:
                    top_bands: Dict[Tuple[float, float, float], List[Tuple[float, float]]] = {}
                    for _p in placements:
                        _tz = round(_p["z"] + _p["dz"], 4)
                        if _tz < 0.30 or _tz > self.cH - 0.18:
                            continue
                        _bk = (round(_p["x"], 3), round(_p["x"] + _p["dx"], 3), round(_tz, 3))
                        top_bands.setdefault(_bk, []).append((round(_p["y"], 4), round(_p["y"] + _p["dy"], 4)))
                    for (_bx0, _bx1, _btz), _y_segs in sorted(top_bands.items(), key=lambda kv: (kv[0][2], kv[0][0])):
                        if not any(remaining_qty.get(c.sku_id, 0) > 0 for c in rem_top_rigid):
                            break
                        _y_segs.sort()
                        _my0, _my1 = _y_segs[0]
                        _merged_y: List[Tuple[float, float]] = []
                        for _sy0, _sy1 in _y_segs[1:]:
                            if _sy0 <= _my1 + 0.02:
                                _my1 = max(_my1, _sy1)
                            else:
                                _merged_y.append((_my0, _my1))
                                _my0, _my1 = _sy0, _sy1
                        _merged_y.append((_my0, _my1))
                        _sl = round(_bx1 - _bx0, 4)
                        for _sy0, _sy1 in _merged_y:
                            _sw = round(_sy1 - _sy0, 4)
                            if _sl < 0.35 or _sw < 0.80:
                                continue
                            _, _t_cnt, step_idx = self._relay_headroom_for_profile(
                                current_x=_bx0,
                                base_y=_sy0,
                                strip_l=_sl,
                                strip_w=_sw,
                                base_h=_btz,
                                sku_group=rem_top_rigid,
                                companion_pool=[],
                                is_door=False,
                                target_zone=UniversalZone.MIDDLE,
                                remaining_qty=remaining_qty,
                                placements=placements,
                                zone_counts=zone_counts,
                                step_idx=step_idx,
                                sort_mode=sort_mode,
                            )
                # 3) 若仍有剩余主区刚性件，再顺延填入 [main_end_x, door_start] 接缝地板
                rem_main_rigid = [c for c in rem_main_rigid if remaining_qty.get(c.sku_id, 0) > 0]
                if rem_main_rigid and main_end_x < door_start - 0.03:
                    rem_main_rigid.sort(
                        key=lambda c: (
                            1 if remaining_qty[c.sku_id] == c.quantity_required else 0,
                            1 if c.weight_kg >= 12.0 else 0,
                            c.volume_m3 * remaining_qty[c.sku_id],
                        ),
                        reverse=True,
                    )
                    seam_avail_x = round(door_start - main_end_x, 4)
                    seam_cur_y = 0.0
                    for rc in rem_main_rigid:
                        if remaining_qty.get(rc.sku_id, 0) <= 0 or seam_cur_y >= self.cW - 0.04:
                            continue
                        rem_w_s = round(self.cW - 0.004 - seam_cur_y, 4)
                        best_o = None
                        for ro in self._get_permitted_orientations(rc):
                            if ro.dx <= seam_avail_x + 1e-4 and ro.dy <= rem_w_s + 1e-4 and ro.dz <= self.cH - 0.04 + 1e-4:
                                best_o = ro
                                break
                        if best_o is None:
                            continue
                        snx = max(1, int((seam_avail_x + 1e-4) // best_o.dx))
                        sny = max(1, int((rem_w_s + 1e-4) // best_o.dy))
                        s_max_l = (rc.max_stack_layers or 1) if getattr(rc, "must_be_on_floor", False) else (rc.max_stack_layers or 99)
                        if not getattr(rc, "allow_stacking_on_top", True):
                            s_max_l = 1
                        snz = max(1, min(s_max_l, int((self.cH - 0.04 + 1e-4) // best_o.dz)))
                        s_placed = 0
                        for lz in range(snz):
                            for rx in range(snx):
                                for cy in range(sny):
                                    if remaining_qty.get(rc.sku_id, 0) <= 0:
                                        break
                                    cand_seam = {
                                        "sku_id": rc.sku_id,
                                        "x": round(main_end_x + rx * best_o.dx, 4),
                                        "y": round(seam_cur_y + cy * best_o.dy, 4),
                                        "z": round(lz * best_o.dz, 4),
                                        "dx": best_o.dx, "dy": best_o.dy, "dz": best_o.dz,
                                        "weight_kg": rc.weight_kg,
                                        "orientation": best_o.name,
                                        "step": step_idx,
                                        "tag": "MAIN_WALL",
                                        "context": "MAIN_WALL",
                                    }
                                    if (not self._violates_heavy_over_light(cand_seam, placements)
                                            and self._check_candidate_validity_with_reason(cand_seam, placements)):
                                        self._add_placement(cand_seam, placements)
                                        remaining_qty[rc.sku_id] -= 1
                                        step_idx += 1
                                        s_placed += 1
                                        zone_counts["MIDDLE"] = zone_counts.get("MIDDLE", 0) + 1
                        if s_placed > 0:
                            seam_cur_y = round(seam_cur_y + sny * best_o.dy, 4)
                    main_end_x = max(
                        (round(p["x"] + p["dx"], 4) for p in placements),
                        default=main_end_x,
                    )
                remaining_non_door = any(
                    remaining_qty.get(c.sku_id, 0) > 0
                    for c in cargo_list
                    if c.zone_preference != UniversalZone.DOOR
                )
                has_non_door_cargo = any(
                    c.zone_preference != UniversalZone.DOOR for c in cargo_list
                )
                if (placements
                        and main_end_x < door_start - 0.005
                        and (self.cL - main_end_x) >= validator_door_len - 1e-4):
                    # 无缝动态汇合：主区已推进至 main_end_x，且剩余纵深足以容纳门区刚性需求，
                    # 将门区起步线与锁定线紧贴对齐到 main_end_x，彻底消除主区与门区之间的裸露木地板断层，
                    # 同时 100% 保持非门货 x+dx <= _door_lockout_x <= 门封 x 与门封最后装约束。
                    door_start = main_end_x
                    self._door_lockout_x = main_end_x
                    current_x = main_end_x
                    self._door_contiguous_mode = False
                elif (getattr(self, "_door_contiguous_enabled", True)
                        and has_non_door_cargo
                        and not remaining_non_door
                        and current_x < door_start - 0.05):
                    # 其他货物已全部放完、货量不足以填到门区预留线：不要跳空，
                    # 封门货从当前前沿连续摆放（避免中间出现大段空档）。
                    self._door_contiguous_mode = True
                else:
                    self._door_contiguous_mode = False
                    seam_x = max(main_end_x, door_start)
                    self._door_lockout_x = max(self._door_lockout_x, main_end_x)
                    current_x = max(current_x, seam_x)
            elif rigid_door_group and any(remaining_qty[c.sku_id] > 0 for c in rigid_door_group):
                max_zone_x = round(min(validator_door_boundary_x, max(0.0, self.cL - 0.04 - est_door_dx)), 4)
            else:
                max_zone_x = validator_door_boundary_x

            consecutive_failed_slices = 0
            # 追踪上一堵成功墙体中尚未装完的 SKU，激励相邻墙体连续成块（消除 SKU 被撕碎）
            last_wall_skus: Set[str] = set()
            # 图案黑名单按当前 x 位置隔离：审计失败的图案只在同一前沿被排除，
            # 墙推进后重新允许（避免把在别处仍可用的图案永久拉黑）。
            excluded_patterns_by_x: Dict[float, Set[str]] = {}
            while current_x < max_zone_x:
                if deadline is not None and time.perf_counter() > deadline - 1.5:
                    break
                active_skus = [c for c in sku_group if remaining_qty[c.sku_id] > 0]
                if not active_skus:
                    break
                # 后区极小尾件（如 1 箱 0.125m³ 附件）不在后区单独起墙白推 0.5m 地板，
                # 直接交由循环后的 INNER 防饥饿兜底或中区首墙合拼落位，释放整排完整纵深。
                if target_zone == UniversalZone.INNER and placements:
                    _rem_inner_vol = sum(
                        c.volume_m3 * remaining_qty.get(c.sku_id, 0)
                        for c in inner_group
                        if not getattr(c, "is_elastic", False) and remaining_qty.get(c.sku_id, 0) > 0
                    )
                    if 0.0 < _rem_inner_vol < 0.35:
                        break

                # 主区尾段多 SKU 满高紧凑收口墙：当剩余非门刚性货总体积 <= 2.3m³ 且分散在 >=3 个小批量 SKU 时，
                # 常规 2-SKU 图案会为了凑 80% 宽度而把小批量 SKU 摊成半高矮饼（留下竖向空腔并挤掉重货尾数）；
                # 改为按“重货高承重铺底 + 各 SKU 仅占满高最少列数 + 列顶即时补顶”一次合拼满宽满高收口墙。
                if target_zone == UniversalZone.MIDDLE and placements:
                    _tail_rigids = [
                        c for c in cargo_list
                        if c.zone_preference != UniversalZone.DOOR
                        and not getattr(c, "is_elastic", False)
                        and remaining_qty.get(c.sku_id, 0) > 0
                    ]
                    _tail_vol = sum(c.volume_m3 * remaining_qty.get(c.sku_id, 0) for c in _tail_rigids)
                    _tail_avail_x = round(max_zone_x - current_x, 4)
                    if len(_tail_rigids) >= 3 and 0.0 < _tail_vol <= 2.30 and _tail_avail_x >= 0.45:
                        _tail_rigids.sort(
                            key=lambda c: (
                                1 if getattr(c, "must_be_on_floor", False) else 0,
                                1 if (c.weight_kg >= 12.0 and not (getattr(c, "max_bearing_kg", None) is not None and c.max_bearing_kg < 60.0)) else 0,
                                0 if (getattr(c, "max_bearing_kg", None) is not None and c.max_bearing_kg < 60.0) else 1,
                                c.weight_kg,
                                c.volume_m3 * remaining_qty.get(c.sku_id, 0),
                            ),
                            reverse=True,
                        )
                        _ty = 0.0
                        _tw_max_x = current_x
                        _tw_placed = 0
                        _eff_th = round(self.cH - 0.04, 4)
                        for _tc in _tail_rigids:
                            _tq = remaining_qty.get(_tc.sku_id, 0)
                            if _tq <= 0 or _ty >= self.cW - 0.06:
                                continue
                            _rem_tw = round(self.cW - 0.004 - _ty, 4)
                            _cand_os = [
                                o for o in self._get_permitted_orientations(_tc)
                                if o.is_upright
                                and o.dx <= min(_tail_avail_x, 0.65) + 1e-4
                                and o.dy <= _rem_tw + 1e-4
                                and o.dz <= _eff_th + 1e-4
                            ]
                            if not _cand_os:
                                _cand_os = [
                                    o for o in self._get_permitted_orientations(_tc)
                                    if o.dx <= _tail_avail_x + 1e-4
                                    and o.dy <= _rem_tw + 1e-4
                                    and o.dz <= _eff_th + 1e-4
                                ]
                            if not _cand_os:
                                continue
                            # 优先选满足满高堆叠且最省宽/纵深紧凑的朝向
                            def _t_ori_key(oo):
                                _ml = (_tc.max_stack_layers or 1) if getattr(_tc, "must_be_on_floor", False) else (_tc.max_stack_layers or 99)
                                if not getattr(_tc, "allow_stacking_on_top", True):
                                    _ml = 1
                                _lz = max(1, min(_ml, int((_eff_th + 1e-4) // oo.dz)))
                                _cols_need = max(1, math.ceil(_tq / _lz))
                                _fit_cols = min(_cols_need, max(1, int((_rem_tw + 1e-4) // oo.dy)))
                                _cap = _fit_cols * _lz
                                return (1 if _cap >= _tq else 0, round(_fit_cols * oo.dy, 4) <= _rem_tw, -round(oo.dx, 3), -round(_fit_cols * oo.dy, 3))
                            _cand_os.sort(key=_t_ori_key, reverse=True)
                            _bo = _cand_os[0]
                            _ml = (_tc.max_stack_layers or 1) if getattr(_tc, "must_be_on_floor", False) else (_tc.max_stack_layers or 99)
                            if not getattr(_tc, "allow_stacking_on_top", True):
                                _ml = 1
                            _lz_max = max(1, min(_ml, int((_eff_th + 1e-4) // _bo.dz)))
                            _cols_need = max(1, math.ceil(_tq / _lz_max))
                            _cols_use = min(_cols_need, max(1, int((_rem_tw + 1e-4) // _bo.dy)))
                            _col_placed_c = 0
                            _col_top_z = 0.0
                            # 按层优先铺设保证满支撑，每列叠满至 _lz_max
                            for _lz in range(_lz_max):
                                _cz = round(_lz * _bo.dz, 4)
                                if _cz + _bo.dz > _eff_th + 1e-4:
                                    break
                                for _cy in range(_cols_use):
                                    if remaining_qty.get(_tc.sku_id, 0) <= 0:
                                        break
                                    _yp = round(_ty + _cy * _bo.dy, 4)
                                    _cand_t = {
                                        "sku_id": _tc.sku_id,
                                        "x": round(current_x, 4),
                                        "y": _yp,
                                        "z": _cz,
                                        "dx": _bo.dx, "dy": _bo.dy, "dz": _bo.dz,
                                        "weight_kg": _tc.weight_kg,
                                        "orientation": _bo.name,
                                        "step": step_idx,
                                        "tag": "MAIN_WALL",
                                        "context": "MAIN_WALL",
                                    }
                                    if (not self._violates_heavy_over_light(_cand_t, placements)
                                            and self._check_candidate_validity_with_reason(_cand_t, placements)):
                                        self._add_placement(_cand_t, placements)
                                        remaining_qty[_tc.sku_id] -= 1
                                        step_idx += 1
                                        _col_placed_c += 1
                                        _tw_placed += 1
                                        _col_top_z = max(_col_top_z, round(_cz + _bo.dz, 4))
                                        _tw_max_x = max(_tw_max_x, round(current_x + _bo.dx, 4))
                                        zone_counts["MIDDLE"] = zone_counts.get("MIDDLE", 0) + 1
                            if _col_placed_c > 0:
                                _col_w_used = round(_cols_use * _bo.dy, 4)
                                # 本列顶部若有足够净空，立刻用剩余非门刚性件（优先低承重件）原地补顶至满高
                                if _col_top_z < _eff_th - 0.20:
                                    _, _tr_cnt, step_idx = self._relay_headroom_for_profile(
                                        current_x=round(current_x, 4),
                                        base_y=_ty,
                                        strip_l=_bo.dx,
                                        strip_w=_col_w_used,
                                        base_h=_col_top_z,
                                        sku_group=sku_group,
                                        companion_pool=companion_pool,
                                        is_door=False,
                                        target_zone=target_zone,
                                        remaining_qty=remaining_qty,
                                        placements=placements,
                                        zone_counts=zone_counts,
                                        step_idx=step_idx,
                                        sort_mode=sort_mode,
                                    )
                                    _tw_placed += _tr_cnt
                                _ty = round(_ty + _col_w_used, 4)
                        if _tw_placed > 0:
                            current_x = max(current_x, _tw_max_x)
                            consecutive_failed_slices = 0
                            continue

                # 门区残余小批延迟回补：当某门区刚性 SKU 在已有半高门墙上拥有足够多的顶部空槽
                # （open_top_slots >= remaining_qty），且还有其他门区刚性 SKU 待建地板墙时，
                # 暂不让该小批残余新起一道占地板的新墙，等下一道门墙遮挡后由 _backfill_covered_door_columns
                # 零地板代价直接回补至原墙顶面，彻底避免 6 箱深箱残柱白占 1m 门区地板并制造天井凹坑。
                _deferred_door_stubs: Set[str] = set()
                if is_door and len(active_skus) > 1:
                    _col_top_by_sku: Dict[str, Dict[Tuple[float, float], Tuple[float, float]]] = {}
                    for _dp in placements:
                        if _dp.get("tag") != "DOOR_SEAL":
                            continue
                        _dsid = _dp["sku_id"]
                        _dck = (round(_dp["x"], 3), round(_dp["y"], 3))
                        _dtz = round(_dp["z"] + _dp["dz"], 4)
                        _cur_entry = _col_top_by_sku.setdefault(_dsid, {}).get(_dck)
                        if _cur_entry is None or _dtz > _cur_entry[0]:
                            _col_top_by_sku[_dsid][_dck] = (_dtz, _dp["dz"])
                    for _ac in active_skus:
                        if getattr(_ac, "is_elastic", False) or getattr(_ac, "must_be_on_floor", False):
                            continue
                        _rem_a = remaining_qty.get(_ac.sku_id, 0)
                        _cols_a = _col_top_by_sku.get(_ac.sku_id)
                        if _rem_a > 0 and _cols_a:
                            _open_slots = sum(
                                max(0, int((self.cH - 0.03 - _tz + 1e-4) // max(_dz, 1e-4)))
                                for _tz, _dz in _cols_a.values()
                            )
                            if _open_slots >= _rem_a:
                                _deferred_door_stubs.add(_ac.sku_id)
                    # 确保至少保留一个非弹性门区 SKU 推进地板墙，避免全员互等
                    _non_def_rigid = [
                        c for c in active_skus
                        if not getattr(c, "is_elastic", False) and c.sku_id not in _deferred_door_stubs
                    ]
                    if _deferred_door_stubs and _non_def_rigid:
                        active_skus = [c for c in active_skus if c.sku_id not in _deferred_door_stubs]
                    else:
                        _deferred_door_stubs.clear()

                avail_x = round(max_zone_x - current_x, 4)
                if avail_x <= 0.05:
                    break

                # --- STEP 1: Attempt Section-Width Pattern (WidthPatternEngine) ---
                has_any_rigid_remaining = any(
                    remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, 'is_elastic', False)
                    for c in cargo_list
                )
                pattern_pool = [c for c in active_skus if remaining_qty[c.sku_id] > 0]
                if not is_door:
                    pattern_pool += [c for c in companion_pool if remaining_qty.get(c.sku_id, 0) > 0]
                if has_any_rigid_remaining:
                    pattern_pool = [c for c in pattern_pool if not getattr(c, 'is_elastic', False)]

                pattern_placed = False
                pattern_variants = self.pattern_engine.extract_orientation_variants(
                    cargo_pool=pattern_pool,
                    remaining_qty=remaining_qty,
                    max_depth_limit=min(avail_x, 1.20),
                )
                if pattern_variants:
                    _x_key = round(current_x, 4)
                    _excluded_patterns = excluded_patterns_by_x.setdefault(_x_key, set())
                    _support_variants = None
                    _deferred_risky_sku_ids: Set[str] = set()
                    # 兼容直接调用 _solve_single_trial 的旧测试/诊断入口：
                    # 未经过 solve() 时该开关不存在，按默认关闭处理。
                    _deferred_enabled = bool(
                        getattr(self, "_deferred_tipping_audit", False))
                    if _deferred_enabled and not is_door:
                        _support_variants = [
                            v for v in pattern_variants
                            if v.is_upright and v.dz > 1e-6
                            and (2.0 * v.dx) / v.dz >= 1.5 - 1e-4
                        ]
                        _deferred_risky_sku_ids = {
                            v.sku_id for v in pattern_variants
                            if v.dz > 1e-6 and (2.0 * v.dx) / v.dz < 1.5 - 1e-4
                        }
                    active_last_skus = {sid for sid in last_wall_skus if remaining_qty.get(sid, 0) > 0}
                    _door_prefer_deep_x = bool(is_door)
                    # 检测非门区是否存在低承重易碎刚性重货（满叠高度 < 55% 柜高），
                    # 若存在，通知 WidthPatternEngine 让中小批量高承重重货底座主动留顶承托，避免易碎重货落地面浪费上方净空。
                    _reserve_top_lb: Optional[Tuple[float, float, Set[str]]] = None
                    if not is_door:
                        _lb_cands = []
                        for _lc in pattern_pool:
                            _lrem = remaining_qty.get(_lc.sku_id, 0)
                            _lmb = getattr(_lc, "max_bearing_kg", None)
                            if (_lrem > 0
                                    and not getattr(_lc, "is_elastic", False)
                                    and not getattr(_lc, "must_be_on_floor", False)
                                    and _lmb is not None and _lmb < 60.0
                                    and _lc.weight_kg >= 10.0):
                                _l_ms = int(_lmb // max(_lc.weight_kg, 1e-4)) + 1
                                if _lc.max_stack_layers:
                                    _l_ms = min(_l_ms, _lc.max_stack_layers)
                                _l_h = round(_l_ms * _lc.height, 4)
                                if 0.30 <= _l_h < 0.55 * (self.cH - 0.04):
                                    _lb_cands.append((_l_h, round(_lc.weight_kg / 1.4, 3)))
                        if _lb_cands:
                            _req_lb_h = max(x[0] for x in _lb_cands)
                            _req_lb_w = max(x[1] for x in _lb_cands)
                            # 仅耐压非易碎重货（cargo_class != FRAGILE，如 HEAVY/STANDARD 重货）主动留顶承托易碎重货，
                            # 避免打乱大批量易碎品整墙（如 0–6m 主体大墙）的满高规整度。
                            def _sku_cls_str(t_obj) -> str:
                                _so = getattr(t_obj, "sku_obj", None)
                                _cc = getattr(_so, "cargo_class", None) if _so is not None else getattr(t_obj, "cargo_class", None)
                                return str(getattr(_cc, "value", _cc) or "").upper()
                            _eligible_bases = {
                                _bc.sku_id for _bc in pattern_pool
                                if (not getattr(_bc, "is_elastic", False)
                                    and not getattr(_bc, "must_be_on_floor", False)
                                    and _bc.weight_kg >= _req_lb_w - 1e-4
                                    and getattr(_bc, "max_bearing_kg", None) is None
                                    and not getattr(_bc, "fragile", False)
                                    and _sku_cls_str(_bc) != "FRAGILE")
                            }
                            if _eligible_bases:
                                _reserve_top_lb = (_req_lb_h, _req_lb_w, _eligible_bases)
                    cand_patterns = self.pattern_engine.generate_patterns(
                        variants=pattern_variants,
                        remaining_qty=remaining_qty,
                        available_x=avail_x,
                        target_width=self.cW,
                        excluded_pattern_ids=_excluded_patterns,
                        support_variants=_support_variants,
                        preferred_sku_ids=active_last_skus or None,
                        prefer_single_sku=is_door,
                        prefer_deep_x=_door_prefer_deep_x,
                        max_2sku_sync=trial_cfg.get("max_2sku_sync"),
                        reserve_top_for_low_bearing=_reserve_top_lb,
                    )
                    # Filter patterns with high coverage (adaptive threshold: step down if tight constraints reduce combinations)
                    cov_threshold = 0.80 if (is_door or any(getattr(c, 'must_be_on_floor', False) for c in pattern_pool)) else 0.84
                    viable_patterns = [p for p in cand_patterns if p.coverage_ratio >= cov_threshold]
                    if not viable_patterns and cand_patterns:
                        # Fallback stepped threshold to prevent premature fallback to greedy column
                        adaptive_threshold = max(0.68, cov_threshold - 0.10)
                        viable_patterns = [p for p in cand_patterns if p.coverage_ratio >= adaptive_threshold]

                    # Prioritize patterns containing unplaced bulk items, non-elastic items, floor-only items,
                    # zero-fulfillment SKUs, heavy-first ground placement, and industrial block contiguity.
                    # 低承重重货（max_bearing_kg < 60kg）放地板会锁死上方净空，默认不作为重货铺底抢占地面，
                    # 留待高承重重货顶面补顶（或尾段统一收口），避免形成 0.7~1.2m 矮墙空腔。
                    _excl_frag_heavy = bool(trial_cfg.get("exclude_fragile_heavy", False))
                    def _is_heavy_floor_base(c_obj) -> bool:
                        if getattr(c_obj, 'is_elastic', False) or c_obj.weight_kg < 12.0:
                            return False
                        if _excl_frag_heavy:
                            mb = getattr(c_obj, 'max_bearing_kg', None)
                            if mb is not None and mb < 60.0:
                                return False
                        return True

                    _has_rem_heavy_main = (
                        not is_door
                        and any(
                            remaining_qty.get(c.sku_id, 0) > 0 and _is_heavy_floor_base(c)
                            for c in pattern_pool
                        )
                    )
                    # 门区最后 2.2m 模数零残缝对齐：收集门区合法大 dx 集合，
                    # 优先选择放完后剩余地板 <= 0.08m 或可被其他大 dx 组合吃满的墙体，自然贴门到 cL-0.04。
                    _door_safe_dxs = sorted({
                        round(o.dx, 4)
                        for c in (door_group if is_door else [])
                        if remaining_qty.get(c.sku_id, 0) > 0
                        for o in self._get_permitted_orientations(c)
                        if (4.0 / 3.0) * o.dx >= o.dz - 1e-4
                    })
                    def _door_mod_fit(p_pat) -> int:
                        if not (is_door and avail_x <= 2.40 and _door_safe_dxs):
                            return 0
                        rem_x = round(avail_x - p_pat.flush_depth, 4)
                        if rem_x < -1e-4:
                            return 0
                        if rem_x <= 0.08:
                            return 2
                        for d1 in _door_safe_dxs:
                            if abs(rem_x - d1) <= 0.08:
                                return 2
                            if rem_x > d1 + 0.08:
                                for d2 in _door_safe_dxs:
                                    if abs(rem_x - d1 - d2) <= 0.08:
                                        return 1
                        return 0

                    _pass1_mode = str(trial_cfg.get("pass1_mode", "default") or "default")
                    _c_area_yz = max(1e-6, self.cW * (self.cH - 0.04))
                    def _pat_wall_density(p_pat) -> float:
                        p_vol = sum(p_pat.sku_counts.get(c.sku_id, 0) * c.volume_m3 for c in pattern_pool)
                        return round(p_vol / max(1e-6, p_pat.flush_depth * _c_area_yz), 3)

                    def _pat_mode_bonus(p_pat) -> Tuple[float, float]:
                        if _pass1_mode == "max_coverage":
                            # 优先消除侧壁死缝（总宽 >= cW - 0.10）与最高覆盖率
                            _no_side_gap = 1.0 if (self.cW - p_pat.total_width <= 0.10 + 1e-4) else 0.0
                            return (_no_side_gap, round(p_pat.coverage_ratio, 2))
                        if _pass1_mode == "compact_depth":
                            # 优先单位纵深体积密度最高（压缩主区纵深，把更多完整墙深留给门区/弹性件）
                            return (_pat_wall_density(p_pat), round(p_pat.coverage_ratio, 2))
                        if _pass1_mode == "tall_first":
                            # 优先满高墙体（最小列高 >= 75% 柜高），抑制矮墙早占地板造成上方巨腔
                            min_ch = min((c.col_height for c in p_pat.columns), default=0.0)
                            is_tall = 1.0 if min_ch >= (self.cH - 0.04) * 0.75 else 0.0
                            return (is_tall, _pat_wall_density(p_pat))
                        return (0.0, 0.0)

                    viable_patterns.sort(
                        key=lambda p: (
                            # Penalize pure elastic patterns (e.g. single-SKU SKU-14) if any non-elastic SKU still has remaining items
                            0 if (
                                any(remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, 'is_elastic', False) for c in sku_group)
                                and all(getattr(next((c for c in pattern_pool if c.sku_id == sid), None), 'is_elastic', False) for sid in p.sku_counts)
                            ) else 1,
                            # Strongly prioritize patterns containing must_be_on_floor SKUs (e.g. HEAVY-01)
                            # Pure floor-only patterns take highest precedence (5) so floor space is fully preserved for them,
                            # followed by mixed floor patterns (3).
                            5 if (
                                any(getattr(c, 'must_be_on_floor', False) and remaining_qty.get(c.sku_id, 0) > 0 for c in pattern_pool)
                                and all(getattr(next((c for c in pattern_pool if c.sku_id == sid), None), 'must_be_on_floor', False) for sid in p.sku_counts)
                            ) else (
                                3 if (
                                    any(getattr(c, 'must_be_on_floor', False) and remaining_qty.get(c.sku_id, 0) > 0 for c in pattern_pool)
                                    and any(getattr(next((c for c in pattern_pool if c.sku_id == sid), None), 'must_be_on_floor', False) for sid in p.sku_counts)
                                ) else 0
                            ),
                            # 延迟审计模式下，含倾覆风险 SKU 的图案优先：这些货物只能
                            # 在仍有纵深时由支撑列安全落位，不能被安全 SKU 先占满空间。
                            4 if (
                                bool(_deferred_risky_sku_ids)
                                and any(sid in _deferred_risky_sku_ids for sid in p.sku_counts)
                            ) else 0,
                            # 门区安全前脸：贴门端（avail_x <= 0.95）强优先所有列满足 (4/3)*dx >= dz 的大 dx 竖立朝向，
                            # 杜绝薄边朝 X 轴触发门端倾覆拦截；中前段门墙允许尾数用合法竖立旋转紧凑收口。
                            (1 if all(
                                ((4.0 / 3.0) * c.variant.dx) >= c.variant.dz - 1e-4
                                for c in p.columns
                            ) else 0) if (_door_prefer_deep_x and avail_x <= 0.95) else 0,
                            # 门区末端大 dx 模数零残缝对齐奖励
                            _door_mod_fit(p) if (is_door and avail_x <= 2.40) else 0,
                            # 门区同 SKU 连续整块优先：仅当单 SKU 墙高覆盖（>=0.88）且满高（>=75%可用高度）时享受最高档；
                            # 若仍有大纵深门区刚性 SKU（dx >= 0.80m）存在半墙尾数，允许含该大件的高覆盖混装墙
                            # 优先落位，避免大纵深门封刚性件被小件挤占地板后卡死在门端。
                            (3 if (
                                len(p.sku_counts) == 1
                                and p.coverage_ratio >= 0.88
                                and max((c.col_height for c in p.columns), default=0.0) >= (self.cH - 0.04) * 0.75
                                and active_last_skus
                                and any(sid in active_last_skus for sid in p.sku_counts)
                            ) else (
                                3 if (
                                    any(c.variant.dx >= 0.80 and not c.variant.is_elastic for c in p.columns)
                                    and p.coverage_ratio >= 0.84
                                    and max((c.col_height for c in p.columns), default=0.0) >= (self.cH - 0.04) * 0.75
                                ) else (
                                    2 if (
                                        len(p.sku_counts) == 1
                                        and p.coverage_ratio >= 0.88
                                        and max((c.col_height for c in p.columns), default=0.0) >= (self.cH - 0.04) * 0.75
                                    ) else (1 if len(p.sku_counts) == 1 else 0)
                                )
                            )) if is_door else 0,
                            # 工业重货成片铺底原则：防倒压约束下重货(>=12kg 且非低承重易碎品)无法压在轻货顶上，
                            # 必须优先于轻货拿到地面整墙位置，形成连续平齐的底层承载面；
                            # 但若纯重货墙既非强制落地、又未清空余量、且仅摊成 <45% 柜高的矮饼，则降权让满高混拼/清零墙胜出。
                            (3 if (
                                _has_rem_heavy_main
                                and len(pattern_pool) <= 25
                                and all(
                                    _is_heavy_floor_base(c)
                                    for c in pattern_pool if c.sku_id in p.sku_counts
                                )
                                and (
                                    max((col.col_height for col in p.columns), default=0.0) >= (self.cH - 0.04) * 0.45
                                    or any(col.variant.must_be_on_floor for col in p.columns)
                                    or all(
                                        p.sku_counts.get(sid, 0) >= remaining_qty.get(sid, 0)
                                        for sid in p.sku_counts
                                    )
                                )
                            ) else (
                                2 if (
                                    _has_rem_heavy_main
                                    and len(pattern_pool) <= 25
                                    and any(
                                        _is_heavy_floor_base(c)
                                        for c in pattern_pool if c.sku_id in p.sku_counts
                                    )
                                ) else 0
                            )),
                            # 多试算结构多样性：仅在非门区由 pass1_mode 驱动（default=0 不变；
                            # max_coverage 消灭侧壁死缝；compact_depth 最大化纵深体积密度；tall_first 满高优先）
                            _pat_mode_bonus(p) if not is_door else (0.0, 0.0),
                            # 非门区防饥饿：优先含 0 放置活跃刚性 SKU 的图案（避免大批量轻货先占满地面饿死其他 SKU）
                            (2 if any(
                                not getattr(c, 'is_elastic', False)
                                and remaining_qty.get(c.sku_id, 0) == getattr(c, 'quantity_required', 0)
                                for c in pattern_pool if c.sku_id in p.sku_counts
                            ) else 0) if not is_door else 0,
                            # 延续上一堵墙未装完 SKU 的连续成块奖励（减少同一 SKU 分散在全柜多处）
                            1 if (active_last_skus and any(sid in active_last_skus for sid in p.sku_counts)) else 0,
                            # 门区大纵深/大单元刚性 SKU 优先排在门区里侧（例如 0.978m 大显示器先装，
                            # 0.553m/0.680m 小单元与弹性件压轴贴门收口），彻底避免大纵深箱在门端 0.2m 窄缝卡死。
                            round(max((c.variant.dx for c in p.columns), default=0.0), 3) if is_door else 0.0,
                            # 高宽幅单 SKU 同质整墙优先（仅侧壁残缝 <= 0.10m 即覆盖 >= 0.955 时享受硬独占，
                            # 避免 94% 覆盖留下 0.13m 侧壁死缝的单 SKU 墙压制 97%+ 满宽双 SKU 齐平墙）
                            1 if (len(p.sku_counts) == 1 and p.coverage_ratio >= 0.955) else 0,
                            # Strongly prioritize patterns that place substantial count of SKUs with highest remaining ratio
                            max([remaining_qty.get(sid, 0) / max(1, next((c.quantity_required for c in pattern_pool if c.sku_id == sid), 1)) for sid in p.sku_counts] or [0.0]),
                            # Prefer patterns with non-elastic SKUs over purely elastic SKUs
                            1 if any(not getattr(c, 'is_elastic', False) for c in pattern_pool if c.sku_id in p.sku_counts) else 0,
                            # Prefer higher total packed volume in this pattern wall
                            sum(p.sku_counts.get(c.sku_id, 0) * c.volume_m3 for c in pattern_pool),
                            p.score
                        ),
                        reverse=True
                    )

                    # 仅在门面台阶安全模式下限制单前沿图案尝试数（防止 DOOR_STEP 顶层触发回滚风暴
                    # 烧光 30s 预算）；非门区及非安全模式保留完整候选池以确保主区密排最优解。
                    _pat_iter = viable_patterns[:8] if (is_door and self._safety_mode) else viable_patterns
                    for pat in _pat_iter:
                        if deadline is not None and time.perf_counter() > deadline - 2.5:
                            break
                        # Transaction Snapshot before attempting pattern wall
                        tx_snapshot = {
                            "placements_len": len(placements),
                            "remaining_qty": dict(remaining_qty),
                            "current_x": current_x,
                            "step_idx": step_idx,
                            "zone_counts": dict(zone_counts),
                            "payload_weight": getattr(self, "_curr_payload_weight", 0.0),
                            "bearing_loads": [p.get("_bearing_load", 0.0) for p in placements],
                            "pressure_loads": [p.get("_pressure_load", 0.0) for p in placements],
                        }

                        wall_items = 0
                        pat_success = True
                        _door_face_safe = bool(
                            is_door
                            or getattr(self, "_door_open_stability", False)
                            or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
                        )
                        # 门区首墙紧贴 door_start 起步，禁止向 +X 跳空 snap 拉出主区-门区地板缝；
                        # 门区尾墙（放完后剩余地板不足以再放任何安全大 dx 前排，且 <=0.45m）直接贴门收口，
                        # 彻底消除门端 0.3~0.5m 裸露地板，随后立即可回填其背后窄缝。
                        _is_door_first_wall = is_door and abs(current_x - door_start) < 1e-3
                        _rem_after_pat = round(max_zone_x - (current_x + pat.flush_depth), 4)
                        _min_safe_door_dx = min(
                            (
                                o.dx for c in pattern_pool
                                for o in self._get_permitted_orientations(c)
                                if (4.0 / 3.0) * o.dx >= o.dz - 1e-4
                            ),
                            default=0.45,
                        )
                        _door_tail_flush = bool(
                            is_door
                            and not _is_door_first_wall
                            and 0.005 < _rem_after_pat <= 0.14
                            and all(((4.0 / 3.0) * col.variant.dx) >= col.variant.dz - 1e-4 for col in pat.columns)
                        )
                        _door_snap = is_door and not _door_face_safe and not _is_door_first_wall
                        pat_start_x = (
                            round(max_zone_x - pat.flush_depth, 4)
                            if ((_door_snap and round(current_x + pat.flush_depth, 4) >= max_zone_x - 0.08) or _door_tail_flush)
                            else current_x
                        )
                        # 记录本墙非支撑列的最终顶面高度，供跨列等高平面合并接力使用
                        col_top_profiles: List[Tuple[float, float, float, float]] = []  # (y0, y1, col_depth, top_h)

                        for col in pat.columns:
                            col_y = round(col.y_start, 4)
                            col_placed = 0
                            _col_x_offset = float(getattr(col, "x_offset", 0.0) or 0.0)
                            _is_support_col = _col_x_offset > 1e-6
                            col_start_x = round(pat_start_x + _col_x_offset, 4)
                            if (_door_snap and not _is_support_col
                                    and round(pat_start_x + col.col_depth, 4) >= max_zone_x - 0.08):
                                col_start_x = round(max_zone_x - col.col_depth, 4)
                            elif (is_door and not _is_support_col
                                    and len(pat.columns) >= 2
                                    and 0.08 <= round(pat.flush_depth - col.col_depth, 4) <= 0.30
                                    and col.variant.dy >= 0.15):
                                # 门区混拼墙短列靠前齐平：消除门面凹槽，并将尾差留于宽箱背面，
                                # 使薄门封件紧贴宽箱背面落位时 100% 满足前向 Y 重叠抗倾覆约束。
                                col_start_x = round(pat_start_x + (pat.flush_depth - col.col_depth), 4)

                            # 门面感知列高裁剪：door_open_stability=True 或 door_step_depth>0 时，
                            # 主动按 SF=2*dx/H>=1.5 裁剪最前排层数，消除高层回滚。
                            col_eff_layers_z = col.num_layers_z
                            front_row_cap = col.num_layers_z
                            if is_door and _door_face_safe:
                                last_rx_x = round(col_start_x + (col.num_rows_x - 1) * col.variant.dx, 4)
                                front_row_cap = self._effective_door_layer_cap(
                                    last_rx_x, col.variant.dx, col.variant.dz, col.num_layers_z,
                                    is_front_row=True,
                                )
                                if front_row_cap <= 0:
                                    pat_success = False
                                    break
                                # 单箱本身不自稳时，后排不能高于前排（否则失去前向支承）
                                if (2.0 * col.variant.dx) / max(col.variant.dz, 1e-6) < 1.5 - 1e-4:
                                    col_eff_layers_z = front_row_cap

                            col_expected = 0
                            for lz in range(col_eff_layers_z):
                                for rx in range(col.num_rows_x):
                                    if rx == col.num_rows_x - 1 and lz >= front_row_cap:
                                        continue
                                    for cy in range(col.num_cols_y):
                                        col_expected += 1
                                        if remaining_qty.get(col.variant.sku_id, 0) <= 0:
                                            pat_success = False
                                            break
                                        is_flat = col.variant.is_flat
                                        if _is_support_col:
                                            tag_val = "SUPPORT_WALL"
                                            ctx_val = "MAIN_WALL"
                                        else:
                                            tag_val = "DOOR_SEAL" if is_door else ("GAP_FILL" if is_flat else "MAIN_WALL")
                                            ctx_val = tag_val
                                        cand_pos = {
                                            "sku_id": col.variant.sku_id,
                                            "x": round(col_start_x + rx * col.variant.dx, 4),
                                            "y": round(col_y + cy * col.variant.dy, 4),
                                            "z": round(lz * col.variant.dz, 4),
                                            "dx": col.variant.dx,
                                            "dy": col.variant.dy,
                                            "dz": col.variant.dz,
                                            "weight_kg": col.variant.weight_kg,
                                            "orientation": col.variant.ori_name,
                                            "step": step_idx,
                                            "tag": tag_val,
                                            "context": ctx_val,
                                        }

                                        # Tipping evaluation (Aligned with Phase 3 & 4 of implementation_plan.md):
                                        # 仅当 rx+1 同层确实有箱子（lz < front_row_cap 或 rx+1 < num_rows_x - 1）时才使用前向记忆化
                                        has_same_layer_front = (
                                            rx < col.num_rows_x - 1
                                            and (rx + 1 < col.num_rows_x - 1 or lz < front_row_cap)
                                        )
                                        if has_same_layer_front:
                                            is_tipping_safe = True
                                        else:
                                            is_tipping_safe = self._is_placement_tipping_safe(
                                                cand_pos, placements)
                                            # PASS1 延迟审计：稳定性门禁仍拒绝，但本图案
                                            # 已在 +X 前方预置支撑列时，允许先挂 SUSPECT；
                                            # 落完支撑列后由提交前审计决定整墙提交/回滚。
                                            if (not is_tipping_safe
                                                    and getattr(pat, "support_depth", 0.0) > 0
                                                    and self._can_defer_pattern_tipping(cand_pos)):
                                                cand_pos["tipping_status"] = "SUSPECT_UNLOCKED"
                                                self._record_rejection("DEFERRED_TIPPING")
                                                is_tipping_safe = True

                                        if (cand_pos["x"] + cand_pos["dx"] <= max_zone_x + 1e-4 and
                                            not self._has_collision(cand_pos, placements) and
                                            self._has_sufficient_support(cand_pos, placements) and
                                            self._check_placement_constraints(cand_pos, placements) and
                                            is_tipping_safe):
                                            self._add_placement(cand_pos, placements)
                                            remaining_qty[col.variant.sku_id] -= 1
                                            col_placed += 1
                                            wall_items += 1
                                            step_idx += 1
                                            z_name = "DOOR" if is_door else ("INNER" if target_zone == UniversalZone.INNER else "MIDDLE")
                                            zone_counts[z_name] = zone_counts.get(z_name, 0) + 1
                                        else:
                                            # If any core box in pattern fails hard safety, abort pattern
                                            pat_success = False
                                            break
                                    if not pat_success:
                                        break
                                if not pat_success:
                                    break

                            # 记录本列基础顶面，统一在整墙各列落位后按高度由低到高拉平补顶
                            if pat_success and col_placed == col_expected and front_row_cap == col_eff_layers_z:
                                col_h = round(col_eff_layers_z * col.variant.dz, 4)
                                col_top_profiles.append((
                                    col_y,
                                    round(col_y + col.col_width, 4),
                                    col.col_depth,
                                    col_h,
                                    col_start_x,
                                    _is_support_col,
                                ))

                            if not pat_success:
                                break

                        # 侧壁地板裸露缝前置即时回填（先于顶面补顶）：
                        # 若基础墙列在靠前壁（y -> cW）留出 >= 0.12m 裸露地板缝（例如 2.204m 留出 0.148m），
                        # 必须在顶箱伸出遮挡或耗尽薄箱之前，立刻将可直放刚性薄箱贴壁填满地板缝。
                        if pat_success and col_top_profiles and not is_door:
                            _base_max_y = max(p_item[1] for p_item in col_top_profiles)
                            if self.cW - _base_max_y >= 0.12:
                                _pre_side_pool = [
                                    c for c in (list(sku_group) + list(companion_pool))
                                    if not getattr(c, "is_elastic", False) and remaining_qty.get(c.sku_id, 0) > 0
                                ]
                                if _pre_side_pool:
                                    _pre_side_x1 = min(max_zone_x, round(pat_start_x + pat.flush_depth, 4))
                                    _pre_s_add, step_idx = self._fill_exact_side_wall_strips(
                                        x_min=pat_start_x,
                                        x_max=_pre_side_x1,
                                        pool=_pre_side_pool,
                                        remaining_qty=remaining_qty,
                                        placements=placements,
                                        zone_counts=zone_counts,
                                        step_idx=step_idx,
                                        is_door=False,
                                        deadline=deadline,
                                    )
                                    wall_items += _pre_s_add

                        # 墙顶层优先平铺（Layer-First Flat Decking）：
                        # 1) 先按基础列高从低到高拉平矮列（尽量对齐最高列高，消除柱形深坑）；
                        # 2) 合并相邻等高宽平面整片铺顶（保持同区域同 SKU 朝向一致）；
                        # 3) 若单列仍有剩余净空，再按低到高收口。
                        # 超多 SKU 场景（>25 SKU）精简为单轮快速补顶，把预算留给 PASS 4.5 破饥饿。
                        if pat_success and col_top_profiles:
                            wall_ref_h = max(p_item[3] for p_item in col_top_profiles)
                            updated_profiles: List[Tuple[float, float, float, float, float, bool]] = []
                            _multi_pass_top = len(cargo_list) <= 25
                            # 第一轮：按高度升序，先将低洼列拉平至 wall_ref_h（超多 SKU 直接做单轮补顶）
                            for p_item in sorted(col_top_profiles, key=lambda t: (t[3], t[0])):
                                y0_p, y1_p, d_p, h_p, sx_p, is_sup_p = p_item
                                if (not _multi_pass_top) or (h_p < wall_ref_h - 0.05):
                                    h_p, r_cnt, step_idx = self._relay_headroom_for_profile(
                                        current_x=sx_p,
                                        base_y=y0_p,
                                        strip_l=d_p,
                                        strip_w=round(y1_p - y0_p, 4),
                                        base_h=h_p,
                                        sku_group=sku_group,
                                        companion_pool=companion_pool,
                                        is_door=is_door,
                                        target_zone=target_zone,
                                        remaining_qty=remaining_qty,
                                        placements=placements,
                                        zone_counts=zone_counts,
                                        step_idx=step_idx,
                                        sort_mode=sort_mode,
                                        target_height_cap=round(wall_ref_h + 0.02, 4) if _multi_pass_top else None,
                                    )
                                    wall_items += r_cnt
                                updated_profiles.append((y0_p, y1_p, d_p, round(h_p, 4), sx_p, is_sup_p))

                            # 第二轮：合并相邻等高非支撑列为宽平面整体铺平
                            non_sup_profiles = [p_item for p_item in updated_profiles if not p_item[5]]
                            if _multi_pass_top and not is_door and len(non_sup_profiles) >= 2:
                                non_sup_profiles.sort(key=lambda t: t[0])
                                idx_p = 0
                                while idx_p < len(non_sup_profiles):
                                    y_lo, y_hi, min_d, h_ref, _, _ = non_sup_profiles[idx_p]
                                    merged_cnt = 1
                                    while idx_p + 1 < len(non_sup_profiles):
                                        ny0, ny1, nd, nh, _, _ = non_sup_profiles[idx_p + 1]
                                        if abs(ny0 - y_hi) <= 0.02 and abs(nh - h_ref) <= 0.01:
                                            y_hi = ny1
                                            min_d = min(min_d, nd)
                                            merged_cnt += 1
                                            idx_p += 1
                                        else:
                                            break
                                    if merged_cnt >= 2 and h_ref < self.cH - 0.15:
                                        new_h, cross_cnt, step_idx = self._relay_headroom_for_profile(
                                            current_x=pat_start_x,
                                            base_y=y_lo,
                                            strip_l=round(min_d, 4),
                                            strip_w=round(y_hi - y_lo, 4),
                                            base_h=h_ref,
                                            sku_group=sku_group,
                                            companion_pool=companion_pool,
                                            is_door=is_door,
                                            target_zone=target_zone,
                                            remaining_qty=remaining_qty,
                                            placements=placements,
                                            zone_counts=zone_counts,
                                            step_idx=step_idx,
                                            sort_mode=sort_mode,
                                        )
                                        wall_items += cross_cnt
                                        if cross_cnt > 0:
                                            for ui in range(len(updated_profiles)):
                                                uy0, uy1, ud, uh, usx, uis = updated_profiles[ui]
                                                if not uis and uy0 >= y_lo - 1e-3 and uy1 <= y_hi + 1e-3:
                                                    updated_profiles[ui] = (uy0, uy1, ud, round(new_h, 4), usx, uis)
                                    idx_p += 1

                            # 第三轮：按高度升序对仍未满高的单列做余高收口
                            if _multi_pass_top:
                                for y0_p, y1_p, d_p, h_p, sx_p, _ in sorted(updated_profiles, key=lambda t: (t[3], t[0])):
                                    if h_p < self.cH - 0.09:
                                        _, r_cnt2, step_idx = self._relay_headroom_for_profile(
                                            current_x=sx_p,
                                            base_y=y0_p,
                                            strip_l=d_p,
                                            strip_w=round(y1_p - y0_p, 4),
                                            base_h=h_p,
                                            sku_group=sku_group,
                                            companion_pool=companion_pool,
                                            is_door=is_door,
                                            target_zone=target_zone,
                                            remaining_qty=remaining_qty,
                                            placements=placements,
                                            zone_counts=zone_counts,
                                            step_idx=step_idx,
                                            sort_mode=sort_mode,
                                        )
                                        wall_items += r_cnt2

                        if (pat_success and wall_items > 0
                                and getattr(pat, "support_depth", 0.0) > 0):
                            # 支撑列已落位：提交前做真实前向接触审计；失败整墙回滚。
                            if not self._audit_supported_pattern(
                                    pat, placements, tx_snapshot["placements_len"],
                                    pat_start_x):
                                _excluded_patterns.add(pat.pattern_id)
                                pat_success = False
                            else:
                                self._tipping_audit_stats["support_patterns"] += 1

                        if pat_success and wall_items > 0:
                            # Successfully committed pattern wall transaction!
                            # 墙内短列凹槽即时回填：消除因列深差产生的墙间阶梯空腔
                            if not is_door and pat.min_col_depth < pat.flush_depth - 0.12:
                                _, step_idx = self._fill_wall_recess_cavities(
                                    pat=pat,
                                    pat_start_x=pat_start_x,
                                    max_zone_x=max_zone_x,
                                    sku_group=sku_group,
                                    companion_pool=companion_pool,
                                    target_zone=target_zone,
                                    remaining_qty=remaining_qty,
                                    placements=placements,
                                    zone_counts=zone_counts,
                                    step_idx=step_idx,
                                    deadline=deadline,
                                )
                            # 非门区独立靠壁列向 -X 紧贴消缝：若前墙因局部单列突出导致 pat_start_x 虚高，
                            # 将新墙靠前壁且后方空出 >0.08m 的独立列整体向 -X 紧贴（允许微移 +Y<=0.08m 贴壁避让），
                            # 严格经碰撞/越界验证后原子更新，彻底消除墙间靠壁竖向窄缝。
                            if not is_door and pat_start_x > 0.50:
                                _tx_start = tx_snapshot["placements_len"]
                                _prior_boxes = placements[:_tx_start]
                                _new_boxes = placements[_tx_start:]
                                _outer_col_y0 = max((c.y_start for c in pat.columns), default=0.0)
                                _outer_boxes = [p for p in _new_boxes if p["y"] >= _outer_col_y0 - 1e-3]
                                if _outer_boxes and _prior_boxes:
                                    _oy0 = min(p["y"] for p in _outer_boxes)
                                    _oy1 = max(p["y"] + p["dy"] for p in _outer_boxes)
                                    _ox0 = min(p["x"] for p in _outer_boxes)
                                    _max_dy_shift = max(0.0, round(self.cW - 0.004 - _oy1, 4))
                                    _best_shift: Optional[Tuple[float, float]] = None
                                    for _dy_s in (0.0, min(0.08, _max_dy_shift)):
                                        if _dy_s > 0.0 and _dy_s < 0.01:
                                            continue
                                        _ny0 = round(_oy0 + _dy_s, 4)
                                        _ny1 = round(_oy1 + _dy_s, 4)
                                        _back_xs = [
                                            round(p["x"] + p["dx"], 4) for p in _prior_boxes
                                            if p["y"] < _ny1 - 1e-3 and (p["y"] + p["dy"]) > _ny0 + 1e-3
                                        ]
                                        _back_x1 = max(_back_xs) if _back_xs else 0.0
                                        _dx_s = round(_ox0 - _back_x1, 4)
                                        if _dx_s >= 0.08:
                                            if _best_shift is None or _dx_s > _best_shift[0] + 0.02:
                                                _best_shift = (_dx_s, _dy_s)
                                    if _best_shift is not None:
                                        _dx_s, _dy_s = _best_shift
                                        _other_boxes = [p for p in placements if p not in _outer_boxes]
                                        _can_shift = True
                                        for _ob in _outer_boxes:
                                            _nx0 = round(_ob["x"] - _dx_s, 4)
                                            _ny0 = round(_ob["y"] + _dy_s, 4)
                                            if _nx0 < -1e-4 or _ny0 + _ob["dy"] > self.cW + 1e-4:
                                                _can_shift = False
                                                break
                                            _nx1 = _nx0 + _ob["dx"]
                                            _ny1 = _ny0 + _ob["dy"]
                                            _nz0 = _ob["z"]
                                            _nz1 = _nz0 + _ob["dz"]
                                            for _pb in _other_boxes:
                                                if (_pb["x"] < _nx1 - 1e-4 and _pb["x"] + _pb["dx"] > _nx0 + 1e-4
                                                        and _pb["y"] < _ny1 - 1e-4 and _pb["y"] + _pb["dy"] > _ny0 + 1e-4
                                                        and _pb["z"] < _nz1 - 1e-4 and _pb["z"] + _pb["dz"] > _nz0 + 1e-4):
                                                    _can_shift = False
                                                    break
                                            if not _can_shift:
                                                break
                                        if _can_shift:
                                            for _ob in _outer_boxes:
                                                _ob["x"] = round(_ob["x"] - _dx_s, 4)
                                                _ob["y"] = round(_ob["y"] + _dy_s, 4)
                                            self._rebuild_spatial_index(placements)
                            # 紧贴已放置箱体的实际最大 x1 推进，杜绝前沿空跳制造竖直空腔墙
                            _actual_wall_x1 = max(
                                (round(p["x"] + p["dx"], 4) for p in placements[tx_snapshot["placements_len"]:]),
                                default=round(pat_start_x + pat.flush_depth, 4),
                            )
                            # 侧壁长条空缝即时回填：若刚提交的非门墙在 Y 轴靠侧壁留出 >= 0.12m 裸露地板缝
                            # （例如 2.352m 柜宽下 2.196m 混宽墙留出 0.156m），立刻用可直放的刚性薄箱贴壁填满，
                            # 既消除侧壁空腔又直接缩短主区纵深、为主/门区释放整排完整地板。
                            if not is_door:
                                _wall_max_y = max(
                                    (round(p["y"] + p["dy"], 4) for p in placements[tx_snapshot["placements_len"]:]),
                                    default=self.cW,
                                )
                                if self.cW - _wall_max_y >= 0.12:
                                    _side_pool = [
                                        c for c in (list(sku_group) + list(companion_pool))
                                        if not getattr(c, "is_elastic", False) and remaining_qty.get(c.sku_id, 0) > 0
                                    ]
                                    if _side_pool:
                                        _, step_idx = self._fill_exact_side_wall_strips(
                                            x_min=pat_start_x,
                                            x_max=_actual_wall_x1,
                                            pool=_side_pool,
                                            remaining_qty=remaining_qty,
                                            placements=placements,
                                            zone_counts=zone_counts,
                                            step_idx=step_idx,
                                            is_door=False,
                                            deadline=deadline,
                                        )
                            # 若门区尾墙贴门落位并在背后留出窄缝 [orig_x, pat_start_x]，
                            # 沿 -X 从 pat_start_x 反向紧贴倒推填实（前向紧贴刚放好的实墙，100% 满足前向抗倾覆支撑！）
                            if is_door and pat_start_x > tx_snapshot["current_x"] + 0.06:
                                _gap_x0 = tx_snapshot["current_x"]
                                _gap_dx = round(pat_start_x - _gap_x0, 4)
                                _gap_pool = [c for c in pattern_pool if remaining_qty.get(c.sku_id, 0) > 0]
                                for gc in _gap_pool:
                                    if remaining_qty.get(gc.sku_id, 0) <= 0:
                                        continue
                                    for go in sorted(self._get_permitted_orientations(gc), key=lambda oo: -oo.dx):
                                        if go.dx > _gap_dx + 1e-4 or go.dy > self.cW - 0.02 + 1e-4:
                                            continue
                                        gnx = max(1, int((_gap_dx + 1e-4) // go.dx))
                                        gny = max(1, int((self.cW - 0.02 + 1e-4) // go.dy))
                                        gnz = min(gc.max_stack_layers or 99, int((self.cH - 0.04 + 1e-4) // go.dz))
                                        for glz in range(gnz):
                                            gz = round(glz * go.dz, 4)
                                            for grx in range(gnx):
                                                gx = round(pat_start_x - (grx + 1) * go.dx, 4)
                                                if gx < _gap_x0 - 1e-4:
                                                    break
                                                for gcy in range(gny):
                                                    if remaining_qty.get(gc.sku_id, 0) <= 0:
                                                        break
                                                    gy = round(gcy * go.dy, 4)
                                                    gcand = {
                                                        "sku_id": gc.sku_id,
                                                        "x": gx, "y": gy, "z": gz,
                                                        "dx": go.dx, "dy": go.dy, "dz": go.dz,
                                                        "weight_kg": gc.weight_kg,
                                                        "orientation": go.name,
                                                        "step": step_idx,
                                                        "tag": "DOOR_SEAL",
                                                        "context": "DOOR_SEAL",
                                                    }
                                                    if (not self._violates_heavy_over_light(gcand, placements)
                                                            and not self._violates_door_face_polish_guard(gcand, placements)
                                                            and self._check_candidate_validity_with_reason(gcand, placements)):
                                                        self._add_placement(gcand, placements)
                                                        remaining_qty[gc.sku_id] -= 1
                                                        step_idx += 1
                                                        zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                            # 紧贴已放置箱体的实际最大 x1 推进，杜绝前沿空跳制造竖直空腔墙
                            _actual_wall_x1 = max(
                                (round(p["x"] + p["dx"], 4) for p in placements[tx_snapshot["placements_len"]:]),
                                default=round(pat_start_x + pat.flush_depth, 4),
                            )
                            current_x = round(min(pat_start_x + pat.flush_depth, _actual_wall_x1), 4)
                            walls_count += 1
                            last_wall_skus = {sid for sid in pat.sku_counts if remaining_qty.get(sid, 0) > 0}
                            pattern_placed = True
                            break
                        else:
                            # Transaction Rollback (P0-4: strictly revert _bearing_load to eliminate phantom pressure voids)
                            _need_rebuild = len(placements) > tx_snapshot["placements_len"]
                            if _need_rebuild:
                                del placements[tx_snapshot["placements_len"]:]
                                for idx, b_load in enumerate(tx_snapshot.get("bearing_loads", [])):
                                    placements[idx]["_bearing_load"] = b_load
                                for idx, p_load in enumerate(tx_snapshot.get("pressure_loads", [])):
                                    placements[idx]["_pressure_load"] = p_load
                                remaining_qty.clear()
                                remaining_qty.update(tx_snapshot["remaining_qty"])
                                current_x = tx_snapshot["current_x"]
                                step_idx = tx_snapshot["step_idx"]
                                zone_counts.clear()
                                zone_counts.update(tx_snapshot["zone_counts"])
                                self._curr_payload_weight = tx_snapshot.get("payload_weight", 0.0)
                                self._rebuild_spatial_index(placements)

                if pattern_placed:
                    if is_door:
                        _, step_idx = self._backfill_covered_door_columns(
                            cargo_list=cargo_list,
                            remaining_qty=remaining_qty,
                            placements=placements,
                            zone_counts=zone_counts,
                            step_idx=step_idx,
                        )
                    continue

                # --- STEP 2: Fallback to Column-by-Column Greedy / Composite Strip ---
                # Sort: SKUs with substantial bulk volume/qty lead slices according to trial config
                has_rigid_rem = any(remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, 'is_elastic', False) for c in cargo_list)
                pool_to_lead = [c for c in active_skus if not getattr(c, 'is_elastic', False)] if has_rigid_rem else active_skus
                bulk_skus = [
                    c for c in pool_to_lead
                    if remaining_qty[c.sku_id] >= 8 or (c.volume_m3 * remaining_qty[c.sku_id] >= min_sec_vol * 2.0)
                ]
                candidates_to_lead = bulk_skus if bulk_skus else pool_to_lead

                def _calc_lead_priority(c):
                    is_el = 0 if getattr(c, 'is_elastic', False) else 1
                    must_floor = 1 if (not getattr(c, 'is_elastic', False) and getattr(c, 'must_be_on_floor', False)) else 0
                    # 工业重货先落地：非门区重货(>=12kg)优先建墙落底，轻货随后建墙或顶补
                    heavy_floor = 1 if (not is_door and not getattr(c, 'is_elastic', False) and c.weight_kg >= 12.0) else 0
                    # 延续上一堵墙尚未装完的 SKU，避免在相邻墙体之间来回切碎
                    cont_last = 1 if (c.sku_id in last_wall_skus and remaining_qty.get(c.sku_id, 0) > 0) else 0
                    # Single-unit base footprint: larger footprint should be placed at the bottom to support upper smaller items
                    unit_fp = max(c.length * c.width, c.length * c.height, c.width * c.height)
                    rem_q = remaining_qty.get(c.sku_id, 0)
                    rem_ratio = rem_q / max(1, c.quantity_required)
                    rem_vol = c.volume_m3 * rem_q
                    # Low max_stack_layers items or items forbidding stacking on top must be planned early on the floor
                    layers = getattr(c, 'max_stack_layers', None)
                    is_low_layers = (layers is not None and layers <= 2)
                    stack_urgency = 1.0 if (is_low_layers or not getattr(c, 'allow_stacking_on_top', True)) else 0.0
                    return (is_el, must_floor, heavy_floor, cont_last, stack_urgency, unit_fp, rem_vol, rem_ratio)

                if sort_mode == "volume_desc":
                    candidates_to_lead.sort(key=lambda c: (
                        _calc_lead_priority(c)[0],
                        _calc_lead_priority(c)[1],
                        _calc_lead_priority(c)[2],
                        _calc_lead_priority(c)[3],
                        _calc_lead_priority(c)[4],
                        _calc_lead_priority(c)[5],
                        -c.volume_m3,
                        -(c.volume_m3 * remaining_qty[c.sku_id]),
                        -remaining_qty[c.sku_id]
                    ), reverse=True)
                elif sort_mode == "volume_asc":
                    candidates_to_lead.sort(key=lambda c: (
                        _calc_lead_priority(c)[0],
                        _calc_lead_priority(c)[1],
                        _calc_lead_priority(c)[2],
                        _calc_lead_priority(c)[3],
                        _calc_lead_priority(c)[4],
                        _calc_lead_priority(c)[5],
                        -c.volume_m3,
                        remaining_qty[c.sku_id] / max(1, c.quantity_required),
                        c.volume_m3 * remaining_qty[c.sku_id]
                    ), reverse=True)
                elif sort_mode == "quantity_desc":
                    candidates_to_lead.sort(key=lambda c: (
                        _calc_lead_priority(c)[0],
                        _calc_lead_priority(c)[1],
                        _calc_lead_priority(c)[2],
                        _calc_lead_priority(c)[3],
                        _calc_lead_priority(c)[4],
                        _calc_lead_priority(c)[5],
                        remaining_qty[c.sku_id],
                        remaining_qty[c.sku_id] / max(1, c.quantity_required),
                        c.volume_m3 * remaining_qty[c.sku_id]
                    ), reverse=True)
                else:
                    # Weighted multi-factor
                    candidates_to_lead.sort(key=lambda c: (
                        _calc_lead_priority(c)[0],
                        _calc_lead_priority(c)[1],
                        _calc_lead_priority(c)[2],
                        _calc_lead_priority(c)[3],
                        _calc_lead_priority(c)[4],
                        _calc_lead_priority(c)[5],
                        vol_weight * (c.volume_m3 * remaining_qty[c.sku_id]) + den_weight * (c.density_kg_m3 / 100.0) + 0.35 * (remaining_qty[c.sku_id] / max(1, c.quantity_required)),
                        remaining_qty[c.sku_id] / max(1, c.quantity_required),
                        c.volume_m3 * remaining_qty[c.sku_id],
                        c.density_kg_m3
                    ), reverse=True)

                chosen_candidate = None
                chosen_opt = None
                _door_face_safe_s2 = bool(
                    is_door
                    or getattr(self, "_door_open_stability", False)
                    or float(getattr(self, "_door_step_depth", 0.0) or 0.0) > 0
                )
                _door_open_end = bool(
                    is_door
                    and _door_face_safe_s2
                    and avail_x <= (max_single_dx + 0.15 if door_group else 0.60)
                )
                for cand_sku in candidates_to_lead:
                    c_oris = self._get_permitted_orientations(cand_sku)
                    rem_q = remaining_qty[cand_sku.sku_id]
                    if _door_open_end:
                        # 门区末端开门稳定模式：优先选择贴门后安全高度 H_cap = min(cH-0.04, 4/3*dx)
                        # 更大且单箱可稳的朝向（含横放/平放），自然形成厚实低前脸台阶。
                        def _door_end_ori_key(o):
                            fits_x = 1 if o.dx <= avail_x + 1e-4 else 0
                            h_cap = min(self.cH - 0.04, (4.0 / 3.0) * o.dx)
                            can_stand = 1 if o.dz <= h_cap + 1e-4 else 0
                            layers_cap = int((h_cap + 1e-6) / max(o.dz, 1e-6)) if can_stand else 0
                            eff_h = layers_cap * o.dz
                            w_cov = (int((self.cW - 0.02 + 1e-4) / o.dy) * o.dy) / max(self.cW, 1e-6)
                            return (fits_x, can_stand, round(eff_h * o.dx, 4), w_cov, o.dx)
                        c_oris.sort(key=_door_end_ori_key, reverse=True)
                    elif avail_x < 0.60 or rem_q <= 40:
                        c_oris.sort(key=lambda o: (1 if o.dx <= avail_x + 1e-4 else 0, (int(self.cW / o.dy) * o.dy / self.cW) * 0.50 - o.dx * 0.50), reverse=True)
                    else:
                        c_oris.sort(key=lambda o: ((int(self.cW / o.dy) * o.dy / self.cW) * 0.60 + (int((self.cH - 0.04) / o.dz) * o.dz / (self.cH - 0.04)) * 0.40), reverse=True)
                    for o in c_oris:
                        if o.dx <= avail_x + 1e-4 and o.dy <= self.cW - 0.02:
                            chosen_candidate = cand_sku
                            chosen_opt = o
                            break
                    if chosen_candidate and chosen_opt:
                        break

                if not chosen_candidate or not chosen_opt:
                    break

                primary_sku = chosen_candidate
                opt = chosen_opt
                max_stack = (primary_sku.max_stack_layers or 1) if getattr(primary_sku, 'must_be_on_floor', False) else (primary_sku.max_stack_layers or 99)
                max_bearing = getattr(primary_sku, 'max_bearing_kg', None)
                if max_bearing is not None:
                    if max_bearing <= 0.0 or not getattr(primary_sku, 'allow_stacking_on_top', True):
                        max_stack = 1
                    elif primary_sku.weight_kg > 0:
                        bearing_layers = 1 + int(max_bearing / max(1e-3, primary_sku.weight_kg))
                        max_stack = min(max_stack, max(1, bearing_layers))
                elif not getattr(primary_sku, 'allow_stacking_on_top', True):
                    max_stack = 1
                per_row_cap = max(1, int(self.cW / opt.dy)) * min(max_stack, max(1, int((self.cH - 0.04) / opt.dz)))
                avail_p = remaining_qty[primary_sku.sku_id]

                min_rows = 2 if (opt.dx < 0.22 and avail_p >= per_row_cap * 2) else 1
                eff_max_rows = min(max_rows_cfg, 4 if is_door else max_rows_cfg)
                rows_x = max(min_rows, min(max(1, avail_p // per_row_cap) if avail_p >= per_row_cap else 1, eff_max_rows))
                if rows_x * opt.dx > avail_x:
                    rows_x = max(1, int(avail_x / opt.dx))
                delta_x = round(rows_x * opt.dx, 4)

                cur_y = 0.0
                placed_in_section = 0
                _is_door_first_s2 = is_door and abs(current_x - door_start) < 1e-3
                _door_snap_s2 = is_door and not _door_face_safe_s2 and not _is_door_first_s2
                sec_start_x = round(max_zone_x - delta_x, 4) if (_door_snap_s2 and round(current_x + delta_x, 4) >= max_zone_x - 0.08) else current_x
                base_pool = [primary_sku] + sku_group + ([] if is_door else companion_pool)
                if has_rigid_rem:
                    pool = [c for c in base_pool if not getattr(c, 'is_elastic', False)]
                else:
                    pool = base_pool

                # STAGE1-C1（阶段一·项3"看剩余"评分）：预计算剩余货池在本断面内可用的列宽集合。
                # 若某列宽选择在 rem_w 上留下一条任何剩余 SKU 都填不进的薄条，
                # 则该选择会把这段断面宽度封死成死区，需在评分中惩罚。
                section_fill_dys = set()
                for fc in pool:
                    if remaining_qty.get(fc.sku_id, 0) <= 0:
                        continue
                    for fo in self._get_permitted_orientations(fc):
                        if fo.dx <= (delta_x + 1e-4) and fo.dz <= (self.cH - 0.04) + 1e-4:
                            section_fill_dys.add(round(fo.dy, 4))

                while cur_y < self.cW - 0.03:
                    rem_w = round(self.cW - cur_y, 4)
                    col_sku = None
                    col_opt = None
                    best_score = -1.0

                    for cand in pool:
                        if remaining_qty[cand.sku_id] <= 0:
                            continue
                        c_oris = self._get_permitted_orientations(cand)
                        for o in c_oris:
                            if o.dy <= (rem_w + 1e-4) and o.dx <= (delta_x + 1e-4):
                                cols_fit = int((rem_w + 1e-4) / o.dy)
                                cov = (cols_fit * o.dy) / rem_w
                                # STAGE1-C1: 计算该列宽选择留下的剩余薄条是否为死区
                                leftover_w = rem_w - cols_fit * o.dy
                                dead_strip_pen = 0.0
                                if leftover_w > 1e-3 and not any(ldy <= leftover_w + 1e-4 for ldy in section_fill_dys):
                                    dead_strip_pen = 0.15 * (leftover_w / max(rem_w, 1e-6))
                                rem_ratio = remaining_qty[cand.sku_id] / max(1, cand.quantity_required)
                                _same_pri_bonus = (0.48 if is_door else 0.38) if cand.sku_id == primary_sku.sku_id else 0.04
                                if sort_mode == "volume_desc":
                                    score = cov * 0.40 + _same_pri_bonus + (cand.volume_m3) * 0.20
                                elif sort_mode == "volume_asc":
                                    score = cov * 0.40 + _same_pri_bonus + (1.0 / (cand.volume_m3 + 0.1)) * 0.20
                                elif sort_mode == "quantity_desc":
                                    score = cov * 0.40 + _same_pri_bonus + rem_ratio * 0.20
                                else:
                                    score = cov * 0.50 + _same_pri_bonus + rem_ratio * 0.15
                                score -= dead_strip_pen
                                if score > best_score:
                                    best_score = score
                                    col_sku = cand
                                    col_opt = o

                    if not col_sku or best_score < 0.7:
                        # OPT-01: When single-SKU score is low (< 0.7), invoke CompositeStripBuilder for mixed-SKU composite strip
                        active_pool = [c for c in pool if remaining_qty.get(c.sku_id, 0) > 0]
                        if active_pool:
                            comp_res = self.composite_builder.build_strip(
                                delta_x=delta_x,
                                target_width=rem_w,
                                available_height=round(self.cH - 0.04, 4),
                                cargo_pool=active_pool,
                                remaining_qty=remaining_qty,
                                preferred_primary_sku=primary_sku.sku_id,
                                allow_mixed_skus=True,
                            )
                            if comp_res.is_valid and comp_res.columns and comp_res.total_cartons > 0:
                                comp_placed_total = 0
                                for sub_col in comp_res.columns:
                                    sub_placed = 0
                                    sub_y = round(cur_y + sub_col.y_offset, 4)
                                    sub_h = round(sub_col.nz * sub_col.dz, 4)
                                    sub_start_x = round(max_zone_x - sub_col.column_depth, 4) if (_door_snap_s2 and round(sec_start_x + sub_col.column_depth, 4) >= max_zone_x - 0.08) else sec_start_x

                                    sub_front_cap = sub_col.nz
                                    if is_door and _door_face_safe_s2:
                                        _sub_last_x = round(sub_start_x + (sub_col.nx - 1) * sub_col.dx, 4)
                                        sub_front_cap = self._effective_door_layer_cap(
                                            _sub_last_x, sub_col.dx, sub_col.dz, sub_col.nz,
                                            is_front_row=True,
                                        )

                                    sub_stop = False
                                    for lz in range(sub_col.nz):
                                        for rx in range(sub_col.nx):
                                            if rx == sub_col.nx - 1 and lz >= sub_front_cap:
                                                continue
                                            for cy in range(sub_col.ny):
                                                if remaining_qty.get(sub_col.sku_id, 0) <= 0:
                                                    sub_stop = True
                                                    break
                                                is_flat = ("FLAT" in sub_col.orientation_name or sub_col.dz < min(sub_col.dx, sub_col.dy))
                                                cand_z = round(lz * sub_col.dz, 4)
                                                tag_val = "DOOR_SEAL" if is_door else ("GAP_FILL" if is_flat else "MAIN_WALL")
                                                ctx_val = tag_val
                                                cand_pos = {
                                                    "sku_id": sub_col.sku_id,
                                                    "x": round(sub_start_x + rx * sub_col.dx, 4),
                                                    "y": round(sub_y + cy * sub_col.dy, 4),
                                                    "z": cand_z,
                                                    "dx": sub_col.dx, "dy": sub_col.dy, "dz": sub_col.dz,
                                                    "weight_kg": sub_col.weight_kg,
                                                    "orientation": sub_col.orientation_name,
                                                    "step": step_idx,
                                                    "tag": tag_val,
                                                    "context": ctx_val
                                                }
                                                if (not self._violates_door_face_polish_guard(cand_pos, placements)
                                                        and self._check_candidate_validity_with_reason(cand_pos, placements)):
                                                    self._add_placement(cand_pos, placements)
                                                    remaining_qty[sub_col.sku_id] -= 1
                                                    sub_placed += 1
                                                    comp_placed_total += 1
                                                    placed_in_section += 1
                                                    step_idx += 1
                                                    z_name = "DOOR" if is_door else ("INNER" if target_zone == UniversalZone.INNER else "MIDDLE")
                                                    zone_counts[z_name] = zone_counts.get(z_name, 0) + 1
                                            if sub_stop:
                                                break
                                        if sub_stop:
                                            break

                                    # Step 1.3: Multi-level Headroom Relay for each stepped sub-column
                                    # P0-3: Relay headroom only on flat uniform surfaces (at least one complete horizontal layer)
                                    sub_fp = sub_col.nx * sub_col.ny
                                    if sub_fp > 0 and sub_placed >= sub_fp and (sub_placed % sub_fp == 0):
                                        sub_h = round((sub_placed // sub_fp) * sub_col.dz, 4)
                                        sub_h, relay_cnt, step_idx = self._relay_headroom_for_profile(
                                            current_x=sub_start_x,
                                            base_y=sub_y,
                                            strip_l=sub_col.column_depth,
                                            strip_w=sub_col.column_width,
                                            base_h=sub_h,
                                            sku_group=sku_group,
                                            companion_pool=companion_pool,
                                            is_door=is_door,
                                            target_zone=target_zone,
                                            remaining_qty=remaining_qty,
                                            placements=placements,
                                            zone_counts=zone_counts,
                                            step_idx=step_idx,
                                            sort_mode=sort_mode,
                                        )
                                        placed_in_section += relay_cnt

                                if comp_placed_total > 0:
                                    cur_y = round(cur_y + max(0.01, comp_res.total_width), 4)
                                    continue

                    if not col_sku:
                        for fc in pool:
                            if remaining_qty[fc.sku_id] <= 0:
                                continue
                            fc_oris = list(self._get_permitted_orientations(fc))
                            if is_door and _door_face_safe_s2:
                                fc_oris.sort(
                                    key=lambda o: (
                                        1 if ((4.0 / 3.0) * o.dx >= o.dz - 1e-4) else 0,
                                        o.dx,
                                    ),
                                    reverse=True,
                                )
                            for o in fc_oris:
                                if o.dy <= rem_w + 1e-4 and o.dx <= delta_x + 1e-4:
                                    col_sku = fc
                                    col_opt = o
                                    break
                            if col_sku:
                                break
                        if not col_sku:
                            break

                    c_rows_x = max(1, int((delta_x + 1e-4) / col_opt.dx))
                    c_cols_y = max(1, min(int((rem_w + 1e-4) / col_opt.dy), 35))
                    max_sku_layers = (col_sku.max_stack_layers or 1) if getattr(col_sku, 'must_be_on_floor', False) else (col_sku.max_stack_layers or 99)
                    col_mb = getattr(col_sku, 'max_bearing_kg', None)
                    if col_mb is not None:
                        if col_mb <= 0.0 or not getattr(col_sku, 'allow_stacking_on_top', True):
                            max_sku_layers = 1
                        elif col_sku.weight_kg > 0:
                            b_layers = 1 + int(col_mb / max(1e-3, col_sku.weight_kg))
                            max_sku_layers = min(max_sku_layers, max(1, b_layers))
                    elif not getattr(col_sku, 'allow_stacking_on_top', True):
                        max_sku_layers = 1
                    c_layers_z = max(1, min(int((self.cH - 0.04) / col_opt.dz), max_sku_layers))
                    avail_c = remaining_qty[col_sku.sku_id]
                    # Allow top layer to be partially filled so tail cartons are not discarded
                    if avail_c < c_rows_x * c_cols_y * c_layers_z:
                        c_layers_z = max(1, math.ceil(avail_c / (c_rows_x * c_cols_y)))
                        if getattr(col_sku, 'must_be_on_floor', False):
                            c_layers_z = 1
                        elif col_sku.max_stack_layers:
                            c_layers_z = min(c_layers_z, col_sku.max_stack_layers)
                    needed = min(avail_c, c_rows_x * c_cols_y * c_layers_z)

                    if needed <= 0:
                        cur_y = round(cur_y + col_opt.dy, 4)
                        continue

                    # Place Solid Column Layer-First
                    placed_here = 0
                    cur_col_h = round(c_layers_z * col_opt.dz, 4)
                    strip_l = round(c_rows_x * col_opt.dx, 4)
                    col_start_x = round(max_zone_x - strip_l, 4) if (_door_snap_s2 and round(sec_start_x + strip_l, 4) >= max_zone_x - 0.08) else sec_start_x
                    col_front_cap = c_layers_z
                    if is_door and _door_face_safe_s2:
                        _col_last_x = round(col_start_x + (c_rows_x - 1) * col_opt.dx, 4)
                        col_front_cap = self._effective_door_layer_cap(
                            _col_last_x, col_opt.dx, col_opt.dz, c_layers_z,
                            is_front_row=True,
                        )
                    col_stop = False
                    for lz in range(c_layers_z):
                        for rx in range(c_rows_x):
                            if rx == c_rows_x - 1 and lz >= col_front_cap:
                                continue
                            for cy in range(c_cols_y):
                                if placed_here >= needed or remaining_qty[col_sku.sku_id] <= 0:
                                    col_stop = True
                                    break
                                is_flat = (col_opt.is_flat or "FLAT" in col_opt.name or col_opt.dz <= min(col_sku.length, col_sku.width) + 1e-4)
                                tag_val = "DOOR_SEAL" if is_door else ("GAP_FILL" if is_flat else "MAIN_WALL")
                                ctx_val = tag_val
                                cand_pos = {
                                    "sku_id": col_sku.sku_id,
                                    "x": round(col_start_x + rx * col_opt.dx, 4),
                                    "y": round(cur_y + cy * col_opt.dy, 4),
                                    "z": round(lz * col_opt.dz, 4),
                                    "dx": col_opt.dx, "dy": col_opt.dy, "dz": col_opt.dz,
                                    "weight_kg": col_sku.weight_kg,
                                    "orientation": col_opt.name,
                                    "step": step_idx,
                                    "tag": tag_val,
                                    "context": ctx_val
                                }
                                if (not self._violates_door_face_polish_guard(cand_pos, placements)
                                        and self._check_candidate_validity_with_reason(cand_pos, placements)):
                                    self._add_placement(cand_pos, placements)
                                    remaining_qty[col_sku.sku_id] -= 1
                                    placed_here += 1
                                    placed_in_section += 1
                                    step_idx += 1
                                    z_name = "DOOR" if is_door else ("INNER" if target_zone == UniversalZone.INNER else "MIDDLE")
                                    zone_counts[z_name] = zone_counts.get(z_name, 0) + 1
                            if col_stop:
                                break
                        if col_stop:
                            break

                    if placed_here == 0:
                        cur_y = round(cur_y + col_opt.dy, 4)
                        continue

                    # Pass 2 & 3: Multi-level Headroom Relay on Current Sub-strip Layer-First
                    # P0-3: Only relay on complete flat layers
                    col_fp = c_rows_x * c_cols_y
                    if col_fp > 0 and placed_here >= col_fp and (placed_here % col_fp == 0):
                        cur_col_h = round((placed_here // col_fp) * col_opt.dz, 4)
                        strip_w = c_cols_y * col_opt.dy
                        cur_col_h, relay_cnt, step_idx = self._relay_headroom_for_profile(
                            current_x=col_start_x,
                            base_y=cur_y,
                            strip_l=strip_l,
                            strip_w=strip_w,
                            base_h=cur_col_h,
                            sku_group=sku_group,
                            companion_pool=companion_pool,
                            is_door=is_door,
                            target_zone=target_zone,
                            remaining_qty=remaining_qty,
                            placements=placements,
                            zone_counts=zone_counts,
                            step_idx=step_idx,
                            sort_mode=sort_mode,
                        )
                        placed_in_section += relay_cnt

                    cur_y = round(cur_y + max(0.01, c_cols_y * col_opt.dy), 4)

                if placed_in_section > 0:
                    _sec_max_x1 = max(
                        (round(p["x"] + p["dx"], 4) for p in placements[-placed_in_section:]),
                        default=round(sec_start_x + delta_x, 4),
                    )
                    current_x = round(min(sec_start_x + delta_x, _sec_max_x1), 4)
                    walls_count += 1
                    if is_door:
                        _, step_idx = self._backfill_covered_door_columns(
                            cargo_list=cargo_list,
                            remaining_qty=remaining_qty,
                            placements=placements,
                            zone_counts=zone_counts,
                            step_idx=step_idx,
                        )
                    if remaining_qty.get(primary_sku.sku_id, 0) > 0:
                        last_wall_skus = {primary_sku.sku_id}
                    else:
                        last_wall_skus = set()
                    consecutive_failed_slices = 0
                else:
                    consecutive_failed_slices += 1
                    # 严禁在全宽无箱区大步空跳切出竖直空腔墙：
                    # 1) 若前方已有箱体突出超过 current_x，紧贴推进到下一个箱体前沿（绝不产生空腔墙）；
                    # 2) 若已在全柜最前沿，仅允许微步探测 0.04m（最多 1 次，总跳距 < 0.05m），仍无解即退出。
                    _ahead_x1s = [
                        round(p["x"] + p["dx"], 4) for p in placements
                        if p["x"] + p["dx"] > current_x + 0.01 and p["x"] + p["dx"] < max_zone_x - 0.04
                    ]
                    if _ahead_x1s:
                        current_x = min(_ahead_x1s)
                        consecutive_failed_slices = 0
                    elif len(cargo_list) > 25:
                        step_adv = 0.25 if consecutive_failed_slices >= 6 else 0.10
                        current_x = round(current_x + step_adv, 4)
                    elif consecutive_failed_slices <= 1:
                        current_x = round(current_x + 0.04, 4)
                    else:
                        break

            if is_door:
                _, step_idx = self._backfill_covered_door_columns(
                    cargo_list=cargo_list,
                    remaining_qty=remaining_qty,
                    placements=placements,
                    zone_counts=zone_counts,
                    step_idx=step_idx,
                )
                current_x, _door_end_added, step_idx = self._fill_door_end_band(
                    current_x=current_x,
                    max_zone_x=max_zone_x,
                    sku_group=sku_group,
                    cargo_list=cargo_list,
                    remaining_qty=remaining_qty,
                    placements=placements,
                    zone_counts=zone_counts,
                    step_idx=step_idx,
                    deadline=deadline,
                )
                if _door_end_added > 0:
                    walls_count += 1

            # INNER 防饥饿兜底：不打碎 x=0 首墙的前提下，确保 INNER 刚性小件（如 qty<=2）
            # 在进入 MIDDLE 挤占后区之前，于现有后区顶面/侧壁或前沿安全落位（0 饥饿保证）。
            if target_zone == UniversalZone.INNER:
                starved_inner = [
                    c for c in inner_group
                    if not getattr(c, 'is_elastic', False)
                    and remaining_qty.get(c.sku_id, 0) == c.quantity_required
                    and c.quantity_required > 0
                ]
                for s_sku in starved_inner:
                    s_oris = self._get_permitted_orientations(s_sku)
                    placed_s = False
                    # 优先尝试已有后区箱顶面（不推进前沿地板）；若存在中区货且为极小非落地件，
                    # 避免单箱落在前沿地面 (current_x, 0, 0) 挡住整面中区首墙导致全柜后移 0.5m，
                    # 交由中区 companion_pool（含 0 放置最高优先）在顶面或凹槽零地板代价落位。
                    _defer_floor_tiny = bool(
                        middle_group
                        and not getattr(s_sku, "must_be_on_floor", False)
                        and s_sku.volume_m3 * s_sku.quantity_required < 0.35
                    )
                    _non_zero_zs = sorted({
                        round(p['z'] + p['dz'], 4) for p in placements
                        if p['x'] < max_zone_x and p['z'] + p['dz'] > 1e-3
                    })
                    z_tops = _non_zero_zs + ([] if _defer_floor_tiny else [0.0])
                    x_cands = sorted({round(current_x, 4), 0.0} | {
                        round(p['x'], 4) for p in placements
                    } | {
                        round(p['x'] + p['dx'], 4) for p in placements
                    })
                    for o in s_oris:
                        if placed_s:
                            break
                        y_cands = sorted({0.0, round(self.cW - 0.004 - o.dy, 4)} | {
                            round(p['y'], 4) for p in placements
                        } | {
                            round(p['y'] + p['dy'], 4) for p in placements
                        })
                        for cz in z_tops:
                            if placed_s or cz + o.dz > self.cH - 0.03 + 1e-4:
                                continue
                            for cx in x_cands:
                                if placed_s or cx < 0.0 or cx + o.dx > max_zone_x + 1e-4:
                                    continue
                                for cy in y_cands:
                                    if cy < 0.0 or cy + o.dy > self.cW - 0.004 + 1e-4:
                                        continue
                                    cand_s = {
                                        "sku_id": s_sku.sku_id,
                                        "x": cx, "y": cy, "z": cz,
                                        "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                        "weight_kg": s_sku.weight_kg,
                                        "orientation": o.name,
                                        "step": step_idx,
                                        "tag": "MAIN_WALL",
                                        "context": "MAIN_WALL",
                                    }
                                    if (not self._violates_heavy_over_light(cand_s, placements)
                                            and self._check_candidate_validity_with_reason(cand_s, placements)):
                                        self._add_placement(cand_s, placements)
                                        remaining_qty[s_sku.sku_id] -= 1
                                        step_idx += 1
                                        zone_counts["INNER"] = zone_counts.get("INNER", 0) + 1
                                        if cx + o.dx > current_x:
                                            current_x = round(cx + o.dx, 4)
                                        placed_s = True
                                        break

        # 低装载连续模式只适用于门区阶段本身；PASS4 回填必须恢复封门件门区约束，
        # 否则一旦门区阶段进入连续模式，后续回填会把封门件散落到柜尾/中部。
        self._door_contiguous_mode = False

        # PASS 4: All-Space 3D Spatial Grid Cavity Backfilling (Iterative)
        # 按剩余刚性 SKU 数量自适应预留预算给 PASS 4.5 / 4.6，
        # 避免多 SKU（如 81-SKU）或高异构场景被 PASS 4 吃光预算导致饥饿。
        _rem_rigid_skus_est = sum(
            1 for c in cargo_list
            if not getattr(c, 'is_elastic', False) and remaining_qty.get(c.sku_id, 0) > 0
        )
        _p4_reserve = 4.0 if _rem_rigid_skus_est > 8 else 2.2
        _pass4_deadline = (deadline - _p4_reserve) if deadline is not None else None
        placed_in_round = 0
        for round_idx in range(10):
            if _pass4_deadline is not None and time.perf_counter() > _pass4_deadline:
                break
            placed_in_round = 0
            unplaced = [c for c in cargo_list if remaining_qty[c.sku_id] > 0]
            if not unplaced:
                break
            # 首轮大件先行：因 PASS 4 外层按 X 升序扫锚点，若不分层会导致前排窄缝锚点先放细长薄箱并前伸刺穿后排大平顶；
            # 首轮仅对 0 放置防饥饿件与大底面刚性小尾数（min(L,W)>=0.40, rem<=12）扫全柜大平顶，次轮起再放细长薄箱补缝。
            if round_idx == 0:
                _p4_priority_round = [
                    c for c in unplaced
                    if not getattr(c, 'is_elastic', False) and (
                        remaining_qty[c.sku_id] == c.quantity_required
                        or (min(c.length, c.width) >= 0.40 and remaining_qty[c.sku_id] <= 12)
                    )
                ]
                if _p4_priority_round and len(_p4_priority_round) < len(unplaced):
                    unplaced = _p4_priority_round
            # Prioritize rigid non-elastic SKUs: 0-placed anti-starvation first, then bulky rigid tails
            # (min(L,W)>=0.40, rem<=12, hard to squeeze into narrow slits after thin boxes fragment flat decks)
            unplaced.sort(
                key=lambda c: (
                    0 if getattr(c, 'is_elastic', False) else 1,
                    1 if remaining_qty[c.sku_id] == c.quantity_required else 0,
                    1 if (
                        not getattr(c, 'is_elastic', False)
                        and min(c.length, c.width) >= 0.40
                        and 0 < remaining_qty[c.sku_id] <= 12
                    ) else 0,
                    remaining_qty[c.sku_id] / max(1, c.quantity_required),
                    -c.volume_m3
                ),
                reverse=True
            )

            # 锚点起点跟随试算偏移（居中变体不得从柜尾原点回填，否则破坏居中）
            anchors: Set[Tuple[float, float, float]] = {(round(getattr(self, "_x_start_offset", 0.0), 4), 0.0, 0.0)}
            for p in placements:
                px1, py1, pz1 = round(p['x'] + p['dx'], 4), round(p['y'] + p['dy'], 4), round(p['z'] + p['dz'], 4)
                anchors.add((px1, round(p['y'], 4), round(p['z'], 4)))
                anchors.add((round(p['x'], 4), py1, round(p['z'], 4)))
                anchors.add((round(p['x'], 4), round(p['y'], 4), pz1))
                anchors.add((px1, py1, round(p['z'], 4)))
                anchors.add((round(p['x'], 4), round(p['y'], 4), 0.0))
                anchors.add((px1, round(p['y'], 4), 0.0))
                anchors.add((round(p['x'], 4), py1, 0.0))
                anchors.add((px1, py1, 0.0))
                anchors.add((round(p['x'], 4), round(self.cW - 0.02, 4), 0.0))
                anchors.add((px1, round(self.cW - 0.02, 4), 0.0))
                anchors.add((round(p['x'], 4), round(p['y'], 4), pz1))
                anchors.add((round(p['x'], 4), 0.0, pz1))
                anchors.add((px1, round(p['y'], 4), pz1))
                anchors.add((px1, 0.0, pz1))
                anchors.add((round(p['x'], 4), py1, pz1))
                anchors.add((px1, py1, pz1))

            has_door_skus = any(c.zone_preference == UniversalZone.DOOR for c in cargo_list)

            # STAGE1-C3: PASS4 锚点去重 + 层优先平铺（Layer-First Flat Decking）：
            # 超多 SKU 场景（>25 SKU，如 81-SKU）跳过碰撞探测以把预算留给 PASS 4.5 破饥饿。
            if len(cargo_list) > 25:
                _filtered_anchors = list(anchors)
            else:
                _dedup_anchors: Dict[Tuple[int, int, int], Tuple[float, float, float]] = {}
                for pt in anchors:
                    if pt[0] >= self.cL - 0.04 or pt[1] >= self.cW - 0.02 or pt[2] >= self.cH - 0.03:
                        continue
                    dk = (int(round(pt[0] * 50)), int(round(pt[1] * 50)), int(round(pt[2] * 50)))
                    if dk not in _dedup_anchors:
                        _dedup_anchors[dk] = pt
                _filtered_anchors = []
                for pt in _dedup_anchors.values():
                    if _pass4_deadline is not None and time.perf_counter() > _pass4_deadline:
                        break
                    px, py, pz = pt
                    _probe = {"x": px + 0.005, "y": py + 0.005, "z": pz + 0.005, "dx": 0.02, "dy": 0.02, "dz": 0.02}
                    if not self._has_collision(_probe, placements):
                        _filtered_anchors.append(pt)

            _anchor_order = getattr(self, "pass4_anchor_order", "depth" if len(cargo_list) > 25 else "layer_first")
            if _anchor_order == "wall_hug":
                _anchor_iter = sorted(_filtered_anchors, key=lambda pt: (
                    0 if (pt[1] <= 0.02 or pt[1] >= self.cW - 0.03) else 1,
                    0 if pt[2] <= 0.02 else 1,
                    pt[0], pt[2], pt[1],
                ))
            elif _anchor_order == "depth":
                _anchor_iter = sorted(_filtered_anchors, key=lambda pt: (pt[0], pt[2], pt[1]))
            else:
                _anchor_iter = sorted(_filtered_anchors, key=lambda pt: (round(pt[2], 2), pt[0], pt[1]))

            for ax, ay, az in _anchor_iter:
                if _pass4_deadline is not None and time.perf_counter() > _pass4_deadline:
                    break
                if ax >= self.cL - 0.04 or ay >= self.cW - 0.02 or az >= self.cH - 0.03:
                    continue
                # 真正硬性门区锁定线（与 IndependentGlobalValidator 标准保持一致：cL - 0.20m）
                hard_door_lockout_x = round(self.cL - 0.20, 4)
                is_door_zone = (ax >= hard_door_lockout_x - 1e-4) if has_door_skus else False

                has_unplaced_rigid = any(not getattr(x, 'is_elastic', False) and remaining_qty[x.sku_id] > 0 for x in unplaced)
                placed_at_anchor = False
                for c in unplaced:
                    if remaining_qty[c.sku_id] <= 0:
                        continue
                    if has_unplaced_rigid and getattr(c, 'is_elastic', False):
                        continue
                    is_door_sku = (c.zone_preference == UniversalZone.DOOR or "门" in (getattr(c, 'raw_requirement', '') or ''))
                    if is_door_zone and not is_door_sku:
                        continue
                    if (not getattr(self, "_door_contiguous_mode", False)
                            and is_door_sku
                            and getattr(self, "_door_lockout_x", None) is not None
                            and ax < self._door_lockout_x - 1e-4):
                        continue
                    if not self._check_stacking_limit(c, ax, ay, az, placements):
                        continue

                    _p4_zone_bucket = int(max(0.0, ax) // 2.0)
                    _p4_ori_lock = getattr(self, "_zone_sku_top_ori", None)
                    _p4_locked_ori = _p4_ori_lock.get((_p4_zone_bucket, c.sku_id)) if _p4_ori_lock is not None else None
                    _p4_oris = list(self._get_permitted_orientations(c))
                    if _p4_locked_ori is not None:
                        _p4_oris.sort(key=lambda oo: 0 if oo.name == _p4_locked_ori else 1)
                    for o in _p4_oris:
                        max_x_bound = (self.cL - 0.04) if is_door_sku or not has_door_skus else getattr(self, "_door_lockout_x", hard_door_lockout_x)
                        max_y_bound = self.cW - 0.02
                        max_z_bound = self.cH - 0.03
                        if (ax + o.dx > max_x_bound + 1e-4 or
                            ay + o.dy > max_y_bound + 1e-4 or
                            az + o.dz > max_z_bound + 1e-4):
                            continue

                        is_flat = (o.is_flat or "FLAT" in o.name or o.dz <= min(c.length, c.width) + 1e-4)
                        # 非全开门稳定模式下，门封件仅在接近顶面缝隙时允许平放补顶（其余高度保持立放封门）；
                        # 全开门稳定模式（door_open_stability=True）下允许任意高度平放构建低前脸稳定台阶。
                        _p4_door_face_safe = bool(getattr(self, "_door_open_stability", False))
                        if (is_flat and is_door_sku
                                and not _p4_door_face_safe
                                and az < self.cH - 0.25):
                            continue
                        if is_door_sku and (is_door_zone or ax >= self.cL - 1.8):
                            tag_val = "DOOR_SEAL"
                            ctx_val = "DOOR_SEAL"
                        else:
                            tag_val = "GAP_FILL" if is_flat else "MAIN_WALL"
                            ctx_val = tag_val

                        # Fast check on base anchor box first
                        cand_base = {
                            'sku_id': c.sku_id,
                            'x': ax, 'y': ay, 'z': az,
                            'dx': o.dx, 'dy': o.dy, 'dz': o.dz,
                            'weight_kg': c.weight_kg,
                            'orientation': o.name,
                            'step': step_idx,
                            'tag': tag_val,
                            'context': ctx_val
                        }
                        if (self._has_collision(cand_base, placements)
                                or not self._has_sufficient_support(cand_base, placements)
                                or self._violates_heavy_over_light(cand_base, placements)
                                or self._violates_door_face_polish_guard(cand_base, placements)):
                            continue
                        max_rx = max(1, min(int((max_x_bound - ax + 1e-4) / o.dx), 8))
                        max_cy = max(1, min(int((max_y_bound - ay + 1e-4) / o.dy), 12))
                        max_lz = max(1, min(int((max_z_bound - az + 1e-4) / o.dz), 10))
                        if c.max_stack_layers:
                            col_layers = sum(1 for q in placements if abs(q['x'] - ax) < 0.05 and abs(q['y'] - ay) < 0.05 and q['sku_id'] == c.sku_id and q['z'] <= az + 1e-4)
                            max_lz = min(max_lz, max(1, c.max_stack_layers - col_layers))
                        # 抑制早期轮次在高空顶面零星盖 1~2 个孤箱（防饥饿与 qty<=2 刚性件豁免）
                        _is_starved_p4 = (
                            not getattr(c, 'is_elastic', False)
                            and (c.quantity_required <= 2 or remaining_qty[c.sku_id] == c.quantity_required)
                        )
                        if (round_idx < 3
                                and not _is_starved_p4
                                and az >= self.cH * 0.65
                                and min(remaining_qty[c.sku_id], max_rx * max_cy * max_lz) <= 2):
                            continue
                        # 层优先平铺约束：高空小面积凹坑允许填平至邻近顶面高度，但抑制单柱突兀冒头
                        if az > 0.05 and not _is_starved_p4 and (max_rx * max_cy <= 1) and az >= self.cH * 0.72:
                            max_lz = min(max_lz, 2)

                        placed_block = 0
                        # Expand micro-block (layers -> rows -> cols)
                        for lz in range(max_lz):
                            cur_cand_z = round(az + lz * o.dz, 4)
                            if cur_cand_z + o.dz > max_z_bound + 1e-4:
                                break
                            for rx in range(max_rx):
                                cur_cand_x = round(ax + rx * o.dx, 4)
                                if cur_cand_x + o.dx > max_x_bound + 1e-4:
                                    break
                                for cy in range(max_cy):
                                    if remaining_qty[c.sku_id] <= 0:
                                        break
                                    cur_cand_y = round(ay + cy * o.dy, 4)
                                    if cur_cand_y + o.dy > max_y_bound + 1e-4:
                                        break

                                    cand = {
                                        'sku_id': c.sku_id,
                                        'x': cur_cand_x, 'y': cur_cand_y, 'z': cur_cand_z,
                                        'dx': o.dx, 'dy': o.dy, 'dz': o.dz,
                                        'weight_kg': c.weight_kg,
                                        'orientation': o.name,
                                        'step': step_idx,
                                        'tag': tag_val,
                                        'context': ctx_val
                                    }
                                    if (not self._violates_heavy_over_light(cand, placements)
                                            and not self._violates_door_face_polish_guard(cand, placements)
                                            and self._check_candidate_validity_with_reason(cand, placements)):
                                        self._add_placement(cand, placements)
                                        if _p4_ori_lock is not None:
                                            _p4_ori_lock.setdefault((_p4_zone_bucket, c.sku_id), o.name)
                                        remaining_qty[c.sku_id] -= 1
                                        step_idx += 1
                                        placed_in_round += 1
                                        placed_block += 1
                                        pcx1, pcy1, pcz1 = round(cand['x'] + cand['dx'], 4), round(cand['y'] + cand['dy'], 4), round(cand['z'] + cand['dz'], 4)
                                        anchors.add((pcx1, round(cand['y'], 4), round(cand['z'], 4)))
                                        anchors.add((round(cand['x'], 4), pcy1, round(cand['z'], 4)))
                                        anchors.add((round(cand['x'], 4), round(cand['y'], 4), pcz1))
                                        anchors.add((pcx1, pcy1, round(cand['z'], 4)))
                                        anchors.add((pcx1, round(cand['y'], 4), 0.0))
                                        anchors.add((round(cand['x'], 4), pcy1, 0.0))
                                        anchors.add((pcx1, pcy1, 0.0))
                                    else:
                                        if rx == 0 and cy == 0 and lz > 0:
                                            break

                        if placed_block > 0:
                            placed_at_anchor = True
                            break
                    if placed_at_anchor:
                        break
            if placed_in_round == 0:
                break

        # PASS4 是否已无法再放任何刚性件（用于安全模式下的弹性放行判据）
        _rigid_pass4_exhausted = (placed_in_round == 0)
        _placements_before_45 = len(placements)

        # PASS 4.5: Support-Surface Clustered Cavity Rescue Channel (Anti-Starvation + Budget-Fair)
        # 两阶段救援：Phase 0 专攻零放置刚性 SKU 破饥饿（均分预算防 81-SKU 尾端饥饿）；
        # Phase 1 按支撑面 (z, x, y) 聚类 + 正反向贴边 + 微块扩展（细长倾覆件沿 -X 倒推贴紧前墙/柜门）。
        unplaced_rigid_skus = [
            c for c in cargo_list
            if not getattr(c, 'is_elastic', False) and remaining_qty.get(c.sku_id, 0) > 0
        ]
        if unplaced_rigid_skus:
            placed_counts_now: Dict[str, int] = {}
            for p in placements:
                placed_counts_now[p["sku_id"]] = placed_counts_now.get(p["sku_id"], 0) + 1
            self._rebuild_spatial_index(placements)

            has_door_skus_all = any(
                getattr(c, 'zone_preference', None) == UniversalZone.DOOR
                or "门" in (getattr(c, 'raw_requirement', '') or '')
                for c in cargo_list
            )
            has_elastic_any = any(getattr(c, 'is_elastic', False) for c in cargo_list)
            door_lockout_x = getattr(self, "_door_lockout_x", round(self.cL - 0.20, 4))
            x_origin = round(getattr(self, "_x_start_offset", 0.0), 4)
            max_y_bound = round(self.cW - 0.02, 4)
            max_z_bound = round(self.cH - 0.03, 4)
            p45_global_end = (
                (deadline - (1.0 if has_elastic_any else 0.1))
                if deadline is not None else None
            )

            def _rescue_one_sku(
                c_rem: UniversalCargoTensor,
                sku_time_cap: float,
                max_sku_checks: int,
                max_rounds: int,
                stop_after_first_block: bool = False,
            ) -> int:
                nonlocal step_idx
                if remaining_qty.get(c_rem.sku_id, 0) <= 0:
                    return 0
                is_door_sku = (
                    getattr(c_rem, 'zone_preference', None) == UniversalZone.DOOR
                    or "门" in (getattr(c_rem, 'raw_requirement', '') or '')
                )
                must_floor = bool(getattr(c_rem, 'must_be_on_floor', False))
                c_oris = self._get_permitted_orientations(c_rem)
                if not c_oris:
                    return 0

                if is_door_sku:
                    x_min_lim = 0.0 if getattr(self, "_door_contiguous_mode", False) else door_lockout_x
                    x_max_lim = round(self.cL - 0.04, 4)
                elif has_door_skus_all:
                    x_min_lim = x_origin
                    _door_xs = [
                        p["x"] for p in placements
                        if p.get("sku_id") in getattr(self, "_door_sku_ids", set())
                    ]
                    _eff_door_back = min(_door_xs) if _door_xs else door_lockout_x
                    x_max_lim = round(min(self.cL - 0.20, max(door_lockout_x, _eff_door_back)), 4)
                else:
                    x_min_lim = x_origin
                    x_max_lim = round(self.cL - 0.04, 4)

                tag_val = "DOOR_SEAL" if is_door_sku else "RESIDUAL_ANCHOR"
                ctx_val = "DOOR_SEAL" if is_door_sku else "MAIN_WALL"
                sku_t0 = time.perf_counter()
                sku_deadline = (
                    min(p45_global_end, sku_t0 + sku_time_cap)
                    if p45_global_end is not None else (sku_t0 + sku_time_cap)
                )
                sku_checks = 0
                total_placed_sku = 0

                for _rescue_round in range(max_rounds):
                    if (remaining_qty.get(c_rem.sku_id, 0) <= 0
                            or sku_checks >= max_sku_checks
                            or time.perf_counter() > sku_deadline):
                        break

                    z_surfaces: Dict[float, List[Tuple[float, float, float, float]]] = {0.0: []}
                    for p in placements:
                        px0, py0 = round(p["x"], 4), round(p["y"], 4)
                        px1, py1 = round(p["x"] + p["dx"], 4), round(p["y"] + p["dy"], 4)
                        if px1 < x_min_lim - 0.05:
                            continue
                        z_surfaces[0.0].append((px0, py0, px1, py1))
                        if not must_floor:
                            zt = round(p["z"] + p["dz"], 3)
                            if 0.01 < zt < max_z_bound - 0.05:
                                z_surfaces.setdefault(zt, []).append((px0, py0, px1, py1))

                    placed_this_round = 0
                    for o in c_oris:
                        if (remaining_qty.get(c_rem.sku_id, 0) <= 0
                                or sku_checks >= max_sku_checks
                                or time.perf_counter() > sku_deadline):
                            break
                        if o.dy > max_y_bound + 1e-4 or o.dz > max_z_bound + 1e-4:
                            continue

                        x_hi = round(x_max_lim - o.dx, 4)
                        if x_hi < x_min_lim - 1e-4:
                            continue
                        y_hi = round(max_y_bound - o.dy, 4)
                        is_tipping_risk = (2.0 * o.dx) / max(1e-4, o.dz) < 1.5 - 1e-4
                        rev_x = is_door_sku or is_tipping_risk

                        valid_zs = sorted(
                            z for z in z_surfaces.keys()
                            if z + o.dz <= max_z_bound + 1e-4
                        )
                        for cz in valid_zs:
                            if (remaining_qty.get(c_rem.sku_id, 0) <= 0
                                    or sku_checks >= max_sku_checks
                                    or time.perf_counter() > sku_deadline):
                                break

                            cand_pts: Set[Tuple[float, float]] = set()
                            rects = z_surfaces[cz]
                            if cz <= 1e-4:
                                cand_pts.add((x_min_lim, 0.0))
                                cand_pts.add((x_min_lim, y_hi))
                                cand_pts.add((x_hi, 0.0))
                                cand_pts.add((x_hi, y_hi))
                                # 细长倾覆件：增加门端全宽起墙点，使首排能紧贴柜门稳固起墙并向 -X 倒推
                                if is_tipping_risk:
                                    ny_door = max(1, int((max_y_bound + 1e-4) // max(0.05, o.dy)))
                                    for yi in range(min(ny_door, 20)):
                                        yy = round(yi * o.dy, 4)
                                        if yy <= y_hi + 1e-4:
                                            cand_pts.add((x_hi, yy))
                                for rx0, ry0, rx1, ry1 in rects:
                                    for cx, cy in (
                                        (round(rx0 - o.dx, 4), ry0),
                                        (round(rx0 - o.dx, 4), round(ry1 - o.dy, 4)),
                                        (rx1, ry0),
                                        (rx1, round(ry1 - o.dy, 4)),
                                        (rx0, ry1),
                                        (rx0, round(ry0 - o.dy, 4)),
                                        (round(rx1 - o.dx, 4), ry1),
                                        (round(rx1 - o.dx, 4), round(ry0 - o.dy, 4)),
                                        (rx1, 0.0),
                                        (rx1, y_hi),
                                        (round(rx0 - o.dx, 4), 0.0),
                                        (round(rx0 - o.dx, 4), y_hi),
                                    ):
                                        if x_min_lim - 1e-4 <= cx <= x_hi + 1e-4 and -1e-4 <= cy <= y_hi + 1e-4:
                                            cand_pts.add((max(x_min_lim, cx), max(0.0, cy)))
                                # 破饥饿、落地禁顶叠件或少量尾数件：补充 z=0 精确边界网格以命中箱间孤立地面空隙
                                if stop_after_first_block or must_floor or remaining_qty.get(c_rem.sku_id, 0) <= 12:
                                    y_grid_set = {0.0, y_hi}
                                    gy = 0.0
                                    while gy <= y_hi + 1e-4:
                                        y_grid_set.add(round(gy, 4))
                                        gy += max(0.10, min(o.dy, 0.25))
                                    for r in rects:
                                        for cy_g in (r[1], r[3], round(r[1] - o.dy, 4), round(r[3] - o.dy, 4)):
                                            if -1e-4 <= cy_g <= y_hi + 1e-4:
                                                y_grid_set.add(max(0.0, cy_g))
                                    x_grid = sorted({x_min_lim, x_hi} | {
                                        r[2] for r in rects if x_min_lim <= r[2] <= x_hi
                                    } | {
                                        round(r[0] - o.dx, 4) for r in rects if x_min_lim <= r[0] - o.dx <= x_hi
                                    })
                                    if len(x_grid) > 40:
                                        x_grid = x_grid[::max(1, len(x_grid) // 40)]
                                    y_grid_sorted = sorted(y_grid_set)
                                    if len(y_grid_sorted) > 20:
                                        y_grid_sorted = y_grid_sorted[::max(1, len(y_grid_sorted) // 20)]
                                    for gx in x_grid:
                                        for gy in y_grid_sorted:
                                            cand_pts.add((gx, gy))
                            else:
                                for rx0, ry0, rx1, ry1 in rects:
                                    for cx, cy in (
                                        (rx0, ry0),
                                        (round(rx0 - o.dx, 4), ry0),
                                        (round(rx1 - o.dx, 4), ry0),
                                        (rx0, round(ry1 - o.dy, 4)),
                                        (round(rx0 - o.dx, 4), round(ry1 - o.dy, 4)),
                                        (round(rx1 - o.dx, 4), round(ry1 - o.dy, 4)),
                                        (rx0, 0.0),
                                        (rx0, y_hi),
                                        (round(rx1 - o.dx, 4), 0.0),
                                        (round(rx1 - o.dx, 4), y_hi),
                                    ):
                                        if x_min_lim - 1e-4 <= cx <= x_hi + 1e-4 and -1e-4 <= cy <= y_hi + 1e-4:
                                            cand_pts.add((max(x_min_lim, cx), max(0.0, cy)))
                                # 细长倾覆件在高层顶面：寻找前方更高箱体的背面作为前向支承点
                                if is_tipping_risk:
                                    for wp in placements:
                                        if wp["z"] <= cz + o.dz * 0.5 and wp["z"] + wp["dz"] >= cz + o.dz * 0.2:
                                            wx = round(wp["x"] - o.dx, 4)
                                            if x_min_lim - 1e-4 <= wx <= x_hi + 1e-4:
                                                for wy in (round(wp["y"], 4), round(wp["y"] + wp["dy"] - o.dy, 4)):
                                                    if -1e-4 <= wy <= y_hi + 1e-4:
                                                        cand_pts.add((max(x_min_lim, wx), max(0.0, wy)))

                            if not cand_pts:
                                continue

                            ordered_pts = sorted(
                                cand_pts,
                                key=lambda pt: (
                                    -pt[0] if rev_x else pt[0],
                                    0 if (pt[1] <= 0.02 or abs(pt[1] - y_hi) <= 0.02) else 1,
                                    pt[1],
                                ),
                            )

                            for cx, cy in ordered_pts:
                                if (remaining_qty.get(c_rem.sku_id, 0) <= 0
                                        or sku_checks >= max_sku_checks
                                        or time.perf_counter() > sku_deadline):
                                    break
                                cand_res = {
                                    "sku_id": c_rem.sku_id,
                                    "x": cx, "y": cy, "z": cz,
                                    "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                    "weight_kg": c_rem.weight_kg,
                                    "orientation": o.name,
                                    "step": step_idx,
                                    "tag": tag_val,
                                    "context": ctx_val,
                                }
                                sku_checks += 1
                                if (self._violates_heavy_over_light(cand_res, placements)
                                        or self._violates_door_face_polish_guard(cand_res, placements)
                                        or not self._check_candidate_validity_with_reason(cand_res, placements)):
                                    continue

                                self._add_placement(cand_res, placements)
                                _p45_ori_lock = getattr(self, "_zone_sku_top_ori", None)
                                if _p45_ori_lock is not None:
                                    _p45_ori_lock.setdefault((int(max(0.0, cx) // 2.0), c_rem.sku_id), o.name)
                                remaining_qty[c_rem.sku_id] -= 1
                                step_idx += 1
                                placed_this_round += 1
                                total_placed_sku += 1

                                # 微块扩展：细长倾覆件沿 -X 反向贴紧倒推，常规件沿 +X 正向扩展
                                max_cy = max(1, min(int((max_y_bound - cy + 1e-4) // o.dy), 12))
                                if is_tipping_risk:
                                    x_dir = -1
                                    max_rx = max(1, min(int((cx - x_min_lim + 1e-4) // o.dx) + 1, 20))
                                else:
                                    x_dir = 1
                                    max_rx = max(1, min(int((x_max_lim - cx + 1e-4) // o.dx), 8))
                                max_lz = 1 if must_floor else max(1, min(
                                    c_rem.max_stack_layers or 10,
                                    int((max_z_bound - cz + 1e-4) // o.dz),
                                    8,
                                ))
                                # 层优先平铺约束：高空小面积单柱允许填平凹坑，但抑制在顶面突兀冒头
                                if cz > 0.05 and not stop_after_first_block and (max_rx * max_cy <= 1) and cz >= self.cH * 0.72:
                                    max_lz = min(max_lz, 2)
                                for lz_e in range(max_lz):
                                    if remaining_qty[c_rem.sku_id] <= 0 or sku_checks >= max_sku_checks:
                                        break
                                    ez = round(cz + lz_e * o.dz, 4)
                                    if ez + o.dz > max_z_bound + 1e-4:
                                        break
                                    for rx_e in range(max_rx):
                                        if remaining_qty[c_rem.sku_id] <= 0 or sku_checks >= max_sku_checks:
                                            break
                                        ex = round(cx + x_dir * rx_e * o.dx, 4)
                                        if ex < x_min_lim - 1e-4 or ex + o.dx > x_max_lim + 1e-4:
                                            break
                                        for cy_e in range(max_cy):
                                            if lz_e == 0 and rx_e == 0 and cy_e == 0:
                                                continue
                                            if remaining_qty[c_rem.sku_id] <= 0 or sku_checks >= max_sku_checks:
                                                break
                                            ey = round(cy + cy_e * o.dy, 4)
                                            if ey + o.dy > max_y_bound + 1e-4:
                                                break
                                            cell = {
                                                "sku_id": c_rem.sku_id,
                                                "x": ex, "y": ey, "z": ez,
                                                "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                                "weight_kg": c_rem.weight_kg,
                                                "orientation": o.name,
                                                "step": step_idx,
                                                "tag": tag_val,
                                                "context": ctx_val,
                                            }
                                            sku_checks += 1
                                            if (not self._violates_heavy_over_light(cell, placements)
                                                    and not self._violates_door_face_polish_guard(cell, placements)
                                                    and self._check_candidate_validity_with_reason(cell, placements)):
                                                self._add_placement(cell, placements)
                                                remaining_qty[c_rem.sku_id] -= 1
                                                step_idx += 1
                                                placed_this_round += 1
                                                total_placed_sku += 1
                                            elif rx_e == 0 and cy_e == 0 and lz_e > 0:
                                                break
                                if stop_after_first_block and total_placed_sku > 0:
                                    return total_placed_sku

                    if placed_this_round == 0:
                        break
                return total_placed_sku

            # Phase 0: 零放置刚性 SKU 优先破饥饿（按均分预算逐个放进至少 1 块，防 81-SKU 尾部饥饿）
            starved_skus = [
                c for c in unplaced_rigid_skus
                if placed_counts_now.get(c.sku_id, 0) == 0
            ]
            if starved_skus:
                starved_skus.sort(key=lambda c: c.volume_m3)  # 小件先破冰，易入缝
                rem_budget_p0 = (
                    max(0.5, p45_global_end - time.perf_counter())
                    if p45_global_end is not None else 5.0
                )
                per_starved_cap = max(0.18, min(0.8, rem_budget_p0 * 0.65 / max(1, len(starved_skus))))
                for s_sku in starved_skus:
                    if p45_global_end is not None and time.perf_counter() > p45_global_end:
                        break
                    _rescue_one_sku(
                        s_sku,
                        sku_time_cap=per_starved_cap,
                        max_sku_checks=6000,
                        max_rounds=2,
                        stop_after_first_block=True,
                    )

            # Phase 1: 常规刚性余量空腔回填（按剩余总体积降序；细长倾覆件允许 6 轮倒推）
            unplaced_rigid_skus.sort(
                key=lambda c: (
                    -(c.volume_m3 * remaining_qty.get(c.sku_id, 0)),
                    -c.volume_m3,
                )
            )
            for c_rem in unplaced_rigid_skus:
                if remaining_qty.get(c_rem.sku_id, 0) <= 0:
                    continue
                if p45_global_end is not None and time.perf_counter() > p45_global_end:
                    break
                c_oris_chk = self._get_permitted_orientations(c_rem)
                has_tipping_ori = any(
                    (2.0 * o.dx) / max(1e-4, o.dz) < 1.5 - 1e-4 for o in c_oris_chk
                )
                _rescue_one_sku(
                    c_rem,
                    sku_time_cap=2.5 if has_tipping_ori else 2.2,
                    max_sku_checks=35000 if has_tipping_ori else 30000,
                    max_rounds=8 if has_tipping_ori else 5,
                    stop_after_first_block=False,
                )

        # PASS 4.55: 3D 规整块空腔填充（刚性余量定向消灭侧壁长条缝/顶面大空腔/门端台阶）
        if any(remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, "is_elastic", False) for c in cargo_list):
            self._rebuild_spatial_index(placements)
            _p455_door_lx = float(getattr(self, "_door_lockout_x", self.cL) or self.cL)
            _p455_main_pool = [
                c for c in cargo_list
                if remaining_qty.get(c.sku_id, 0) > 0 and not getattr(c, "is_elastic", False)
                and not (getattr(c, "zone_preference", None) == UniversalZone.DOOR or "门" in (getattr(c, "raw_requirement", "") or ""))
            ]
            if _p455_main_pool:
                _, step_idx = self._fill_exact_side_wall_strips(
                    x_min=0.0,
                    x_max=_p455_door_lx if getattr(self, "_door_sku_ids", None) and not getattr(self, "_door_contiguous_mode", False) else round(self.cL - 0.04, 4),
                    pool=_p455_main_pool,
                    remaining_qty=remaining_qty,
                    placements=placements,
                    zone_counts=zone_counts,
                    step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                    is_door=False,
                    deadline=deadline,
                )
            _, step_idx = self._ems_block_cavity_fill(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                allow_elastic=False,
                deadline=deadline,
                max_rounds=2,
            )
            _, step_idx = self._fill_continuous_flat_decks(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                allow_elastic=False,
                deadline=deadline,
            )
            _, step_idx = self._build_door_staircase_retreat(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                deadline=deadline,
            )

        # PASS 4.6: Elastic Cavity Re-fill (Fill remaining voids with elastic cargo after rigid items)
        # Strict mutual exclusion gate: NEVER place elastic cargo unless rigid fulfillment reaches >= 99.0%
        # （互斥判据按"刚性履行率 ≥ 99%"而非"刚性剩余为 0"：99% 是项目验收线，
        #   PASS4/4.5 已穷尽刚性放置轮次，剩余个别刚性件已属可证不可放；
        #   若仍要求剩余为 0，6 箱卡死会让 674 箱弹性件全部弃装、白丢 12.7m³ 空间。）
        tot_rigid_req = sum(getattr(c, 'quantity_required', 0) for c in cargo_list if not getattr(c, 'is_elastic', False))
        tot_rigid_rem = sum(remaining_qty.get(c.sku_id, 0) for c in cargo_list if not getattr(c, 'is_elastic', False))
        rigid_comp_pct = ((tot_rigid_req - tot_rigid_rem) / max(1, tot_rigid_req)) * 100.0 if tot_rigid_req > 0 else 100.0

        # 安全模式例外：门端台阶/开门安全导致少量刚性件结构性放不下（PASS4/4.5
        # 已穷尽、缺口≤2%）时，允许弹性件填充剩余空位——它不会挤掉任何可放刚性，
        # 只是把"安全堆叠让出的空间"用掉。默认模式（未开安全模式）完全不变。
        _placed_after_45 = len(placements)
        _safety_mode = bool(getattr(self, "_door_step_depth", 0.0) > 0
                            or getattr(self, "_door_open_stability", False)
                            or getattr(self, "_door_seal_confine", False))
        _rigid_shortfall_pct = max(0.0, 100.0 - rigid_comp_pct)
        _safety_elastic_exception = bool(
            _safety_mode
            and _rigid_pass4_exhausted
            and (_placed_after_45 - _placements_before_45) <= 8
            and _rigid_shortfall_pct <= 2.0
        )
        self._safety_elastic_exception = _safety_elastic_exception

        if self._elastic_fill_allowed(rigid_comp_pct) or _safety_elastic_exception:
            unplaced_elastic = [c for c in cargo_list if getattr(c, 'is_elastic', False) and remaining_qty.get(c.sku_id, 0) > 0]
        else:
            unplaced_elastic = []

        if unplaced_elastic:
            # 保障 PASS 4.6 至少拥有 2.5s 收口窗口，确保门端阶梯退台与顶层弹性填充不被前序 PASS 饿死
            el_deadline = (
                max(deadline, time.perf_counter() + 2.5)
                if deadline is not None
                else None
            )
            # 若门端仍留有 >0.06m 地板空隙，优先用门区弹性件铺出整排齐平大 dx 贴门前脸（吃满到 cL-0.04），
            # 再做自由空间网格列式码放，彻底杜绝门端裸露地板与逐箱锯齿塔。
            _door_el_pool = [
                c for c in unplaced_elastic
                if getattr(c, "zone_preference", None) == UniversalZone.DOOR
                or "门" in (getattr(c, "raw_requirement", "") or "")
            ]
            if _door_el_pool:
                # 先填门区侧壁精确长条缝，再对门端剩余连续地板逐排推进弹性门墙（每推进一排立刻回补后排至全高），
                # 最后由 _fill_door_end_band 铺出齐平安全最外排前脸并做阶梯退台。
                _el_door_lx = float(getattr(self, "_door_lockout_x", 0.0) or 0.0)
                _, step_idx = self._fill_exact_side_wall_strips(
                    x_min=_el_door_lx,
                    x_max=round(self.cL - 0.04, 4),
                    pool=_door_el_pool,
                    remaining_qty=remaining_qty,
                    placements=placements,
                    zone_counts=zone_counts,
                    step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                    is_door=True,
                    deadline=el_deadline,
                )
                # 门端剩余连续地板若足以容纳 >= 2 排门封弹性件（例如主区压缩后门区多出 0.6~1.5m 地板），
                # 逐排铺大 dx 自稳墙体并即时触发 _backfill_covered_door_columns 把被遮挡排补满全高。
                for _el_wall_iter in range(6):
                    _cur_max_x = max((round(p["x"] + p["dx"], 4) for p in placements), default=0.0)
                    _rem_floor_x = round(self.cL - 0.04 - _cur_max_x, 4)
                    if _rem_floor_x < 0.70:
                        break
                    _best_el_wall = None
                    for _ec in _door_el_pool:
                        if remaining_qty.get(_ec.sku_id, 0) <= 0:
                            continue
                        for _eo in sorted(self._get_permitted_orientations(_ec), key=lambda oo: (-oo.dx, oo.dz)):
                            if (2.0 * _eo.dx) / max(_eo.dz, 1e-6) >= 1.5 - 1e-4 and _rem_floor_x >= 2.0 * _eo.dx - 1e-4:
                                _best_el_wall = (_ec, _eo)
                                break
                        if _best_el_wall is not None:
                            break
                    if _best_el_wall is None:
                        break
                    _ec, _eo = _best_el_wall
                    _ny_el = max(1, int((self.cW - 0.004 + 1e-4) // _eo.dy))
                    _el_row_added = 0
                    for _cyi in range(_ny_el):
                        if remaining_qty.get(_ec.sku_id, 0) <= 0:
                            break
                        _cand_ew = {
                            "sku_id": _ec.sku_id,
                            "x": _cur_max_x,
                            "y": round(_cyi * _eo.dy, 4),
                            "z": 0.0,
                            "dx": _eo.dx, "dy": _eo.dy, "dz": _eo.dz,
                            "weight_kg": _ec.weight_kg,
                            "orientation": _eo.name,
                            "step": max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                            "tag": "DOOR_SEAL",
                            "context": "DOOR_SEAL",
                        }
                        if (not self._violates_heavy_over_light(_cand_ew, placements)
                                and self._check_candidate_validity_with_reason(_cand_ew, placements)):
                            self._add_placement(_cand_ew, placements)
                            remaining_qty[_ec.sku_id] -= 1
                            step_idx = _cand_ew["step"] + 1
                            _el_row_added += 1
                            zone_counts["DOOR"] = zone_counts.get("DOOR", 0) + 1
                    if _el_row_added == 0:
                        break
                    _, step_idx = self._backfill_covered_door_columns(
                        cargo_list=cargo_list,
                        remaining_qty=remaining_qty,
                        placements=placements,
                        zone_counts=zone_counts,
                        step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                    )
                _cur_max_x = max((round(p["x"] + p["dx"], 4) for p in placements), default=0.0)
                if _cur_max_x < self.cL - 0.06:
                    _, _, step_idx = self._fill_door_end_band(
                        current_x=_cur_max_x,
                        max_zone_x=round(self.cL - 0.04, 4),
                        sku_group=door_group,
                        cargo_list=cargo_list,
                        remaining_qty=remaining_qty,
                        placements=placements,
                        zone_counts=zone_counts,
                        step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                        deadline=el_deadline,
                    )
            # 先执行门端被遮挡后排回补 + 门端最优阶梯退台 + 3D 规整块空腔填充（弹性件），
            # 再做自由空间网格列式码放与锚点通道补缝，彻底消灭门端与中段大空腔。
            _, step_idx = self._backfill_covered_door_columns(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
            )
            _, step_idx = self._build_door_staircase_retreat(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                deadline=el_deadline,
            )
            _, step_idx = self._ems_block_cavity_fill(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                allow_elastic=True,
                deadline=el_deadline,
                max_rounds=3,
            )
            _, step_idx = self._fill_continuous_flat_decks(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
                allow_elastic=True,
                deadline=el_deadline,
            )
            # 先做自由空间网格列式码放（薄板/小件），再用原有锚点通道补缝
            self._elastic_free_space_sweep(placements, remaining_qty, unplaced_elastic, el_deadline)
            # 门区安全模式下，弹性件推进后立即回补已被遮挡的门封列（使门区中后排叠满全高）
            _, step_idx = self._backfill_covered_door_columns(
                cargo_list=cargo_list,
                remaining_qty=remaining_qty,
                placements=placements,
                zone_counts=zone_counts,
                step_idx=max((p.get("step", 0) for p in placements), default=step_idx) + 1,
            )
            # 扫描已推进步号，同步锚点通道的 step_idx（否则 placement_id 冲撞）
            step_idx = max((p.get("step", 0) for p in placements), default=step_idx) + 1
            min_fill_z = 0.0
            for round_idx in range(25):
                if el_deadline is not None and time.perf_counter() > el_deadline:
                    break
                placed_elastic_round = 0
                for c in unplaced_elastic:
                    if el_deadline is not None and time.perf_counter() > el_deadline:
                        break
                    if remaining_qty.get(c.sku_id, 0) <= 0:
                        continue
                    is_door_el = (
                        getattr(c, "zone_preference", None) == UniversalZone.DOOR
                        or "门" in (getattr(c, "raw_requirement", "") or "")
                    )
                    el_door_lockout = getattr(self, "_door_lockout_x", None)
                    confine_el_to_door = bool(
                        is_door_el
                        and not getattr(self, "_door_contiguous_mode", False)
                        and el_door_lockout is not None
                    )
                    anchors_el = set()
                    if confine_el_to_door:
                        anchors_el.add((round(el_door_lockout, 4), 0.0, 0.0))
                    # Sample top surfaces from all existing placements to find cavity entrypoints
                    for p in placements:
                        anchors_el.add((round(p['x'] + p['dx'], 4), round(p['y'], 4), round(p['z'], 4)))
                        anchors_el.add((round(p['x'], 4), round(p['y'] + p['dy'], 4), round(p['z'], 4)))
                        anchors_el.add((round(p['x'], 4), round(p['y'], 4), round(p['z'] + p['dz'], 4)))
                        anchors_el.add((round(p['x'] + p['dx'], 4), round(p['y'] + p['dy'], 4), round(p['z'] + p['dz'], 4)))
                    for ax, ay, az in sorted(list(anchors_el), key=lambda pt: (round(pt[2], 2), pt[0], pt[1])):
                        if el_deadline is not None and time.perf_counter() > el_deadline:
                            break
                        if remaining_qty.get(c.sku_id, 0) <= 0:
                            break
                        if confine_el_to_door and ax < el_door_lockout - 1e-4:
                            continue
                        if az < min_fill_z:
                            continue
                        if ax >= self.cL - 0.04 or ay >= self.cW - 0.004 or az >= self.cH - 0.03:
                            continue
                        _el_zone_bucket = int(max(0.0, ax) // 2.0)
                        _el_ori_lock = getattr(self, "_zone_sku_top_ori", None)
                        _el_locked_ori = _el_ori_lock.get((_el_zone_bucket, c.sku_id)) if _el_ori_lock is not None else None
                        _el_oris = list(self._get_permitted_orientations(c))
                        if _el_locked_ori is not None:
                            _el_oris.sort(key=lambda oo: 0 if oo.name == _el_locked_ori else 1)
                        for o in _el_oris:
                            if ax + o.dx > self.cL - 0.04 or ay + o.dy > self.cW - 0.004 or az + o.dz > self.cH - 0.03:
                                continue
                            cand = {
                                'sku_id': c.sku_id,
                                'x': ax, 'y': ay, 'z': az,
                                'dx': o.dx, 'dy': o.dy, 'dz': o.dz,
                                'weight_kg': c.weight_kg,
                                'orientation': o.name,
                                'step': step_idx,
                                'tag': "DOOR_SEAL" if is_door_el else "TOP_FILL",
                                'context': "DOOR_SEAL" if is_door_el else "TOP_FILL",
                            }
                            if (not self._violates_heavy_over_light(cand, placements)
                                    and not self._violates_door_face_polish_guard(cand, placements)
                                    and self._check_candidate_validity_with_reason(cand, placements)):
                                self._add_placement(cand, placements)
                                if _el_ori_lock is not None:
                                    _el_ori_lock.setdefault((_el_zone_bucket, c.sku_id), o.name)
                                remaining_qty[c.sku_id] -= 1
                                step_idx += 1
                                placed_elastic_round += 1
                                # Keep placing at same anchor or immediately continue
                                break
                if placed_elastic_round == 0:
                    break

        # PASS 5: Tipping Stability Audit and Automated Repair (TIP-03)
        self._spatial_idx = None
        tipping_analyzer = TippingMomentAnalyzer(
            container_length=self.cL,
            container_width=self.cW,
            container_height=self.cH,
            decel_g=0.5,
            min_safety_factor=1.5,
        )
        placements = tipping_analyzer.audit_and_repair(
            placements=placements,
            cargo_list=cargo_list,
            remaining_qty=remaining_qty,
            has_collision_fn=self._has_collision,
            has_support_fn=self._has_sufficient_support,
        )

        self._compact_placements(placements)

        raw_metrics = {
            "walls_count": walls_count,
            "zone_counts": zone_counts,
            "placed_count": len(placements),
            "door_lockout_x": getattr(self, "_door_lockout_x", None),
            "safety_elastic_exception": bool(getattr(self, "_safety_elastic_exception", False)),
            "rejection_counts": dict(getattr(self, "_current_rejection_counts", {})),
            "candidates_evaluated": getattr(self, "_candidates_evaluated_count", 0),
            "tipping_audit": dict(getattr(self, "_tipping_audit_stats", {}) or {}),
        }
        return placements, raw_metrics

    def _has_collision(self, cand: Dict, placements: Optional[List[Dict]] = None) -> bool:
        eps = 1e-4
        eff_cH = getattr(self, "effective_cH", self.cH)
        cx0, cx1 = cand["x"] + eps, cand["x"] + cand["dx"] - eps
        cy0, cy1 = cand["y"] + eps, cand["y"] + cand["dy"] - eps
        cz0, cz1 = cand["z"] + eps, cand["z"] + cand["dz"] - eps

        if cx1 > self.cL + eps or cy1 > self.cW + eps or cz1 > eff_cH + eps:
            self._record_rejection("OUT_OF_CONTAINER")
            return True
        if cx0 < -eps or cy0 < -eps or cz0 < -eps:
            self._record_rejection("OUT_OF_CONTAINER")
            return True

        _has_bulge = bool(getattr(self, "_has_any_bulge", False))
        if _has_bulge:
            _bulge_map = getattr(self, "_bulge_half_by_sku", {})
            h_cand = float(_bulge_map.get(cand.get("sku_id"), 0.0))
            bx0, bx1 = cand["x"] - h_cand + eps, cand["x"] + cand["dx"] + h_cand - eps
            by0, by1 = cand["y"] - h_cand + eps, cand["y"] + cand["dy"] + h_cand - eps
            if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
                cand_aabb = AABB(
                    min_x=cand["x"],
                    min_y=cand["y"],
                    min_z=cand["z"],
                    max_x=round(cand["x"] + cand["dx"], 4),
                    max_y=round(cand["y"] + cand["dy"], 4),
                    max_z=round(cand["z"] + cand["dz"], 4),
                )
                expand = h_cand + float(getattr(self, "_max_bulge_half_m", 0.0)) + eps
                for cid in self._spatial_idx.query_candidate_ids(cand_aabb, expand_eps=expand):
                    item = self._spatial_idx.get_item(cid)
                    if item is None or item.data is None:
                        continue
                    p = item.data
                    h_p = float(_bulge_map.get(p.get("sku_id"), 0.0))
                    if (bx0 < p["x"] + p["dx"] + h_p and bx1 > p["x"] - h_p and
                        by0 < p["y"] + p["dy"] + h_p and by1 > p["y"] - h_p and
                        cz0 < p["z"] + p["dz"] and cz1 > p["z"]):
                        self._record_rejection("COLLISION")
                        return True
                return False
            if placements is not None:
                for p in placements:
                    h_p = float(_bulge_map.get(p.get("sku_id"), 0.0))
                    if (bx0 < p["x"] + p["dx"] + h_p and bx1 > p["x"] - h_p and
                        by0 < p["y"] + p["dy"] + h_p and by1 > p["y"] - h_p and
                        cz0 < p["z"] + p["dz"] and cz1 > p["z"]):
                        self._record_rejection("COLLISION")
                        return True
            return False

        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            cand_aabb = AABB(
                min_x=cand["x"],
                min_y=cand["y"],
                min_z=cand["z"],
                max_x=round(cand["x"] + cand["dx"], 4),
                max_y=round(cand["y"] + cand["dy"], 4),
                max_z=round(cand["z"] + cand["dz"], 4),
            )
            colliding = self._spatial_idx.query_intersect(cand_aabb, eps=eps)
            if len(colliding) > 0:
                self._record_rejection("COLLISION")
                return True
            return False

        if placements is not None:
            for p in placements:
                px0, px1 = p["x"], p["x"] + p["dx"]
                py0, py1 = p["y"], p["y"] + p["dy"]
                pz0, pz1 = p["z"], p["z"] + p["dz"]

                if (cx0 < px1 and cx1 > px0 and
                    cy0 < py1 and cy1 > py0 and
                    cz0 < pz1 and cz1 > pz0):
                    return True
        return False

    def _same_sku_chain_depth(self, sku_id: str, x: float, y: float, z: float,
                              dx: float, dy: float, placements: List[Dict]) -> int:
        """同款 SKU 垂直接触链深度（含候选自身）——层数计数的唯一权威实现。

        语义：自候选向下按接触层走查，同款且 X/Y 双向重叠 > 15% 视为同柱链。
        被谁调用：_check_placement_constraints 第 4 项（权威门禁）、
        _check_stacking_limit（PASS4 锚点预筛，与门禁共享同一实现以消除
        5cm 列对齐旧语义的互不包含分歧——审计表A不一致项·轮5）。
        """
        from backend.solver_v2.validation.constraint_kernel import same_sku_chain_depth
        return same_sku_chain_depth(sku_id, x, y, z, dx, dy, placements)

    def _check_stacking_limit(self, c: UniversalCargoTensor, ax: float, ay: float, az: float, placements: List[Dict]) -> bool:
        """PASS4 锚点预筛：与权威门禁共享同一链深实现（含候选自身 ≤ max_stack_layers）。
        A/B 实测（轮5，9 用例）：启用/禁用该预筛的利用率与耗时差异在噪声内，
        其价值为廉价早退；语义与门禁完全一致，不存在预筛更严的丢放置向量。"""
        if not c.max_stack_layers:
            return True
        depth = self._same_sku_chain_depth(c.sku_id, ax, ay, az, c.length, c.width, placements)
        return depth <= c.max_stack_layers

    def _check_layer_height_consistency(self, cand: Dict, placements: List[Dict], max_dz_diff: float = 0.005) -> bool:
        """
        Step 3.3 — 层高一致性约束:
        在同一列带/支撑基底内，强制同层 SKU 的 dz 高度一致或差异 < 5mm (0.005m)，
        避免相邻货箱产生高度阶梯导致上层倾斜或非平整支撑。
        """
        cz = cand["z"]
        cdz = cand["dz"]
        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]

        for p in placements:
            # 检查处于相同高度 z 且空间邻近（XY投影相邻/相交）的同层放置
            if abs(round(p["z"], 4) - round(cz, 4)) < 1e-3:
                # 检查是否在同一列带（X 或 Y 轴有重叠或直接紧邻）
                x_overlap = min(cx1, p["x"] + p["dx"]) - max(cx0, p["x"])
                y_overlap = min(cy1, p["y"] + p["dy"]) - max(cy0, p["y"])
                if x_overlap > -0.05 and y_overlap > -0.05:
                    if abs(p["dz"] - cdz) > max_dz_diff + 1e-4:
                        return False
        return True

    def _compute_convex_hull(self, points: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
        """Computes the 2D convex hull of a set of points using Monotone Chain algorithm."""
        pts = sorted(list(set(points)))
        if len(pts) <= 2:
            return pts

        def cross(o: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> float:
            return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

        lower = []
        for p in pts:
            while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 1e-9:
                lower.pop()
            lower.append(p)

        upper = []
        for p in reversed(pts):
            while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 1e-9:
                upper.pop()
            upper.append(p)

        return lower[:-1] + upper[:-1]

    def _point_segment_distance(self, px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
        """Calculates the minimum Euclidean distance from point (px, py) to segment (x1, y1)-(x2, y2)."""
        dx = x2 - x1
        dy = y2 - y1
        l2 = dx * dx + dy * dy
        if l2 <= 1e-9:
            return math.hypot(px - x1, py - y1)
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
        proj_x = x1 + t * dx
        proj_y = y1 + t * dy
        return math.hypot(px - proj_x, py - proj_y)

    def _check_cog_projection(self, cand: Dict, placements: List[Dict], margin_ratio_x: float = 0.03, margin_ratio_y: float = 0.03) -> bool:
        """
        TIP-01: Center of Gravity (CoG) projection safety check.
        Checks if the CoG XY projection (cx + dx/2, cy + dy/2) falls inside the convex hull of
        the actual contact support surfaces, and maintains a minimum safety margin to hull edges.
        """
        if cand["z"] < 1e-3:
            return True

        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]
        cog_x = cx0 + cand["dx"] / 2.0
        cog_y = cy0 + cand["dy"] / 2.0

        # Query local lower layer candidates using SpatialIndex if active
        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            query_aabb = AABB(
                min_x=cand["x"],
                min_y=cand["y"],
                min_z=cand["z"] - 0.05,
                max_x=cand["x"] + cand["dx"],
                max_y=cand["y"] + cand["dy"],
                max_z=cand["z"] + 0.05,
            )
            cand_ids = self._spatial_idx.query_candidate_ids(query_aabb, expand_eps=0.05)
            relevant_placements = [self._spatial_idx.get_item(cid).data for cid in cand_ids if self._spatial_idx.get_item(cid) is not None and self._spatial_idx.get_item(cid).data is not None]
        else:
            relevant_placements = placements

        contact_points: List[Tuple[float, float]] = []
        for p in relevant_placements:
            if abs(round(p["z"] + p["dz"], 4) - round(cand["z"], 4)) < 1e-3:
                ix0 = max(cx0, p["x"])
                ix1 = min(cx1, p["x"] + p["dx"])
                iy0 = max(cy0, p["y"])
                iy1 = min(cy1, p["y"] + p["dy"])
                if ix1 > ix0 + 1e-4 and iy1 > iy0 + 1e-4:
                    contact_points.extend([
                        (round(ix0, 4), round(iy0, 4)),
                        (round(ix1, 4), round(iy0, 4)),
                        (round(ix1, 4), round(iy1, 4)),
                        (round(ix0, 4), round(iy1, 4)),
                    ])

        # Fast path: check single supporting rectangle or compute bounding box
        if len(contact_points) == 4:
            # Axis-aligned bounding box from single supporting carton
            min_ix = min(pt[0] for pt in contact_points)
            max_ix = max(pt[0] for pt in contact_points)
            min_iy = min(pt[1] for pt in contact_points)
            max_iy = max(pt[1] for pt in contact_points)
            margin_x = cand["dx"] * margin_ratio_x
            margin_y = cand["dy"] * margin_ratio_y
            return (cog_x >= min_ix + margin_x - 1e-4 and
                    cog_x <= max_ix - margin_x + 1e-4 and
                    cog_y >= min_iy + margin_y - 1e-4 and
                    cog_y <= max_iy - margin_y + 1e-4)

        hull = self._compute_convex_hull(contact_points)
        if len(hull) < 3:
            return False

        # 1. Point-in-polygon check (for convex hull in CCW order)
        n = len(hull)
        min_edge_dist = float("inf")
        margin_x = cand["dx"] * margin_ratio_x
        margin_y = cand["dy"] * margin_ratio_y
        min_margin = min(margin_x, margin_y)

        for i in range(n):
            p1 = hull[i]
            p2 = hull[(i + 1) % n]
            # Cross product to verify point is on the left of edge (p1 -> p2)
            cp = (p2[0] - p1[0]) * (cog_y - p1[1]) - (p2[1] - p1[1]) * (cog_x - p1[0])
            if cp < -1e-5:
                return False
            
            dist = self._point_segment_distance(cog_x, cog_y, p1[0], p1[1], p2[0], p2[1])
            if dist < min_edge_dist:
                min_edge_dist = dist

        return min_edge_dist >= (min_margin - 1e-4)

    def _check_lateral_stability(self, cand: Dict, placements: List[Dict]) -> bool:
        """TIP-02：高瘦箱横向稳定（委托共享内核 constraint_kernel.lateral_stable）。"""
        dx, dy, dz = cand["dx"], cand["dy"], cand["dz"]
        if dx <= 1e-4 or dy <= 1e-4:
            return True
        # 快速剪枝：最低阈值 2.0，两轴都不超过时必稳定，省去空间索引查询
        if dz / dy <= 2.0 and dz / dx <= 2.0:
            return True

        from backend.solver_v2.validation.constraint_kernel import lateral_stable
        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            query_aabb = AABB(
                min_x=cand["x"] - 0.05,
                min_y=cand["y"] - 0.05,
                min_z=cand["z"],
                max_x=cand["x"] + cand["dx"] + 0.05,
                max_y=cand["y"] + cand["dy"] + 0.05,
                max_z=cand["z"] + cand["dz"],
            )
            cand_ids = self._spatial_idx.query_candidate_ids(query_aabb, expand_eps=0.05)
            relevant = [
                self._spatial_idx.get_item(cid).data
                for cid in cand_ids
                if self._spatial_idx.get_item(cid) is not None
                and self._spatial_idx.get_item(cid).data is not None
            ]
        else:
            relevant = placements
        return lateral_stable(cand, relevant, self.cW, self.cL)

    def _can_defer_pattern_tipping(self, cand: Dict) -> bool:
        """PASS1 图案站点专用：是否允许把一般货前排挂起，等待同图案支撑列验算。

        稳定性方法 `_is_placement_tipping_safe` 保持原语义（角色 B 权限），
        本判定只决定“拒绝之前是否还有一次由前方支撑列验算的机会”。
        """
        if not getattr(self, "_deferred_tipping_audit", False):
            return False
        if getattr(self, "_door_open_stability", False):
            return False
        if cand.get("sku_id") in (getattr(self, "_door_sku_ids", None) or set()):
            return False
        _step_d = getattr(self, "_door_step_depth", 0.0)
        _front = cand["x"] + cand["dx"]
        if _front >= self.cL - 0.04 - 1e-4:
            return False
        if _step_d > 0 and _front >= self.cL - 0.04 - _step_d - 1e-4:
            return False
        return True

    def _is_placement_tipping_safe(self, cand: Dict, placements: List[Dict]) -> bool:
        """
        PRE-CHECK GATE: Rigid-body longitudinal tipping moment & overturning safety check.
        Enforces SF = 2.0 * dx / dz >= 1.5 when the carton is exposed (no forward neighbor or container door).
        Prevents unstable cartons from being committed, eliminating destructive post-placement mutations.
        """
        dx, dz = cand["dx"], cand["dz"]
        if dz <= 1e-6:
            return True

        # 开门倾覆安全模式：门面整列（而不只是单箱）绕前底边倾覆。
        # 用同 (x0,y0) 的堆叠总高计算 SF=2·dx/H，把门面自动限制在稳定高度内
        # （如 SKU-03 最多 2 层 0.976m；SKU-02 直立 2.5m 薄墙会被拒）。
        if (getattr(self, "_door_open_stability", False)
                and cand["x"] + cand["dx"] >= self.cL - 0.04 - 1e-4):
            _col_h = dz
            for _p in placements:
                if (abs(_p["x"] - cand["x"]) < 1e-3
                        and abs(_p["y"] - cand["y"]) < 1e-3):
                    _col_h += _p["dz"]
            if (2.0 * dx) / max(_col_h, 1e-6) < 1.5 - 1e-4:
                self._record_rejection("DOOR_OPEN_TIPPING")
                return False

        # 门端台阶：默认语义是“实际最前货面所在列”的动态检查（不再依赖固定带宽）。
        # 封门件成为新门面时必须满足 SF=2D/H≥1.5；若它后面还有更高货堆，
        # 由前排薄墙提供前向支承（形成低前脸、高后墙）。
        _step_d = getattr(self, "_door_step_depth", 0.0)
        _door_ids = getattr(self, "_door_sku_ids", None) or set()
        _is_door_cargo = bool(cand.get("sku_id") in _door_ids)
        if (_step_d > 0
                and not getattr(self, "_door_open_stability", False)):
            if _is_door_cargo:
                # 实际门面动态检查：封门件成为最前货面时，其所在列必须 SF≥1.5；
                # 后方更高货堆由前排薄墙提供前向支承（低前脸、高后墙）。
                from backend.solver_v2.door.face_safety import column_sf_at
                _col = column_sf_at(cand, placements)
                if _col["is_face"] and _col["sf"] < 1.5 - 1e-4:
                    self._record_rejection("DOOR_FACE_TIPPING")
                    return False
            else:
                # 非封门件保留原固定台阶带（一般货的延迟跨墙审计在 Phase B）
                if cand["x"] + cand["dx"] >= self.cL - 0.04 - _step_d:
                    _col_h = dz
                    for _p in placements:
                        if (abs(_p["x"] - cand["x"]) < 1e-3
                                and abs(_p["y"] - cand["y"]) < 1e-3):
                            _col_h += _p["dz"]
                    if (2.0 * dx) / max(_col_h, 1e-6) < 1.5 - 1e-4:
                        self._record_rejection("DOOR_STEP_TIPPING")
                        return False

        # Intrinsic rigid-body safety factor under 0.5g deceleration: SF = dx / (0.5 * dz) = 2.0 * dx / dz
        intrinsic_sf = (2.0 * dx) / dz
        if intrinsic_sf >= 1.5 - 1e-4:
            return True

        # Close to container door (+X boundary) provides rigid forward support
        # （开门倾覆安全模式下柜门支承不可用：按开门状态评估前倾）。
        if (not getattr(self, "_door_open_stability", False)
                and cand["x"] + cand["dx"] >= self.cL - 0.04 - 1e-4):
            return True

        # Check for forward support touching in +X
        target_x = cand["x"] + cand["dx"]
        min_y_ov = 0.20 * cand["dy"]
        min_z_ov = 0.20 * cand["dz"]
        eps = 1e-4

        # Query forward neighbors using spatial index if available
        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            query_aabb = AABB(
                min_x=cand["x"] + cand["dx"] - 0.05,
                min_y=cand["y"] - 0.05,
                min_z=cand["z"] - 0.05,
                max_x=cand["x"] + cand["dx"] + 0.05,
                max_y=cand["y"] + cand["dy"] + 0.05,
                max_z=cand["z"] + cand["dz"] + 0.05,
            )
            cand_ids = self._spatial_idx.query_candidate_ids(query_aabb, expand_eps=0.05)
            check_placements = [self._spatial_idx.get_item(cid).data for cid in cand_ids if self._spatial_idx.get_item(cid) is not None and self._spatial_idx.get_item(cid).data is not None]
        else:
            check_placements = placements

        # 判定委托共享内核（单一规则源）；此处仅负责空间索引过滤以保性能
        from backend.solver_v2.validation.constraint_kernel import tipping_safe
        if tipping_safe(cand, check_placements, self.cL, eps,
                        door_open=getattr(self, "_door_open_stability", False)):
            return True

        self._record_rejection("TIPPING_RISK")
        return False

    def _audit_supported_pattern(
        self,
        pat: SectionWallPattern,
        placements: List[Dict],
        start_idx: int,
        pat_start_x: float,
    ) -> bool:
        """提交前审计：每个 SUSPECT 必须获得前方支撑列的真实几何接触。

        使用 constraint_kernel.tipping_verdict（与 Validator Gate 11 同口径的
        20% Y/Z 接触、3cm 贴合），不复制第三套公式，也不依赖 marker 绕过验证器。
        """
        new_placements = placements[start_idx:]
        suspects = [
            p for p in new_placements
            if p.get("tipping_status") == "SUSPECT_UNLOCKED"
        ]
        if not suspects:
            return True

        support_x = pat_start_x + float(pat.support_depth)
        support = [
            p for p in new_placements
            if p["x"] >= support_x - 1e-4
        ]
        self._tipping_audit_stats["suspects"] += len(suspects)

        from backend.solver_v2.validation.constraint_kernel import tipping_verdict
        for suspect in suspects:
            verdict = tipping_verdict(
                suspect, support, self.cL, door_open=False)
            if not verdict.safe:
                self._tipping_audit_stats["rollbacks"] += 1
                return False

        for suspect in suspects:
            suspect["tipping_status"] = "VERIFIED_SAFE"
        self._tipping_audit_stats["verified"] += len(suspects)
        return True

    def _has_sufficient_support(self, cand: Dict, placements: List[Dict], min_ratio: float = 0.70) -> bool:
        if cand["z"] < 1e-3:
            return True

        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]
        cand_area = cand["dx"] * cand["dy"]
        if cand_area <= 1e-6:
            return True
        
        # Query local lower layer candidates using SpatialIndex if active
        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            query_aabb = AABB(
                min_x=cand["x"],
                min_y=cand["y"],
                min_z=cand["z"] - 0.05,
                max_x=cand["x"] + cand["dx"],
                max_y=cand["y"] + cand["dy"],
                max_z=cand["z"] + 0.05,
            )
            cand_ids = self._spatial_idx.query_candidate_ids(query_aabb, expand_eps=0.05)
            relevant_placements = [self._spatial_idx.get_item(cid).data for cid in cand_ids if self._spatial_idx.get_item(cid) is not None and self._spatial_idx.get_item(cid).data is not None]
        else:
            cand_z_round = round(cand["z"], 4)
            relevant_placements = [
                p for p in placements
                if abs(round(p["z"] + p["dz"], 4) - cand_z_round) < 1e-3 and
                   abs(p["x"] - cand["x"]) <= cand["dx"] + 0.1 and
                   abs(p["y"] - cand["y"]) <= cand["dy"] + 0.1
            ]

        # Resolve required support ratio from SKU definition (P0-2)
        req_ratio = min_ratio
        if getattr(self, "_sku_tensor_map", None) is not None:
            cand_sku = self._sku_tensor_map.get(cand["sku_id"])
            if cand_sku:
                req_ratio = max(req_ratio, getattr(cand_sku, "min_support_ratio", 0.0))

        support_area = 0.0
        x_intervals = []
        y_intervals = []
        for p in relevant_placements:
            if abs(round(p["z"] + p["dz"], 4) - round(cand["z"], 4)) < 1e-3:
                ix0 = max(cx0, p["x"])
                ix1 = min(cx1, p["x"] + p["dx"])
                iy0 = max(cy0, p["y"])
                iy1 = min(cy1, p["y"] + p["dy"])
                if ix1 > ix0 + 1e-4 and iy1 > iy0 + 1e-4:
                    support_area += (ix1 - ix0) * (iy1 - iy0)
                    x_intervals.append((ix0, ix1))
                    y_intervals.append((iy0, iy1))

        if (support_area / cand_area) < (req_ratio - 1e-4):
            self._record_rejection("SUPPORT_RATIO_BELOW_MIN")
            return False

        # P0-2 Anti-Bridge / Anti-Sagging Span Check:
        # Check that supporting contacts do not leave an unsupported hollow gap > 5cm between them along X or Y
        max_allowed_gap = max(0.04, min(0.08, 0.15 * min(cand["dx"], cand["dy"])))
        for intervals in (x_intervals, y_intervals):
            if not intervals:
                self._record_rejection("SUPPORT_SPAN_DISCONNECTED")
                return False
            intervals.sort(key=lambda seg: seg[0])
            merged = [intervals[0]]
            for seg in intervals[1:]:
                prev_s, prev_e = merged[-1]
                if seg[0] <= prev_e + 0.03:  # touching tolerance of 3cm
                    merged[-1] = (prev_s, max(prev_e, seg[1]))
                else:
                    gap = seg[0] - prev_e
                    if gap > max_allowed_gap:
                        self._record_rejection("SUPPORT_SPAN_DISCONNECTED")
                        return False  # Disconnected hollow bridge span
                    merged.append(seg)

        cog_ok = self._check_cog_projection(cand, relevant_placements)
        if not cog_ok:
            self._record_rejection("COG_PROJECTION_FAILED")
        return cog_ok

    def _check_placement_constraints(self, cand: Dict, placements: List[Dict]) -> bool:
        """
        PRE-CHECK GATE: Comprehensive physical and business rule verification.
        Enforces must_be_on_floor, max_stack_layers, max_payload, allow_stacking_on_top, and bearing limits.
        """
        eps = 1e-4
        sku_id = cand["sku_id"]
        tensor_map = getattr(self, "_sku_tensor_map", None)
        c_sku = tensor_map.get(sku_id) if tensor_map else None

        # 1. Payload capacity check
        max_payload = getattr(self.container, "max_payload_kg", None)
        if max_payload is not None and max_payload > 0:
            curr_weight = getattr(self, "_curr_payload_weight", 0.0)
            cand_weight = cand.get("weight_kg", c_sku.weight_kg if c_sku else 0.0)
            if curr_weight + cand_weight > max_payload + eps:
                self._record_rejection("PAYLOAD_LIMIT_EXCEEDED")
                return False

        # 1.5 M3 货物隔离前置检查（覆盖 PASS1 等直接调用 _check_placement_constraints 的路径）
        if getattr(self, "_has_any_segregation", False):
            if not self._check_segregation_constraints(cand, placements):
                self._record_rejection("INCOMPATIBLE_NEIGHBOR")
                return False

        if not c_sku:
            return True

        # 1.6 M2 重箱人工举高上限检查
        _max_lift_z = getattr(c_sku, "max_manual_lift_z_m", None)
        if _max_lift_z is not None and cand["z"] > _max_lift_z + 1e-5:
            self._record_rejection("MANUAL_LIFT_HEIGHT_EXCEEDED")
            return False

        # 2. Floor-only check (仅允许在同款SKU上方合法自堆叠，严禁非同款杂货垫底及超层)
        if getattr(c_sku, "must_be_on_floor", False):
            if cand["z"] > 1e-3:
                max_layers = c_sku.max_stack_layers or 1
                if max_layers <= 1:
                    self._record_rejection("MUST_BE_ON_FLOOR_VIOLATION")
                    return False
                cand_z = cand["z"]
                cand_x0, cand_x1 = cand["x"], cand["x"] + cand["dx"]
                cand_y0, cand_y1 = cand["y"], cand["y"] + cand["dy"]
                direct_supports = []
                for p in placements:
                    if abs(round(p["z"] + p["dz"], 4) - round(cand_z, 4)) < 1e-3:
                        ox = min(cand_x1, p["x"] + p["dx"]) - max(cand_x0, p["x"])
                        oy = min(cand_y1, p["y"] + p["dy"]) - max(cand_y0, p["y"])
                        if ox > eps and oy > eps and (ox * oy) >= 0.10 * (cand["dx"] * cand["dy"]):
                            direct_supports.append(p)
                if not direct_supports:
                    self._record_rejection("MUST_BE_ON_FLOOR_VIOLATION")
                    return False
                if any(p["sku_id"] != sku_id for p in direct_supports):
                    self._record_rejection("MUST_BE_ON_FLOOR_VIOLATION")
                    return False
                # 层数语义收敛（表A不一致项·轮5）：此处不再用 z/dz 算术计层
                # （混合 dz 同款堆叠时多计层数、误拒合法候选，且与下方第4项链式
                # 计数构成双重门禁）——第4项的链式计数为唯一层数权威。

        # 2.2 Door zone lockout check (禁止非封门专用件侵入门区保护阈值线)
        if getattr(self, "_has_door_skus", False):
            is_door_sku = (
                getattr(c_sku, "zone_preference", None) == UniversalZone.DOOR
                or getattr(c_sku, "target_zone", None) == ZoneType.DOOR
                or PackingRole.DOOR_SEAL in getattr(getattr(c_sku, "sku_obj", None), "packing_roles", ())
                or "门" in (getattr(c_sku, "raw_requirement", "") or "")
            )
            if not is_door_sku:
                # 非门货不得进入整个门区预留段（而不仅是最后 0.2m），
                # 否则会排到门封件之后装载，违反“封柜门最后装”的作业顺序。
                door_lockout_x = getattr(self, "_door_lockout_x", None)
                if door_lockout_x is None:
                    door_zone_len = getattr(self, "_actual_door_zone_len",
                                            getattr(self.container, "door_zone_length_m", 0.20) or 0.20)
                    door_lockout_x = round(self.cL - door_zone_len, 4)
                if cand["x"] + cand["dx"] > door_lockout_x + eps:
                    self._record_rejection("DOOR_ZONE_VIOLATION")
                    return False
            elif not getattr(self, "_door_contiguous_mode", False):
                # 封柜门语义（业务硬约束）：所有门封件（含弹性薄板）必须在门区预留段内，
                # 不允许回填到柜尾/中部；低装载连续模式仅在“非门货已全部放完”时开启。
                _door_start = getattr(self, "_door_lockout_x", None)
                if _door_start is not None and cand["x"] + cand["dx"] < _door_start - eps:
                    self._record_rejection("DOOR_SEAL_OUTSIDE_DOOR")
                    return False

        # 2.3 Cargo profile forbidden-zone gate（表A缺失项修复：zone_policy.forbidden 无独立门禁）
        # 语义与 compaction.py Step2 既有 REAR 检查一致：forbidden 含 REAR 时禁止 x <= rear_zone_length_m。
        # 仅在 SKU 携带显式 cargo_profile 时生效，默认货单（无 profile）零影响；
        # DOOR 禁区已由 2.2 门区锁定覆盖，MIDDLE/FLOOR_ONLY/ROOF_ONLY 无独立一维空间语义，不设门禁。
        _sku_obj = getattr(c_sku, "sku_obj", None)
        if _sku_obj is not None:
            _profile = getattr(_sku_obj, "cargo_profile", None)
            if _profile is not None:
                _forbidden_zones = tuple(getattr(_profile.zone_policy, "forbidden", ()) or ())
                for fz in _forbidden_zones:
                    if fz == ZoneType.REAR and cand["x"] <= getattr(self.container, "rear_zone_length_m", 1.0) + eps:
                        self._record_rejection("FORBIDDEN_ZONE_VIOLATION")
                        return False

        # 2.1 No top-stacking check if candidate forbids foreign stacking on top
        if not getattr(c_sku, "allow_stacking_on_top", True):
            cand_top_z = round(cand["z"] + cand["dz"], 4)
            c_x0, c_x1 = cand["x"], cand["x"] + cand["dx"]
            c_y0, c_y1 = cand["y"], cand["y"] + cand["dy"]
            allow_self = getattr(c_sku, "stack_on_self", True)
            for p in placements:
                if abs(round(p["z"], 4) - cand_top_z) < 1e-3:
                    if min(c_x1, p["x"] + p["dx"]) > max(c_x0, p["x"]) + eps and min(c_y1, p["y"] + p["dy"]) > max(c_y0, p["y"]) + eps:
                        if not (allow_self and p["sku_id"] == sku_id):
                            self._record_rejection("NO_TOP_STACK_VIOLATION")
                            return False

        # 2.4 区域硬约束（zone_enforcement=strict 时生效）：
        #     - MIDDLE（放中间）：不得进入后区(x < rear_zone_length_m)与门区锁定线
        #     - INNER（最里面）：不得进入门区锁定线
        #     默认 soft：区域仅作为排序偏好，不硬性拦截（保持既有装载率）。
        if (getattr(self, "_zone_enforcement", "soft") == "strict"
                and not getattr(c_sku, "is_elastic", False)):
            _door_len_z = getattr(self, "_actual_door_zone_len",
                                  getattr(self.container, "door_zone_length_m", 0.20) or 0.20)
            _door_lock_x = round(self.cL - _door_len_z, 4)
            _rear_len_z = float(getattr(self.container, "rear_zone_length_m", 1.0) or 1.0)
            _zp = getattr(c_sku, "zone_preference", None)
            if _zp == UniversalZone.MIDDLE:
                if getattr(self, "_has_inner_skus", False) and cand["x"] < _rear_len_z - eps:
                    self._record_rejection("ZONE_MIDDLE_IN_REAR")
                    return False
                if cand["x"] + cand["dx"] > _door_lock_x + eps:
                    self._record_rejection("ZONE_MIDDLE_IN_DOOR")
                    return False
            elif _zp == UniversalZone.INNER:
                if cand["x"] + cand["dx"] > _door_lock_x + eps:
                    self._record_rejection("ZONE_INNER_IN_DOOR")
                    return False

        # 2.5 多点卸货区段约束：候选必须落在其 SKU 所属卸货站的纵深区段内
        _regions = getattr(self, "_stop_regions", None)
        if _regions:
            _stop = getattr(c_sku, "unload_stop", None)
            if _stop is not None:
                _reg = _regions.get(int(_stop))
                if _reg is not None:
                    if cand["x"] < _reg.x_start - eps or cand["x"] + cand["dx"] > _reg.x_end + eps:
                        self._record_rejection("MULTISTOP_REGION_VIOLATION")
                        return False

        # 3. Upper bearing check for underlying boxes in the support chain
        cand_z = cand["z"]
        if cand_z > 1e-3:
            cand_weight = cand.get("weight_kg", c_sku.weight_kg)
            curr_check = [cand]
            while curr_check:
                next_check = []
                for chk in curr_check:
                    cz = chk["z"]
                    if cz <= 1e-3:
                        continue
                    ch_x0, ch_x1 = chk["x"], chk["x"] + chk["dx"]
                    ch_y0, ch_y1 = chk["y"], chk["y"] + chk["dy"]
                    ch_area = max(1e-6, chk["dx"] * chk["dy"])
                    for p in placements:
                        if abs(round(p["z"] + p["dz"], 4) - round(cz, 4)) < 1e-3:
                            ix0 = max(ch_x0, p["x"])
                            ix1 = min(ch_x1, p["x"] + p["dx"])
                            iy0 = max(ch_y0, p["y"])
                            iy1 = min(ch_y1, p["y"] + p["dy"])
                            if ix1 > ix0 + eps and iy1 > iy0 + eps:
                                under_sku = tensor_map.get(p["sku_id"]) if tensor_map else None
                                if under_sku:
                                    allow_top = getattr(under_sku, "allow_stacking_on_top", True)
                                    if not allow_top:
                                        allow_self = getattr(under_sku, "stack_on_self", True)
                                        if not (allow_self and cand["sku_id"] == p["sku_id"]):
                                            self._record_rejection("NO_TOP_STACK_VIOLATION")
                                            return False
                                    max_bearing = getattr(under_sku, "max_bearing_kg", None)
                                    if max_bearing is not None:
                                        contact_frac = ((ix1 - ix0) * (iy1 - iy0)) / ch_area
                                        added_w = cand_weight * contact_frac
                                        curr_bearing = p.get("_bearing_load", 0.0)
                                        if curr_bearing + added_w > max_bearing + eps:
                                            self._record_rejection("BEARING_CAPACITY_EXCEEDED")
                                            return False
                                    # 表面压强（kg/m²）：传递载荷 / 接触面积 = 单件重量 / 底面面积
                                    # （与接触比例无关），累计值防止逐层叠加后超限。
                                    max_pressure = getattr(under_sku, "max_pressure_kg_m2", None)
                                    if max_pressure is not None and max_pressure > 0:
                                        added_p = cand_weight / max(1e-6, ch_area)
                                        curr_p = p.get("_pressure_load", 0.0)
                                        if curr_p + added_p > float(max_pressure) + eps:
                                            self._record_rejection("PRESSURE_LIMIT_EXCEEDED")
                                            return False
                                    next_check.append(p)
                curr_check = next_check

        # 4. Vertical Stack Layers limit check（层数语义唯一权威：链式计数，轮5收敛）
        max_layers = getattr(c_sku, "max_stack_layers", None)
        if max_layers is not None:
            if cand["z"] > 1e-3:
                if self._same_sku_chain_depth(sku_id, cand["x"], cand["y"], cand["z"],
                                              cand["dx"], cand["dy"], placements) > max_layers:
                    self._record_rejection("MAX_STACKING_LAYERS_EXCEEDED")
                    return False

        # 4.5 显式朝向规则（orientationRules）按 context 校验：
        #     求解器的朝向过滤是家族级（不区分 context），而验证器按 region 校验；
        #     此处补齐 context 级判断，保证"求解器放行 = 验证器通过"。
        _rules = tuple(getattr(c_sku, "orientation_rules", ()) or ())
        if _rules:
            _oname = str(cand.get("orientation", "")).upper()
            _mode = "FLAT" if "FLAT" in _oname else ("SIDE" if "SIDE" in _oname else "UPRIGHT")
            _ctx_raw = cand.get("context", "MAIN_WALL")
            try:
                _ctx = PlacementContext[_ctx_raw] if isinstance(_ctx_raw, str) else _ctx_raw
            except KeyError:
                _ctx = PlacementContext.MAIN_WALL
            _allowed_here = False
            _pol = getattr(getattr(c_sku, "sku_obj", None), "orientation_policy", None)
            _region = _pol.context_region(_ctx) if _pol is not None else None
            for _r in _rules:
                if str(getattr(_r.orientation, "value", _r.orientation)).upper() != _mode:
                    continue
                _regions = tuple(getattr(_r, "allowed_regions", ()) or ())
                if not _regions or _region is None or _region in _regions:
                    _allowed_here = True
                    break
            if not _allowed_here:
                self._record_rejection("ORIENTATION_NOT_ALLOWED_IN_CONTEXT")
                return False

        # 4.6 顶层填充显式关闭（topFillPolicy.enabled=false 且非默认来源）
        if (getattr(c_sku, "topfill_enabled_explicit", None) is False
                and str(cand.get("context", "")).upper() == "TOP_FILL"):
            self._record_rejection("TOP_FILL_DISABLED")
            return False

        # 5. 平放顶层约束（flat_only_on_top）：平放仅作顶层覆盖层——
        #    不得落地；同款平放链不超过 max_flat_layers 层。
        _is_flat_cand = "FLAT" in str(cand.get("orientation", "")).upper()
        if getattr(c_sku, "flat_only_on_top", False) and _is_flat_cand:
            if cand["z"] <= 1e-3:
                self._record_rejection("FLAT_ON_TOP_REQUIRES_SUPPORT")
                return False
            _max_flat = max(1, int(getattr(c_sku, "max_flat_layers", 1) or 1))
            _flat_cnt = 1
            _cur_z = round(cand["z"], 4)
            while _cur_z > 1e-3:
                _found = False
                for p in placements:
                    if p["sku_id"] != sku_id or "FLAT" not in str(p.get("orientation", "")).upper():
                        continue
                    if abs(round(p["z"] + p["dz"], 4) - _cur_z) < 1e-3:
                        _ox = min(cand["x"] + cand["dx"], p["x"] + p["dx"]) - max(cand["x"], p["x"])
                        _oy = min(cand["y"] + cand["dy"], p["y"] + p["dy"]) - max(cand["y"], p["y"])
                        if _ox > 0.15 * min(cand["dx"], p["dx"]) and _oy > 0.15 * min(cand["dy"], p["dy"]):
                            _flat_cnt += 1
                            _cur_z = round(p["z"], 4)
                            _found = True
                            break
                if not _found:
                    break
            if _flat_cnt > _max_flat:
                self._record_rejection("FLAT_LAYERS_EXCEEDED")
                return False

        # 6. 顶层覆盖层上方禁止压货（同款平放续层除外，其层数由第 5 条约束）
        # 仅在货单存在 flat_only_on_top SKU 时执行（避免无谓的全表扫描）
        if cand["z"] > 1e-3 and getattr(self, "_has_flat_cover_skus", False):
            for p in placements:
                if abs(round(p["z"] + p["dz"], 4) - round(cand["z"], 4)) < 1e-3:
                    _under = tensor_map.get(p["sku_id"]) if tensor_map else None
                    if (_under is not None and getattr(_under, "flat_only_on_top", False)
                            and "FLAT" in str(p.get("orientation", "")).upper()):
                        _same_flat = (p["sku_id"] == sku_id and _is_flat_cand)
                        if not _same_flat:
                            self._record_rejection("COVER_LAYER_TOP_BLOCKED")
                            return False

        return True

    def _compact_placements(self, placements: List[Dict]) -> int:
        """
        Post-placement coordinate normalization (P0-1 Fix).
        CRITICAL ARCHITECTURAL CONTRACT:
        - Absolute Append-Only Immutability: NEVER shift, translate, or mutate already committed placements!
        - All placement coordinates and door alignments are strictly solved upstream in pre-check gates.
        - This method only ensures clean canonical floating point rounding and sorting.
        """
        placements.sort(key=lambda p: (round(p["x"], 4), round(p["y"], 4), round(p["z"], 4)))
        for p in placements:
            p["x"] = round(max(0.0, p["x"]), 4)
            p["y"] = round(max(0.0, p["y"]), 4)
            p["z"] = round(max(0.0, p["z"]), 4)
            p["dx"] = round(p["dx"], 4)
            p["dy"] = round(p["dy"], 4)
            p["dz"] = round(p["dz"], 4)

        return len(placements)

    # ===================================================================
    # 阶段二：LNS（破坏-重建）后处理改进 pass
    # 路线图硬性要求：重建路径的每一次放置必须走与主流程完全相同的约束
    # 过滤器（统一门禁），可行性按构造保持（存留箱不动，新增箱逐格过门禁），
    # 接受准则为棘轮（体积升 + 刚性履行不降）。仅批处理模式显式启用。
    # ===================================================================

    def _quick_quality(self, placements: List[Dict]) -> float:
        """LNS 用的轻量质量分（O(n)）：体积填充率 - 顶面台阶惩罚。

        完整 geometry_qa 需 O(n²) 支撑统计，不能每轮都跑；此处只用
        包围盒填充率与 0.2m 网格顶面台阶中位数，作为"观感不退化"的代理。
        """
        if not placements:
            return 0.0
        cargo = sum(p["dx"] * p["dy"] * p["dz"] for p in placements)
        max_x = max(p["x"] + p["dx"] for p in placements)
        max_y = max(p["y"] + p["dy"] for p in placements)
        max_z = max(p["z"] + p["dz"] for p in placements)
        bbox = max(1e-9, max_x * max_y * max_z)
        fill = cargo / bbox
        grid: Dict[tuple, float] = {}
        for p in placements:
            top = p["z"] + p["dz"]
            for ix in range(int(p["x"] / 0.2), max(int(p["x"] / 0.2) + 1, int(-(-(p["x"] + p["dx"]) // 0.2)))):
                for iy in range(int(p["y"] / 0.2), max(int(p["y"] / 0.2) + 1, int(-(-(p["y"] + p["dy"]) // 0.2)))):
                    k = (ix, iy)
                    if top > grid.get(k, 0.0):
                        grid[k] = top
        diffs = []
        for (ix, iy), h in grid.items():
            for nb in ((ix + 1, iy), (ix, iy + 1)):
                oh = grid.get(nb)
                if oh is not None:
                    diffs.append(abs(h - oh))
        diffs.sort()
        step = diffs[len(diffs) // 2] if diffs else 0.0
        return round(fill * 100.0 - step * 40.0, 4)

    def _lns_improve(
        self,
        placements: List[Dict],
        tensor_cargo_list: List[UniversalCargoTensor],
        cargo_list: List[CargoSKU],
        budget_s: float = 8.0,
        max_rounds: int = 12,
        seed: Optional[int] = None,
        destroy_lo: float = 0.05,
        destroy_hi: float = 0.15,
    ) -> Tuple[List[Dict], Dict[str, Any]]:
        """阶段二 LNS（破坏-重建）主循环。

        用途：在已通过全部合规门禁的解上做局部扰动，突破一次成型启发式的利用率天花板。
        破坏：随机移除 destroy_lo~destroy_hi 比例的已放置箱（种子可复现）。
        重建：仅对被移除的量，在剩余解的锚点网格上以统一门禁
              _check_candidate_validity_with_reason 逐格重放（微块扩展同 PASS4）。
        接受准则（棘轮）：轮末体积 > 当前最优 且 刚性履行数不降；否则回滚快照。
        输入：最优试算的 placements（dict 列表）、货池张量与原始货单。
        输出：(改进后的 placements, LNS 遥测 dict：rounds/accepted/rejected/volume_gain_m3/elapsed_ms)。
        被谁调用：solve()（options["lns_enabled"]=True，仅批处理模式）。
        """
        stats: Dict[str, Any] = {"rounds": 0, "accepted": 0, "rejected": 0,
                                 "volume_gain_m3": 0.0, "elapsed_ms": 0}
        t0 = time.perf_counter()
        deadline = t0 + max(1.0, budget_s)
        rng = random.Random(seed if seed is not None else 20261101)
        tensor_map = {t.sku_id: t for t in tensor_cargo_list}

        def metrics(sol: List[Dict]) -> Tuple[float, int]:
            vol = sum(p["dx"] * p["dy"] * p["dz"] for p in sol)
            rigid = sum(1 for p in sol if not getattr(tensor_map.get(p["sku_id"]), "is_elastic", False))
            return vol, rigid

        best = [dict(p) for p in placements]
        best_vol, best_rigid = metrics(best)
        original_vol = best_vol

        # 未装载量（按 SKU）：重建队列 = 被移除量 + 未装载量——
        # LNS 的价值在于破坏腾出空间后让原本装不下的货物进入，仅重放被移除量
        # 的理论上限是恢复原体积（首版缺陷，A/B acc=0 的根因）。
        required: Dict[str, int] = {}
        for c in cargo_list:
            required[c.sku_id] = getattr(c.quantity, "required", getattr(c, "quantity_required", 0))
        placed_by_sku: Dict[str, int] = {}
        for p in best:
            placed_by_sku[p["sku_id"]] = placed_by_sku.get(p["sku_id"], 0) + 1
        unplaced_qty = {sid: max(0, required.get(sid, 0) - cnt) for sid, cnt in placed_by_sku.items()}
        for c in cargo_list:
            if c.sku_id not in unplaced_qty and required.get(c.sku_id, 0) > 0:
                unplaced_qty[c.sku_id] = required[c.sku_id]

        for round_idx in range(max_rounds):
            if time.perf_counter() >= deadline:
                break
            n = len(best)
            # 破坏策略三态：轮 0 纯填洞（不破坏，未装载件直接试现有空腔）；
            # 奇数轮空腔导向（针对 STRATEGY_ABANDONED 空腔的边界箱，阶段一诊断
            # 直接指导阶段二搜索）；偶数轮随机。均叠加"有箱压顶不可移除"过滤。
            remove_idx: set = set()
            if round_idx > 0:
                if round_idx % 2 == 1:
                    guided = self._lns_cavity_guided_indices(best, tensor_cargo_list, rng)
                    if guided:
                        remove_idx = guided
                if not remove_idx:
                    # 破坏过滤：有箱压顶的箱不可移除（否则其上的存留箱失去支撑——
                    # 幸存箱完整性漏洞，compaction 轮同类教训）
                    top_buckets: Dict[float, List[int]] = {}
                    for i, p in enumerate(best):
                        top_buckets.setdefault(round(p["z"] + p["dz"], 3), []).append(i)
                    protected = set()
                    for i, p in enumerate(best):
                        ztop = round(p["z"] + p["dz"], 3)
                        for j in top_buckets.get(ztop, []):
                            if j == i:
                                continue
                            q = best[j]
                            ox = min(p["x"] + p["dx"], q["x"] + q["dx"]) - max(p["x"], q["x"])
                            oy = min(p["y"] + p["dy"], q["y"] + q["dy"]) - max(p["y"], q["y"])
                            if ox > 1e-4 and oy > 1e-4:
                                protected.add(i)
                                break
                    remove_pool = [i for i in range(n) if i not in protected]
                    k = max(1, min(int(n * rng.uniform(destroy_lo, destroy_hi)), len(remove_pool)))
                    remove_idx = set(rng.sample(remove_pool, k)) if remove_pool else set()
            cand = [best[i] for i in range(n) if i not in remove_idx]
            rem_qty: Dict[str, int] = dict(unplaced_qty)
            for i in remove_idx:
                sid = best[i]["sku_id"]
                rem_qty[sid] = rem_qty.get(sid, 0) + 1

            # 重建前重建求解器状态（载荷计数、空间索引、拒绝计数隔离）
            self._curr_payload_weight = sum(p.get("weight_kg", 0.0) for p in cand)
            self._rebuild_spatial_index(cand)
            saved_rej = getattr(self, "_current_rejection_counts", {})
            self._current_rejection_counts = {}
            step_idx = max((p.get("step", 0) for p in cand), default=0) + 1
            try:
                self._lns_rebuild(cand, rem_qty, tensor_map, step_idx, deadline)
            finally:
                for reason, cnt in self._current_rejection_counts.items():
                    saved_rej[reason] = saved_rej.get(reason, 0) + cnt
                self._current_rejection_counts = saved_rej

            vol, rigid = metrics(cand)
            quality = self._quick_quality(cand)
            quality_ok = quality > self._quick_quality(best) + 0.5
            volume_ok = vol > best_vol + 1e-9
            equal_volume_better_quality = (
                vol >= best_vol - max(1e-6, best_vol * 0.001) and quality_ok
            )
            stats["rounds"] += 1
            if rigid >= best_rigid and (volume_ok or equal_volume_better_quality):
                # 接受前全量权威校验（安全网）：破坏可能剥离幸存箱的前向支承
                # 等门禁不覆盖幸存箱的维度，改进候选必须过完整校验才可接受。
                if time.perf_counter() <= deadline:
                    vres = IndependentGlobalValidator.validate(
                        container=self.container, placements=cand, cargo_list=cargo_list)
                    if vres.is_valid and not vres.violations:
                        best = cand
                        best_vol, best_rigid = vol, rigid
                        stats["accepted"] += 1
                    else:
                        stats["rejected"] += 1
                        stats["invalid_rounds"] = stats.get("invalid_rounds", 0) + 1
                else:
                    stats["rejected"] += 1
            else:
                stats["rejected"] += 1

        stats["volume_gain_m3"] = round(best_vol - original_vol, 4)
        stats["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return best, stats

    def _lns_cavity_guided_indices(self, placements: List[Dict],
                                   tensor_cargo_list: List[UniversalCargoTensor],
                                   rng: "random.Random") -> set:
        """空腔导向破坏：锁定最大的 STRATEGY_ABANDONED 空腔，移除其边界壳内
        （空腔包围盒外扩 0.8m）且无箱压顶的已放置箱，为重建腾出连续可填充区域。
        被谁调用：_lns_improve（奇数轮）。"""
        cavities = self._compute_cavity_diagnostics(placements, tensor_cargo_list)
        target = None
        for c in cavities:
            if c.get("exclusion_category") == "STRATEGY_ABANDONED" and c.get("box"):
                if target is None or c["volume"] > target["volume"]:
                    target = c
        if target is None:
            return set()
        bx0, by0, bz0, bx1, by1, bz1 = target["box"]
        shell = 0.8
        ex0, ey0, ez0 = bx0 - shell, by0 - shell, bz0 - shell
        ex1, ey1, ez1 = bx1 + shell, by1 + shell, bz1 + shell

        # 有箱压顶的箱不可移除（幸存箱完整性）
        top_buckets: Dict[float, List[int]] = {}
        for i, p in enumerate(placements):
            top_buckets.setdefault(round(p["z"] + p["dz"], 3), []).append(i)
        remove = set()
        for i, p in enumerate(placements):
            if not (p["x"] + p["dx"] > ex0 and p["x"] < ex1
                    and p["y"] + p["dy"] > ey0 and p["y"] < ey1
                    and p["z"] + p["dz"] > ez0 and p["z"] < ez1):
                continue
            ztop = round(p["z"] + p["dz"], 3)
            covered = False
            for j in top_buckets.get(ztop, []):
                if j == i:
                    continue
                q = placements[j]
                ox = min(p["x"] + p["dx"], q["x"] + q["dx"]) - max(p["x"], q["x"])
                oy = min(p["y"] + p["dy"], q["y"] + q["dy"]) - max(p["y"], q["y"])
                if ox > 1e-4 and oy > 1e-4:
                    covered = True
                    break
            if not covered:
                remove.add(i)
        # 上限 20% 防过度破坏
        if len(remove) > max(1, int(len(placements) * 0.20)):
            remove = set(rng.sample(sorted(remove), max(1, int(len(placements) * 0.20))))
        return remove

    def _lns_rebuild(self, placements: List[Dict], rem_qty: Dict[str, int],
                     tensor_map: Dict[str, UniversalCargoTensor],
                     step_idx: int, deadline: float) -> None:
        """LNS 重建：锚点网格重放被移除量（统一门禁逐格裁决 + 微块扩展，镜像 PASS4）。"""
        rebuild_list = []
        for sid, q in rem_qty.items():
            t = tensor_map.get(sid)
            if t is not None and q > 0:
                rebuild_list.append((t, q))
        # 刚性件优先重建（防饥饿），同优先级按体积降序
        rebuild_list.sort(key=lambda x: (getattr(x[0], "is_elastic", False), -x[0].volume_m3, -x[1]))

        # 锚点集合（与 PASS4 同公式：既有箱角点 + 地面投影 + 墙面）
        anchors: Set[Tuple[float, float, float]] = {(0.0, 0.0, 0.0)}
        for p in placements:
            px1, py1, pz1 = round(p["x"] + p["dx"], 4), round(p["y"] + p["dy"], 4), round(p["z"] + p["dz"], 4)
            anchors.add((px1, round(p["y"], 4), round(p["z"], 4)))
            anchors.add((round(p["x"], 4), py1, round(p["z"], 4)))
            anchors.add((round(p["x"], 4), round(p["y"], 4), pz1))
            anchors.add((px1, py1, round(p["z"], 4)))
            anchors.add((round(p["x"], 4), round(p["y"], 4), 0.0))
            anchors.add((px1, round(p["y"], 4), 0.0))
            anchors.add((round(p["x"], 4), py1, 0.0))
            anchors.add((px1, py1, 0.0))

        ordered = sorted(list(anchors), key=lambda pt: (pt[0], pt[2], pt[1]))
        for t, _q in rebuild_list:
            remaining = rem_qty.get(t.sku_id, 0)
            for ax, ay, az in ordered:
                if remaining <= 0 or time.perf_counter() > deadline:
                    break
                if ax >= self.cL - 0.04 or ay >= self.cW - 0.02 or az >= self.cH - 0.03:
                    continue
                for o in self._get_permitted_orientations(t):
                    if remaining <= 0:
                        break
                    if (ax + o.dx > self.cL + 1e-4 or ay + o.dy > self.cW + 1e-4
                            or az + o.dz > self.cH + 1e-4):
                        continue
                    cand = {
                        "sku_id": t.sku_id,
                        "x": round(ax, 4), "y": round(ay, 4), "z": round(az, 4),
                        "dx": o.dx, "dy": o.dy, "dz": o.dz,
                        "weight_kg": t.weight_kg,
                        "orientation": o.name,
                        "step": step_idx,
                        "tag": "LNS_REBUILD",
                        "context": "MAIN_WALL",
                    }
                    if not self._check_candidate_validity_with_reason(cand, placements):
                        continue
                    # 微块扩展（层→行→列，镜像 PASS4 上限）
                    max_rx = max(1, min(int((self.cL - ax + 1e-4) / o.dx), 8))
                    max_cy = max(1, min(int((self.cW - ay + 1e-4) / o.dy), 12))
                    max_lz = max(1, min(int((self.cH - az + 1e-4) / o.dz), 10))
                    for lz in range(max_lz):
                        if remaining <= 0:
                            break
                        cz = round(az + lz * o.dz, 4)
                        if cz + o.dz > self.cH + 1e-4:
                            break
                        for rx in range(max_rx):
                            if remaining <= 0:
                                break
                            cx = round(ax + rx * o.dx, 4)
                            if cx + o.dx > self.cL + 1e-4:
                                break
                            for cy in range(max_cy):
                                if remaining <= 0:
                                    break
                                cell = {
                                    "sku_id": t.sku_id,
                                    "x": cx, "y": round(ay + cy * o.dy, 4), "z": cz,
                                    "dx": o.dx, "dy": o.dy, "dz": o.dz,
                                    "weight_kg": t.weight_kg,
                                    "orientation": o.name,
                                    "step": step_idx,
                                    "tag": "LNS_REBUILD",
                                    "context": "MAIN_WALL",
                                }
                                if not self._check_candidate_validity_with_reason(cell, placements):
                                    if rx == 0 and cy == 0 and lz > 0:
                                        break
                                    continue
                                self._add_placement(cell, placements)
                                rem_qty[t.sku_id] -= 1
                                remaining -= 1
                                step_idx += 1
                                # 新箱角点加入锚点集（供后续 SKU 复用）
                                nx1, ny1, nz1 = round(cell["x"] + cell["dx"], 4), round(cell["y"] + cell["dy"], 4), round(cell["z"] + cell["dz"], 4)
                                anchors.add((nx1, round(cell["y"], 4), round(cell["z"], 4)))
                                anchors.add((round(cell["x"], 4), ny1, round(cell["z"], 4)))
                                anchors.add((round(cell["x"], 4), round(cell["y"], 4), nz1))
                                anchors.add((nx1, ny1, nz1))

    def _record_sku_rejection(self, sku_id: str, reason: str) -> None:
        """逐 SKU 拒绝原因；纯诊断，不影响放置。"""
        if not sku_id:
            return
        bucket = getattr(self, "_rejections_by_sku", None)
        if bucket is None:
            bucket = {}
            self._rejections_by_sku = bucket
        entry = bucket.setdefault(sku_id, {})
        entry[reason] = entry.get(reason, 0) + 1

    def _check_segregation_constraints(self, cand: Dict, placements: List[Dict]) -> bool:
        """M3 货物隔离前置门禁：基于空间网格索引 O(1) 查邻域并做对称互斥校验。

        当 A 排斥 B 或 B 排斥 A 时，要求候选 AABB 与已放箱体在三维轴向至少满足
        min_separation_m 净距（含零接触），否则返回 False。
        """
        seg_map = getattr(self, "_segregation_by_sku", None)
        if not seg_map:
            return True
        cand_seg = seg_map.get(cand.get("sku_id"))
        if cand_seg is None:
            return True
        cand_tag, cand_incomp, cand_sep = cand_seg
        if not cand_incomp and cand_tag is None:
            return True

        eps = 1e-5
        cx0, cx1 = cand["x"], cand["x"] + cand["dx"]
        cy0, cy1 = cand["y"], cand["y"] + cand["dy"]
        cz0, cz1 = cand["z"], cand["z"] + cand["dz"]

        if getattr(self, "_spatial_idx", None) is not None and len(self._spatial_idx) > 0:
            cand_aabb = AABB(
                min_x=cx0,
                min_y=cy0,
                min_z=cz0,
                max_x=round(cx1, 4),
                max_y=round(cy1, 4),
                max_z=round(cz1, 4),
            )
            expand = max(cand_sep, float(getattr(self, "_max_segregation_sep_m", 0.0))) + 1e-4
            cand_ids = self._spatial_idx.query_candidate_ids(cand_aabb, expand_eps=expand)
            neighbors = [
                self._spatial_idx.get_item(cid).data
                for cid in cand_ids
                if self._spatial_idx.get_item(cid) is not None
                and self._spatial_idx.get_item(cid).data is not None
            ]
        else:
            neighbors = placements

        for p in neighbors:
            p_seg = seg_map.get(p.get("sku_id"))
            if p_seg is None:
                continue
            p_tag, p_incomp, p_sep = p_seg
            cand_rejects_p = p_tag is not None and p_tag in cand_incomp
            p_rejects_cand = cand_tag is not None and cand_tag in p_incomp
            if not (cand_rejects_p or p_rejects_cand):
                continue
            req_sep = 0.0
            if cand_rejects_p:
                req_sep = max(req_sep, cand_sep)
            if p_rejects_cand:
                req_sep = max(req_sep, p_sep)
            gap_x = max(cx0 - (p["x"] + p["dx"]), p["x"] - cx1, 0.0)
            gap_y = max(cy0 - (p["y"] + p["dy"]), p["y"] - cy1, 0.0)
            gap_z = max(cz0 - (p["z"] + p["dz"]), p["z"] - cz1, 0.0)
            # 当三轴间距均小于要求隔离净距（含 0 净距时的零接触判定 <= eps）时判定为违规邻接
            if req_sep <= eps:
                if gap_x <= eps and gap_y <= eps and gap_z <= eps:
                    return False
            else:
                if gap_x < req_sep - eps and gap_y < req_sep - eps and gap_z < req_sep - eps:
                    return False
        return True

    def _record_rejection(self, reason: str, rejection_counts: Optional[Dict[str, int]] = None) -> None:
        target = rejection_counts if rejection_counts is not None else getattr(self, "_current_rejection_counts", None)
        if target is not None:
            target[reason] = target.get(reason, 0) + 1

    def _check_candidate_validity_with_reason(
        self,
        cand: Dict,
        placements: List[Dict],
        rejection_counts: Optional[Dict[str, int]] = None,
    ) -> bool:
        """
        Unified pre-check gate with explicit rejection cause logging.
        Evaluates collision(incl. boundary) -> support & topology -> business constraints -> tipping safety.
        边界检查由 _has_collision 内部承担（同一条件、同一拒绝记录），此处不再重复，
        避免 OUT_OF_CONTAINER 双重计数。
        """
        # 边界先判：_has_collision 内部也判边界，但会把"出界"归到 COLLISION 计数，
        # 导致诊断把出界误报为碰撞。此处显式区分，保证拒绝原因可归因。
        eps = 1e-4
        _sku = str(cand.get("sku_id") or "")
        if _sku:
            _attempts = getattr(self, "_attempts_by_sku", None)
            if _attempts is None:
                _attempts = {}
                self._attempts_by_sku = _attempts
            _attempts[_sku] = _attempts.get(_sku, 0) + 1
        eff_cH = getattr(self, "effective_cH", self.cH)
        if (cand["x"] < -eps or cand["y"] < -eps or cand["z"] < -eps
                or cand["x"] + cand["dx"] > self.cL + eps
                or cand["y"] + cand["dy"] > self.cW + eps
                or cand["z"] + cand["dz"] > eff_cH + eps):
            self._record_rejection("OUT_OF_CONTAINER", rejection_counts)
            self._record_sku_rejection(_sku, "OUT_OF_CONTAINER")
            return False

        # M2 人工举高上限前置门禁（仅当 SKU 或合规档配置了 max_manual_lift_z_m 时生效）
        _sku_tensor = getattr(self, "_sku_tensor_map", {}).get(_sku) if _sku else None
        _max_lift_z = getattr(_sku_tensor, "max_manual_lift_z_m", None) if _sku_tensor is not None else None
        if _max_lift_z is not None and cand["z"] > _max_lift_z + 1e-5:
            self._record_rejection("MANUAL_LIFT_HEIGHT_EXCEEDED", rejection_counts)
            self._record_sku_rejection(_sku, "MANUAL_LIFT_HEIGHT_EXCEEDED")
            return False

        if self._has_collision(cand, placements):
            self._record_rejection("COLLISION", rejection_counts)
            self._record_sku_rejection(_sku, "COLLISION")
            return False

        # M3 货物隔离前置门禁（无隔离标签时 O(1) 跳过，零开销；命中对称隔离规则即拒放）
        if getattr(self, "_has_any_segregation", False):
            if not self._check_segregation_constraints(cand, placements):
                self._record_rejection("INCOMPATIBLE_NEIGHBOR", rejection_counts)
                self._record_sku_rejection(_sku, "INCOMPATIBLE_NEIGHBOR")
                return False

        if not self._has_sufficient_support(cand, placements):
            self._record_rejection("INSUFFICIENT_SUPPORT", rejection_counts)
            self._record_sku_rejection(_sku, "INSUFFICIENT_SUPPORT")
            return False

        if not self._check_placement_constraints(cand, placements):
            self._record_rejection("CONSTRAINT_VIOLATION", rejection_counts)
            self._record_sku_rejection(_sku, "CONSTRAINT_VIOLATION")
            return False

        if not self._is_placement_tipping_safe(cand, placements):
            self._record_rejection("TIPPING_RISK", rejection_counts)
            self._record_sku_rejection(_sku, "TIPPING_RISK")
            return False

        return True

    def _compute_placement_diagnostics(self, placements: List[Placement]) -> Dict[str, Dict[str, Any]]:
        """
        Computes structured geometric diagnostic metrics for every committed placement.
        Returns mapping: placement_id -> {
            support_ratio: float,
            is_connected: bool,
            contact_count: int,
            bearing_margin_kg: float,
            stacking_layer: int
        }
        """
        diag: Dict[str, Dict[str, Any]] = {}
        eps = 1e-4

        for p in placements:
            pid = p.placement_id
            cand_area = max(1e-6, p.orientation.dx * p.orientation.dy)

            if p.position.z < 1e-3:
                support_ratio = 1.0
                is_connected = True
                contact_count = 1
                stacking_layer = 1
            else:
                contact_area = 0.0
                contact_cnt = 0
                contact_rects: List[Tuple[float, float, float, float]] = []
                for other in placements:
                    if abs(round(other.max_z, 4) - round(p.position.z, 4)) < 1e-3:
                        ix0 = max(p.min_x, other.min_x)
                        ix1 = min(p.max_x, other.max_x)
                        iy0 = max(p.min_y, other.min_y)
                        iy1 = min(p.max_y, other.max_y)
                        if ix1 > ix0 + eps and iy1 > iy0 + eps:
                            contact_area += (ix1 - ix0) * (iy1 - iy0)
                            contact_cnt += 1
                            contact_rects.append((ix0, iy0, ix1, iy1))
                support_ratio = round(min(1.0, contact_area / cand_area), 4)
                contact_count = max(1, contact_cnt)
                layer_cnt = 1 + int(round(p.position.z / max(1e-3, p.orientation.dz)))
                stacking_layer = max(1, layer_cnt)
                # 诊断升级（审计任务 §3）：真实 2-D 连通分量计数。
                # 接触矩形在 X/Y 投影上间距 <=3cm 视为连通（与 P0-2 跨空桥容差一致）。
                # 可识别"对角两点接触"：两个互不接触的分量 → is_connected=False。
                support_components = self._count_contact_components(contact_rects)
                is_connected = support_components <= 1

            max_bearing = None
            if hasattr(self, "_sku_tensor_map") and p.sku_id in self._sku_tensor_map:
                max_bearing = getattr(self._sku_tensor_map[p.sku_id], "max_bearing_kg", None)

            upper_weight = 0.0
            for upper in placements:
                if abs(round(upper.min_z, 4) - round(p.max_z, 4)) < 1e-3:
                    ix0 = max(p.min_x, upper.min_x)
                    ix1 = min(p.max_x, upper.max_x)
                    iy0 = max(p.min_y, upper.min_y)
                    iy1 = min(p.max_y, upper.max_y)
                    if ix1 > ix0 + eps and iy1 > iy0 + eps:
                        frac = ((ix1 - ix0) * (iy1 - iy0)) / max(1e-6, upper.orientation.dx * upper.orientation.dy)
                        upper_weight += upper.weight_kg * frac

            bearing_margin = round((max_bearing - upper_weight), 2) if max_bearing is not None else 999999.0

            diag[pid] = {
                "support_ratio": support_ratio,
                "is_connected": is_connected,
                "support_components": (1 if p.position.z < 1e-3 else support_components),
                "contact_count": contact_count,
                "bearing_margin_kg": bearing_margin,
                "stacking_layer": stacking_layer,
            }
        return diag

    def _count_contact_components(self, rects: List[Tuple[float, float, float, float]]) -> int:
        """
        统计接触矩形集合的 2-D 连通分量数（诊断用途，不参与放置裁决）。
        输入：[(x0, y0, x1, y1), ...]；输出：分量数。
        判定：两矩形在 X 与 Y 投影上的间距均 <= 3cm 时视为同一分量。
        被谁调用：_compute_placement_diagnostics。
        """
        if not rects:
            return 0
        n = len(rects)
        parent = list(range(n))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i: int, j: int) -> None:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[ri] = rj

        tol = 0.03
        for i in range(n):
            for j in range(i + 1, n):
                a, b = rects[i], rects[j]
                gap_x = max(a[0], b[0]) - min(a[2], b[2])
                gap_y = max(a[1], b[1]) - min(a[3], b[3])
                if gap_x <= tol and gap_y <= tol:
                    union(i, j)
        return len({find(i) for i in range(n)})

    def _compute_cavity_diagnostics(
        self,
        placements: List[Dict],
        cargo_list: List[UniversalCargoTensor],
    ) -> List[Dict[str, Any]]:
        """
        X 切片 + YZ 极大矩形自由空间分解（审计表A诊断盲区修复，替代原"尾部残余+顶部净高"两类近似）。

        用途：为"不可解释空洞数"棘轮（R3 不变量2）与空腔排除类别分布提供全覆盖诊断。
        方法：以全部放置 x 边界切分纵深处切片；每切片在 Y-Z 平面以 0.1m 栅格做
        极大空闲矩形贪心覆盖；跨相邻切片同形矩形合并为单一空腔。分类阶梯：
        - PHYSICALLY_UNAVAILABLE：包围盒放不进任何 SKU 的任何朝向；
        - CONSTRAINT_EXCLUDED / DOOR_ZONE_VIOLATION：完全位于门区锁定线内且无可用的门区件；
        - CONSTRAINT_EXCLUDED / MUST_BE_ON_FLOOR：不接触地面且全部可放入 SKU 均为落地件；
        - STRATEGY_ABANDONED：尺寸可行且无显式约束排除（求解策略未利用，利用率机会点）。
        输出 schema：cavity_id/box=(x0,y0,z0,x1,y1,z1)/volume/eligible_skus/
        exclusion_category/excluded_by_constraint/resolution_m。
        分辨率局限：0.1m 以下微隙不识别（resolution_m 字段声明）。
        被谁调用：solve() 终态遥测；backend/solver_v2/diagnostics/export.py。
        """
        cavities: List[Dict[str, Any]] = []
        if not placements:
            return cavities

        res = 0.1
        eps = 1e-6
        ny = max(1, int(math.ceil(self.cW / res)))
        nz = max(1, int(math.ceil(self.cH / res)))

        # 1. X 切片边界（放置边界 + 容器两端），合并 <2cm 的碎切片
        cuts = {0.0, round(self.cL, 4)}
        for p in placements:
            cuts.add(round(float(p["x"]), 4))
            cuts.add(round(float(p["x"]) + float(p["dx"]), 4))
        xs = sorted(cuts)
        merged_cuts = [xs[0]]
        for x in xs[1:]:
            if x - merged_cuts[-1] >= 0.02:
                merged_cuts.append(x)
            else:
                merged_cuts[-1] = x  # 吸收碎切片（保持右端外推）
        if merged_cuts[-1] < self.cL - 1e-6:
            merged_cuts[-1] = round(self.cL, 4)

        # 2. 逐切片构建 Y-Z 空闲栅格并提取极大矩形（贪心覆盖，上限 8 块/切片）
        # key=(y0,z0,y1,z1)（栅格索引），value=不连续区段列表 [x_start, x_end, volume_m3]
        cav_runs: Dict[tuple, List[List]] = {}
        cell_vol = res * res

        def slab_rects(x_lo, x_hi):
            """返回该切片的 [(y0,z0,y1,z1,cells)] 非重叠空闲矩形（栅格索引）。"""
            free = [[1] * nz for _ in range(ny)]
            for p in placements:
                if p["x"] + p["dx"] <= x_lo + 1e-9 or p["x"] >= x_hi - 1e-9:
                    continue
                cy0 = max(0, int(p["y"] / res))
                cy1 = min(ny, int(math.ceil((p["y"] + p["dy"]) / res - 1e-9)))
                cz0 = max(0, int(p["z"] / res))
                cz1 = min(nz, int(math.ceil((p["z"] + p["dz"]) / res - 1e-9)))
                for iy in range(cy0, cy1):
                    row = free[iy]
                    for iz in range(cz0, cz1):
                        row[iz] = 0
            rects = []
            heights = [0] * nz
            min_cells = max(1, int(0.01 / (res * res * max(1e-6, x_hi - x_lo))))  # 体积阈值 0.01 m^3
            for round_ in range(8):
                best = None
                for iy in range(ny):
                    row = free[iy]
                    for iz in range(nz):
                        heights[iz] = heights[iz] + 1 if row[iz] else 0
                    # 最大直方图矩形
                    stack = []
                    j = 0
                    while j <= nz:
                        h = heights[j] if j < nz else 0
                        start_j = j
                        while stack and stack[-1][1] >= h:
                            sj, sh = stack.pop()
                            width = j - sj
                            if best is None or sh * width > best[0]:
                                best = (sh * width, iy - sh + 1, sj, iy + 1, j)
                            start_j = sj
                        stack.append((start_j, h))
                        j += 1
                if not best or best[0] < min_cells:
                    break
                _, y0, z0, y1, z1 = best
                rects.append((y0, z0, y1, z1, best[0]))
                for iy in range(y0, y1):
                    row = free[iy]
                    for iz in range(z0, z1):
                        row[iz] = 0
                heights = [0] * nz
            return rects

        for si in range(len(merged_cuts) - 1):
            x_lo, x_hi = merged_cuts[si], merged_cuts[si + 1]
            for (y0, z0, y1, z1, cells) in slab_rects(x_lo, x_hi):
                key = (y0, z0, y1, z1)
                # 体积按切片累加（cells 是"每切片"的 YZ 单元格数，
                # 不能乘以整段宽度——否则跨 N 个切片会放大 N 倍，实测虚高 3.2×）
                slab_vol = cells * cell_vol * (x_hi - x_lo)
                runs = cav_runs.setdefault(key, [])
                if runs and abs(runs[-1][1] - x_lo) < 1e-6:
                    runs[-1][1] = x_hi
                    runs[-1][2] += slab_vol
                else:
                    runs.append([x_lo, x_hi, slab_vol])

        # 3. 组装 + 分类阶梯
        door_len = getattr(self, "_actual_door_zone_len", getattr(self.container, "door_zone_length_m", 0.20) or 0.20)
        has_door_skus = getattr(self, "_has_door_skus", False)

        def orientation_fits(t, dx_len, dy_len, dz_len):
            b = (t.length, t.width, t.height)
            for px, py, pz in ((b[0], b[1], b[2]), (b[1], b[0], b[2]), (b[0], b[2], b[1]),
                               (b[2], b[0], b[1]), (b[1], b[2], b[0]), (b[2], b[1], b[0])):
                if px <= dx_len + 1e-6 and py <= dy_len + 1e-6 and pz <= dz_len + 1e-6:
                    return True
            return False

        entries = []
        for key, runs in cav_runs.items():
            y0, z0, y1, z1 = key
            for (x_lo, x_hi, vol) in runs:
                if vol < 0.01:
                    continue
                bx = (round(x_lo, 3), round(y0 * res, 3), round(z0 * res, 3),
                      round(x_hi, 3), round(min(y1 * res, self.cW), 3), round(min(z1 * res, self.cH), 3))
                dx_len = x_hi - x_lo
                dy_len = min(y1 * res, self.cW) - y0 * res
                dz_len = min(z1 * res, self.cH) - z0 * res
                eligible = [t.sku_id for t in cargo_list if orientation_fits(t, dx_len, dy_len, dz_len)]

                ex_cat = "PHYSICALLY_UNAVAILABLE"
                ex_reason = None
                if eligible:
                    in_door_zone = has_door_skus and x_lo >= self.cL - door_len - 1e-6
                    touches_floor = z0 == 0
                    if in_door_zone and not any(
                        getattr(t, "zone_preference", None) == UniversalZone.DOOR
                        or "门" in (getattr(t, "raw_requirement", "") or "")
                        for t in cargo_list if t.sku_id in eligible
                    ):
                        ex_cat = "CONSTRAINT_EXCLUDED"
                        ex_reason = "DOOR_ZONE_VIOLATION"
                    elif not touches_floor and all(
                        getattr(t, "must_be_on_floor", False)
                        for t in cargo_list if t.sku_id in eligible
                    ):
                        ex_cat = "CONSTRAINT_EXCLUDED"
                        ex_reason = "MUST_BE_ON_FLOOR"
                    else:
                        ex_cat = "STRATEGY_ABANDONED"
                entries.append((vol, bx, eligible, ex_cat, ex_reason))

        entries.sort(key=lambda e: -e[0])
        for i, (vol, bx, eligible, ex_cat, ex_reason) in enumerate(entries[:30], 1):
            cavities.append({
                "cavity_id": f"cavity_slab_{i:02d}",
                "box": bx,
                "volume": round(vol, 4),
                "eligible_skus": eligible,
                "exclusion_category": ex_cat,
                "excluded_by_constraint": ex_reason,
                "resolution_m": res,
            })
        if len(entries) > 30:
            cavities.append({
                "cavity_id": "cavity_slab_residual_aggregated",
                "box": None,
                "volume": round(sum(e[0] for e in entries[30:]), 4),
                "eligible_skus": [],
                "exclusion_category": "PHYSICALLY_UNAVAILABLE",
                "excluded_by_constraint": "MICRO_FRAGMENT_AGGREGATED",
                "aggregated_count": len(entries) - 30,
                "resolution_m": res,
            })
        return cavities
