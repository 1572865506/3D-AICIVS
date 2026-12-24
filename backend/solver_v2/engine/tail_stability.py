"""
不满柜自由货尾整列抗倾覆审计与自动阶梯退台模块（Phase 1）。

用途：
- 解决现有引擎仅校验单箱 `2*dx >= 1.5*dz`、忽视整列堆高在运输加减速/颠簸下
  倾覆力矩的物理缺陷；
- 对自由暴露货尾（`Lx - max_x > 0.15m`）执行逐列整高抗倾覆安全系数审计
  `SF_col = 2 * dx_eff / exposed_H`；
- 检测到危险悬崖高墙且后方有空地板时，自动将最外排超限顶箱向 +X 空地板
  对称铺设为低前脸阶梯缓坡，保证 0 丢箱、0 硬违规；
- 提供工业可执行度指标 `compute_industrial_metrics()`（同类 X 跨度、横墙满宽、
  内部空腔率、货尾倾覆风险列数）。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], Sequence[Placement]
- 输出：TailStabilityReport、退台优化后的 List[Placement]、工业指标字典

被谁调用：
- backend/solver_v2/engine/construct.py、backend/solver_v2/engine/objective.py、
  backend/solver_v2/rsi/facade.py、tests/test_tail_stability.py
"""
from dataclasses import dataclass
import os
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.blocks import BlockItemSpec, CandidateBlock
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.ems import EMS
from backend.solver_v2.engine.router import is_top_cap_sku

if TYPE_CHECKING:
    from backend.solver_v2.engine.construct import PlacementState

_EPS = 1e-4
_FREE_TAIL_GAP_M = 0.15
_FWD_BLOCK_TOL_M = 0.08


def _default_min_sf() -> float:
    try:
        v = float(os.environ.get("RSI_TAIL_MIN_SF") or 1.25)
        return max(0.8, min(2.5, v))
    except (TypeError, ValueError):
        return 1.25


@dataclass(frozen=True)
class TailStabilityReport:
    """自由货尾整列抗倾覆审计报告。"""

    is_free_tail: bool
    tail_gap_m: float
    max_x: float
    min_sf_required: float
    risk_col_count: int
    worst_sf: float
    risk_placement_ids: Tuple[str, ...]
    warning: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_free_tail": self.is_free_tail,
            "tail_gap_m": round(self.tail_gap_m, 4),
            "max_x": round(self.max_x, 4),
            "min_sf_required": round(self.min_sf_required, 3),
            "risk_col_count": self.risk_col_count,
            "worst_sf": round(self.worst_sf, 3),
            "warning": self.warning,
        }


def _forward_shield_height(p: Placement, placements: Sequence[Placement]) -> float:
    """计算箱体 p 正前方（+X 方向紧邻）实体台阶对其提供的有效遮挡高度 z_front。"""
    py0, py1, px1 = p.min_y, p.max_y, p.max_x
    p_dy = max(py1 - py0, 1e-6)
    z_front = 0.0
    for q in placements:
        if q is p or q.min_x < px1 - 0.03 or q.min_x > px1 + _FWD_BLOCK_TOL_M:
            continue
        if min(py1, q.max_y) - max(py0, q.min_y) >= 0.35 * p_dy - _EPS and q.max_z > z_front:
            z_front = q.max_z
    return z_front


def _group_tail_columns(
    placements: Sequence[Placement],
    free_tail_x_threshold: float,
) -> List[List[Placement]]:
    """将暴露在自由尾面（前方无满高遮挡）的箱体按 (x, y) 聚合为整列栈。"""
    cols: Dict[Tuple[int, int], List[Placement]] = {}
    for p in placements:
        if p.max_x < free_tail_x_threshold:
            continue
        z_front = _forward_shield_height(p, placements)
        if p.max_z > z_front + 0.05:
            cx = 0.5 * (p.min_x + p.max_x)
            cy = 0.5 * (p.min_y + p.max_y)
            key = (int(round(cx / 0.18)), int(round(cy / 0.18)))
            cols.setdefault(key, []).append(p)
    return list(cols.values())


