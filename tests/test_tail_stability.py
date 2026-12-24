"""
自由货尾整列抗倾覆审计与自动阶梯退台单元测试（Phase 1）。

验证：
1. 不满柜出现 5 层高悬崖尾墙（SF < 1.25）时，审计器精准告警，退台器自动将其
   重构为阶梯缓坡，0 丢箱、0 硬违规且倾覆风险列清零/下降；
2. 满柜触及后门（tail_gap <= 0.15m）不视为自由悬崖尾面，原样保留；
3. compute_industrial_metrics 输出 4 项完整工业指标且数值区间合理。
"""
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import Placement, PlacementContext, Point3D
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.tail_stability import (
    apply_tail_step_down,
    audit_tail_stability,
    compute_industrial_metrics,
)


def _std_container():
    return InputAdapter.parse_container(
        {"code": "40HQ", "inner": {"x": 12.03, "y": 2.35, "z": 2.69}, "maxPayloadKg": 28600.0}
    )


def _make_sku(sku_id: str, dx: float = 0.45, dy: float = 0.55, dz: float = 0.45, qty: int = 40, weight: float = 15.0):
    return InputAdapter.parse_cargo_list([
        {
            "sku": sku_id,
            "name": sku_id,
            "dimensions": {"length": dx, "width": dy, "height": dz},
            "weightKg": weight,
            "quantity": qty,
            "isElastic": False,
        }
    ])[0]


def _mk_pl(pid: str, sku_id: str, x: float, y: float, z: float, ori, weight: float, step: int = 0) -> Placement:
    return Placement(
        placement_id=pid,
        instance_id=pid,
        sku_id=sku_id,
        position=Point3D(x, y, z),
        orientation=ori,
        weight_kg=weight,
        context=PlacementContext.MAIN_WALL,
        step_index=step,
    )


def test_tail_cliff_audit_and_step_down_zero_drop():
    """不满柜 5 层高悬崖墙应被审计拦截，经阶梯退台后 0 丢箱、0 硬违规、倾覆风险显著消除。"""
    c = _std_container()
    sku = _make_sku("SKU_A", dx=0.45, dy=0.55, dz=0.45, qty=20, weight=15.0)
    ori = sku.orientation_policy.get_legal_orientations(sku.box, PlacementContext.MAIN_WALL)[0]

    # 构造 1 堵 4 列 × 5 层（总高 2.25m、厚度 0.45m）紧贴车头、后方全空的危险悬崖墙
    # SF_col = 2 * 0.45 / 2.25 = 0.40 << 1.25
    pls = []
    idx = 0
    for iz in range(5):
        for iy in range(4):
            idx += 1
            pls.append(_mk_pl(f"P{idx}", sku.sku_id, 0.0, round(iy * 0.55, 4), round(iz * 0.45, 4), ori, sku.weight_kg, idx))

    rep_before = audit_tail_stability(c, pls, min_sf=1.25)
    assert rep_before.is_free_tail is True
    assert rep_before.risk_col_count == 4
    assert rep_before.worst_sf < 0.5
    assert rep_before.warning is not None

    new_pls, rep_after, stepped = apply_tail_step_down(c, [sku], pls, min_sf=1.25)
    assert stepped is True
    assert len(new_pls) == len(pls)  # 严禁丢箱
    assert rep_after.risk_col_count < rep_before.risk_col_count
    assert rep_after.worst_sf > rep_before.worst_sf
    hard = validate_plan_hard_constraints(c, new_pls, [sku])
    assert hard.is_valid, f"step-down hard violations: {hard.reasons}"


def test_full_load_touching_door_is_not_free_tail():
    """货尾紧贴后门（tail_gap <= 0.15m）受车门结构挡住，不判定为自由悬崖尾面。"""
    c = _std_container()
    sku = _make_sku("SKU_DOOR_END", dx=0.50, dy=0.55, dz=0.50, qty=5)
    ori = sku.orientation_policy.get_legal_orientations(sku.box, PlacementContext.MAIN_WALL)[0]
    pls = [
        _mk_pl(f"D{iz}", sku.sku_id, 11.45, 0.0, round(iz * 0.50, 4), ori, sku.weight_kg, iz)
        for iz in range(5)
    ]
    rep = audit_tail_stability(c, pls, min_sf=1.25)
    assert rep.is_free_tail is False
    assert rep.risk_col_count == 0

    out_pls, out_rep, stepped = apply_tail_step_down(c, [sku], pls, min_sf=1.25)
    assert stepped is False
    assert len(out_pls) == len(pls)
    assert out_rep.risk_col_count == 0


def test_compute_industrial_metrics_fields():
    """工业指标函数返回完整 4 维可读性与稳定性指标。"""
    c = _std_container()
    sku = _make_sku("S1", dx=0.60, dy=0.55, dz=0.50, qty=5)
    ori = sku.orientation_policy.get_legal_orientations(sku.box, PlacementContext.MAIN_WALL)[0]
    pls = [
        _mk_pl("M1", "S1", 0.0, 0.0, 0.0, ori, 10.0, 1),
        _mk_pl("M2", "S1", 0.0, 0.55, 0.0, ori, 10.0, 2),
        _mk_pl("M3", "S2", 0.60, 0.0, 0.0, ori, 10.0, 3),
    ]
    metrics = compute_industrial_metrics(c, pls)
    assert set(metrics.keys()) >= {
        "weighted_sku_x_span_m",
        "wall_transverse_score",
        "internal_cavity_ratio",
        "tail_tipping_risk_cols",
        "tail_worst_sf",
        "tail_warning",
    }
    assert metrics["weighted_sku_x_span_m"] == 0.6
    assert metrics["tail_tipping_risk_cols"] == 0