def audit_tail_stability(
    container: ContainerSpec,
    placements: Sequence[Placement],
    *,
    min_sf: Optional[float] = None,
) -> TailStabilityReport:
    """审计自由暴露货尾是否存在整列倾覆风险（SF_col = 2*dx_eff / exposed_H）。"""
    req_sf = float(min_sf) if min_sf is not None else _default_min_sf()
    if not placements:
        return TailStabilityReport(False, float(container.Lx), 0.0, req_sf, 0, 9.99, ())
    max_x = max(p.max_x for p in placements)
    tail_gap = max(0.0, float(container.Lx) - max_x)
    if tail_gap <= _FREE_TAIL_GAP_M:
        return TailStabilityReport(False, tail_gap, max_x, req_sf, 0, 9.99, ())

    cols = _group_tail_columns(placements, max(0.0, max_x - 1.5))
    risk_cols, worst_sf, risk_ids = 0, 9.99, []
    for col in cols:
        col_sorted = sorted(col, key=lambda p: (p.min_z, p.max_z))
        z_shield = max(_forward_shield_height(p, placements) for p in col_sorted)
        exposed_h = max(p.max_z for p in col_sorted) - z_shield
        if exposed_h <= 0.15:
            continue
        dx_eff = min(max(p.max_x - p.min_x, 1e-4) for p in col_sorted)
        sf = (2.0 * dx_eff) / max(exposed_h, 1e-6)
        if sf < worst_sf:
            worst_sf = sf
        if sf < req_sf - _EPS:
            risk_cols += 1
            h_safe = z_shield + (2.0 * dx_eff) / max(req_sf, 1e-6)
            for p in col_sorted:
                if p.max_z > h_safe + 0.03:
                    risk_ids.append(p.placement_id)

    warn = (
        f"自由货尾存在 {risk_cols} 列整高抗倾覆不足(最差 SF={worst_sf:.2f} < {req_sf:.2f})，建议退台或加装挡板/绑带"
        if risk_cols > 0
        else None
    )
    return TailStabilityReport(
        True, tail_gap, max_x, req_sf, risk_cols, worst_sf, tuple(dict.fromkeys(risk_ids)), warn,
    )


def _place_step_down_box(
    state: "PlacementState",
    sku: CargoSKU,
    orig_p: Placement,
    tail_x: float,
    max_step_z: float,
    prefer_left: bool,
) -> bool:
    """将拆下的超限顶箱以低高度、左右交替居中方式铺设到货尾空地板（+X 台阶）。"""
    c = state.container
    oris = sku.orientation_policy.get_legal_orientations(sku.box, orig_p.context) or [orig_p.orientation]
    oris_sorted = sorted(oris, key=lambda o: (o.dz, -o.dx))
    for ori in oris_sorted:
        if ori.dz > max_step_z + _EPS:
            continue
        cands = [
            sp for sp in state.ems.spaces
            if sp.x1 > tail_x + 0.02 and sp.z0 + ori.dz <= max_step_z + _EPS
            and sp.dx >= ori.dx - _EPS and sp.dy >= ori.dy - _EPS and sp.dz >= ori.dz - _EPS
        ]
        if not cands:
            continue
        cands.sort(key=lambda sp: (
            round(sp.z0, 3), round(max(sp.x0, tail_x), 3),
            round(sp.y0, 3) if prefer_left else round(c.Ly - sp.y1, 3),
        ))
        item = BlockItemSpec(sku.sku_id, ori, 0.0, 0.0, 0.0, orig_p.context)
        blk = CandidateBlock(
            dx=ori.dx, dy=ori.dy, dz=ori.dz, items=(item,), sku_counts=((sku.sku_id, 1),),
            volume=ori.dx * ori.dy * ori.dz, fill_ratio=1.0,
            has_rigid=not sku.quantity.is_elastic, total_weight=sku.weight_kg,
            is_composite=False, tipping_safe=(2.0 * ori.dx >= 1.5 * ori.dz - _EPS),
            is_top_cap=is_top_cap_sku(sku),
            stop_key=int(sku.unload_stop) if sku.unload_stop is not None else 0,
        )
        for sp in cands[:16]:
            bx0 = max(sp.x0, tail_x - 0.02)
            if bx0 + ori.dx > sp.x1 + _EPS:
                bx0 = sp.x0
            by0 = sp.y0 if prefer_left else max(sp.y0, sp.y1 - ori.dy)
            sub = EMS(bx0, by0, sp.z0, sp.x1, sp.y1, sp.z1)
            if state.try_commit_block(sub, blk, strict_tipping=False, exact_origin=True):
                return True
    return False


def apply_tail_step_down(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    placements: Sequence[Placement],
    *,
    min_sf: Optional[float] = None,
    door_open_stability: bool = False,
    door_seal_confine: bool = False,
) -> Tuple[List[Placement], TailStabilityReport, bool]:
    """对不满柜危险悬崖货尾自动执行阶梯退台重构（0 丢箱、0 硬违规；无法改进则原样回退）。"""
    from backend.solver_v2.engine.lns import rebuild_state_from_placements

    cur_pls = list(placements)
    report = audit_tail_stability(container, cur_pls, min_sf=min_sf)
    if (not report.is_free_tail) or report.risk_col_count == 0 or report.tail_gap_m < 0.25:
        return cur_pls, report, False
    if any(s.unload_stop is not None for s in cargo_skus):
        return cur_pls, report, False

    sku_map = {s.sku_id: s for s in cargo_skus}
    init_rem = {s.sku_id: int(s.quantity.required) for s in cargo_skus if s.quantity.required > 0}
    req_sf, best_pls, best_rep, stepped = report.min_sf_required, cur_pls, report, False

    for _round in range(2):
        risk_set = set(best_rep.risk_placement_ids)
        if not risk_set:
            break
        removed = [p for p in best_pls if p.placement_id in risk_set]
        keep = [p for p in best_pls if p.placement_id not in risk_set]
        if not removed:
            break
        changed = True
        while changed:
            changed, still_keep = False, []
            for kp in keep:
                if any(
                    abs(kp.min_z - rp.max_z) <= 0.015
                    and min(kp.max_x, rp.max_x) - max(kp.min_x, rp.min_x) > 1e-3
                    and min(kp.max_y, rp.max_y) - max(kp.min_y, rp.min_y) > 1e-3
                    for rp in removed
                ):
                    removed.append(kp)
                    changed = True
                else:
                    still_keep.append(kp)
            keep = still_keep

        state = rebuild_state_from_placements(
            container, sku_map, init_rem, keep,
            door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
        )
        if len(state.placements) != len(keep):
            break

        tail_x = max((p.max_x for p in state.placements), default=0.0)
        removed.sort(key=lambda p: (-p.weight_kg, -p.volume, p.placement_id))
        placed_all = True
        for idx_r, rp in enumerate(removed):
            sku = sku_map.get(rp.sku_id)
            if sku is None:
                placed_all = False
                break
            dx_box = max(rp.max_x - rp.min_x, 0.2)
            max_step_z = min(state.eff_lz * 0.55, max(rp.max_z - rp.min_z + 0.02, (2.0 * dx_box) / req_sf))
            ok = _place_step_down_box(state, sku, rp, tail_x, max_step_z, prefer_left=(idx_r % 2 == 0))
            if not ok:
                ok = _place_step_down_box(state, sku, rp, tail_x, state.eff_lz * 0.72, prefer_left=(idx_r % 2 == 1))
            if not ok:
                placed_all = False
                break

        if not placed_all or len(state.placements) < len(best_pls):
            break
        if not validate_plan_hard_constraints(container, state.placements, cargo_skus).is_valid:
            break
        new_rep = audit_tail_stability(container, state.placements, min_sf=req_sf)
        if (new_rep.risk_col_count < best_rep.risk_col_count) or (
            new_rep.risk_col_count == best_rep.risk_col_count and new_rep.worst_sf > best_rep.worst_sf + 0.05
        ):
            best_pls, best_rep, stepped = list(state.placements), new_rep, True
            if best_rep.risk_col_count == 0:
                break
        else:
            break

    return best_pls, best_rep, stepped


def compute_industrial_metrics(
    container: ContainerSpec,
    placements: Sequence[Placement],
    *,
    min_sf: Optional[float] = None,
) -> Dict[str, Any]:
    """计算 4 项仓库装卸可读性与物理稳定指标（同类 X 跨度、横墙满宽、内部空腔、货尾倾覆）。"""
    if not placements:
        return {
            "weighted_sku_x_span_m": 0.0, "wall_transverse_score": 0.0,
            "internal_cavity_ratio": 0.0, "tail_tipping_risk_cols": 0,
            "tail_worst_sf": 9.99, "tail_warning": None,
        }
    spans: Dict[str, List[float]] = {}
    vols: Dict[str, float] = {}
    max_x, placed_vol, max_z = 0.0, 0.0, 0.0
    for p in placements:
        v = p.volume
        placed_vol += v
        max_x = max(max_x, p.max_x)
        max_z = max(max_z, p.max_z)
        vols[p.sku_id] = vols.get(p.sku_id, 0.0) + v
        s = spans.get(p.sku_id)
        if s is None:
            spans[p.sku_id] = [p.min_x, p.max_x]
        else:
            s[0] = min(s[0], p.min_x)
            s[1] = max(s[1], p.max_x)
    w_span = sum((hi - lo) * vols[sid] for sid, (lo, hi) in spans.items()) / max(placed_vol, 1e-9)

    n_slices = max(1, int(max_x / 0.6) + 1)
    y_covs: List[float] = []
    for k in range(n_slices):
        sx0, sx1 = k * 0.6, (k + 1) * 0.6
        ys = [(p.min_y, p.max_y) for p in placements if p.max_x > sx0 + 0.02 and p.min_x < sx1 - 0.02]
        if ys:
            y_covs.append(min(1.0, (max(b for _, b in ys) - min(a for a, _ in ys)) / max(container.Ly, 1e-6)))
    wall_score = (sum(y_covs) / len(y_covs) * 100.0) if y_covs else 0.0

    eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))
    env_vol = max(max_x * container.Ly * min(eff_lz, max(max_z, 0.1)), 1e-9)
    cavity_ratio = max(0.0, (env_vol - placed_vol) / env_vol * 100.0)
    rep = audit_tail_stability(container, placements, min_sf=min_sf)
    return {
        "weighted_sku_x_span_m": round(w_span, 3),
        "wall_transverse_score": round(wall_score, 2),
        "internal_cavity_ratio": round(cavity_ratio, 2),
        "tail_tipping_risk_cols": rep.risk_col_count,
        "tail_worst_sf": round(rep.worst_sf, 3),
        "tail_warning": rep.warning,
    }
