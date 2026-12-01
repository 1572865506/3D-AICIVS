"""
P2 通用装柜内核专项验收测试（LNS + Router + 弹性零倒挂 + 多站 LIFO + Top-Cap + 确定性）。

覆盖项：
1. 弹性零倒挂 + 刚性防饥饿：剩余存在可放刚性件时，绝对禁止弹性件抢占；
2. 多站 unload_stop LIFO 硬门禁：违规方案被 validate_plan_hard_constraints 拦截，v2 求解 0 LIFO 违规；
3. 同 seed 100% 确定性：连跑两次（含工业混合与高异构场景）坐标与利用率完全一致；
4. 禁顶叠/易碎件置顶（Top-Cap）启发：底座铺底、禁顶叠件优先置顶且 0 重压轻；
5. LNS + gap_fill 改进：不劣于初始方案、0 硬约束违规、可有效补填残余空腔；
6. router 特征提取与自适应路由 + engine="auto" 端到端求解；
7. bench/run_bench.py 单用例异常容错记录 CRASHED 不中断套件。
"""
import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    BoxDim,
    CargoClass,
    CargoSKU,
    ContainerSpec,
    Orientation3D,
    OrientationPolicy,
    Placement,
    PlacementContext,
    Point3D,
    QuantityPlan,
    StackingPolicy,
)
from backend.solver_v2.engine import (
    EMS,
    extract_manifest_features,
    gen_blocks,
    improve_with_lns,
    route_solver_config,
    solve_with_engine,
    validate_plan_hard_constraints,
)
from bench import run_bench
from bench.generators import generate_case


def test_zero_elastic_inversion_and_anti_starvation() -> None:
    """刚性件未装完且有合法空间时，严禁弹性件抢占；多刚性 SKU 均不应饥饿。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    r1 = CargoSKU("RIG-A", "Rigid A", BoxDim(1.0, 1.0, 1.0), 30.0, QuantityPlan(required=6, is_elastic=False))
    r2 = CargoSKU("RIG-B", "Rigid B", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(required=6, is_elastic=False))
    el = CargoSKU("ELAS-C", "Elastic C", BoxDim(0.9, 0.9, 0.9), 15.0, QuantityPlan(required=40, is_elastic=True))

    # 1. gen_blocks 硬性过滤弹性件
    root = EMS(0.0, 0.0, 0.0, container.Lx, container.Ly, container.Lz)
    blks = gen_blocks(
        {"RIG-A": 6, "RIG-B": 6, "ELAS-C": 40},
        root, container, [], sku_map={"RIG-A": r1, "RIG-B": r2, "ELAS-C": el},
        allow_elastic=False, placed_counts={"RIG-A": 0, "RIG-B": 0, "ELAS-C": 0},
    )
    assert blks and all(all(sid != "ELAS-C" for sid, _ in b.sku_counts) for b in blks)

    # 2. 端到端求解：刚性件 100% 装完，无饥饿，弹性件仅在刚性之后补填
    plan = solve_with_engine(container, [r1, r2, el], engine="v2", budget_s=2.0, seed=42)
    counts = {}
    for p in plan.placements:
        counts[p.item_id] = counts.get(p.item_id, 0) + 1
    assert counts.get("RIG-A", 0) == 6
    assert counts.get("RIG-B", 0) == 6
    assert plan.score.is_valid is True


def test_multistop_lifo_hard_gate_and_v2_compliance() -> None:
    """多站 LIFO 硬门禁可精准拦截倒序装柜，且 v2 求解多站货单 0 LIFO 违规。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    s1 = CargoSKU("STOP1", "First Unload", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(required=4), unload_stop=1)
    s2 = CargoSKU("STOP2", "Second Unload", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(required=4), unload_stop=2)
    ori = Orientation3D(1.0, 1.0, 1.0, "UPRIGHT_NORMAL", is_upright=True)

    # 构造反序违规：stop=2（后卸）挡在 stop=1（先卸）的柜门侧（x 更大）
    bad_pls = [
        Placement("p1", "STOP1#1", "STOP1", Point3D(0.0, 0.0, 0.0), ori, 20.0, PlacementContext.MAIN_WALL, 1),
        Placement("p2", "STOP2#1", "STOP2", Point3D(1.0, 0.0, 0.0), ori, 20.0, PlacementContext.MAIN_WALL, 2),
    ]
    bad_rep = validate_plan_hard_constraints(container, bad_pls, [s1, s2])
    assert bad_rep.multistop_lifo_violations > 0
    assert bad_rep.is_valid is False

    # v2 求解真实多站场景必须 0 LIFO 违规
    case = generate_case("multistop_and_long", seed=808, container_type="40HQ")
    c_spec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    plan = solve_with_engine(c_spec, skus, engine="v2", budget_s=2.5, seed=42)
    rep = validate_plan_hard_constraints(c_spec, plan.raw_placements, skus)
    assert rep.multistop_lifo_violations == 0
    assert rep.total_hard_violations == 0
    assert rep.is_valid is True


def test_top_cap_prefers_elevated_placement() -> None:
    """禁顶叠/易碎件在有可承重底座时优先置顶收顶，且 0 重压轻违规。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    base = CargoSKU(
        "BASE-BOX", "Base Carton", BoxDim(1.0, 1.1, 1.0), 25.0,
        QuantityPlan(required=20, is_elastic=False),
        stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=3, max_bearing_kg=120.0),
        cargo_class=CargoClass.STANDARD,
    )
    cap = CargoSKU(
        "CAP-FRAGILE", "Fragile Top Cap", BoxDim(1.0, 1.1, 0.8), 10.0,
        QuantityPlan(required=10, is_elastic=False),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
        stacking_policy=StackingPolicy(allow_stacking_on_top=False, max_stack_layers=1),
        cargo_class=CargoClass.FRAGILE,
    )
    plan = solve_with_engine(container, [base, cap], engine="v2", budget_s=2.5, seed=42)
    rep = validate_plan_hard_constraints(container, plan.raw_placements, [base, cap])
    assert rep.is_valid is True
    assert rep.heavy_on_light_violations == 0
    cap_pls = [p for p in plan.placements if p.item_id == "CAP-FRAGILE"]
    assert len(cap_pls) >= 8
    elevated = sum(1 for p in cap_pls if p.z > 0.5)
    assert elevated > 0, "禁顶叠/易碎件应优先置顶收顶而非全部铺底"


def test_v2_p2_strict_same_seed_determinism() -> None:
    """消除墙钟抖动后，同 seed 连续两次调用在复杂混合场景下 100% 逐箱一致。"""
    case = generate_case("industrial_mixed", seed=612, container_type="40HQ")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    p1 = solve_with_engine(container, skus, engine="v2", budget_s=2.5, seed=99)
    p2 = solve_with_engine(container, skus, engine="v2", budget_s=2.5, seed=99)
    assert p1.score.placed_count == p2.score.placed_count
    assert p1.score.volume_utilization_pct == p2.score.volume_utilization_pct
    c1 = [(x.item_id, x.x, x.y, x.z, x.dx, x.dy, x.dz) for x in p1.placements]
    c2 = [(x.item_id, x.x, x.y, x.z, x.dx, x.dy, x.dz) for x in p2.placements]
    assert c1 == c2


def test_lns_improves_or_preserves_and_fills_gaps() -> None:
    """LNS + gap_fill 对部分装载方案能补填残余空间并保持 0 硬约束违规。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    sku = CargoSKU("UNIT-1", "Standard Box", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(required=20))
    ori = Orientation3D(1.0, 1.0, 1.0, "UPRIGHT_NORMAL", is_upright=True)
    init_pls = [
        Placement("p1", "UNIT-1#1", "UNIT-1", Point3D(0.0, 0.0, 0.0), ori, 20.0, PlacementContext.MAIN_WALL, 1),
    ]
    improved = improve_with_lns(container, [sku], init_pls, seed=42, max_iters=3, enable_gap_fill=True)
    assert len(improved) > len(init_pls)
    rep = validate_plan_hard_constraints(container, improved, [sku])
    assert rep.is_valid is True


def test_router_features_and_auto_engine() -> None:
    """router 可准确提取货单特征并自适应路由，engine='auto' 正常求解且 0 违规。"""
    case_ms = generate_case("multistop_and_long", seed=701, container_type="40HQ")
    c_ms = InputAdapter.parse_container(case_ms["container"])
    s_ms = InputAdapter.parse_cargo_list(case_ms["manifest"])
    feat = extract_manifest_features(c_ms, s_ms)
    assert feat.has_multistop is True
    assert route_solver_config(c_ms, s_ms, budget_s=3.0).profile_name == "multistop"

    case_ind = generate_case("industrial_mixed", seed=702, container_type="20GP")
    c_ind = InputAdapter.parse_container(case_ind["container"])
    s_ind = InputAdapter.parse_cargo_list(case_ind["manifest"])
    plan = solve_with_engine(c_ind, s_ind, engine="auto", budget_s=2.5, seed=42)
    assert plan.engine == "auto"
    assert plan.score.is_valid is True
    assert "route_profile" in plan.metadata


def test_run_bench_records_crashed_without_aborting(monkeypatch: pytest.MonkeyPatch) -> None:
    """run_bench 遇到单用例异常应记录 CRASHED 而不中断后续用例。"""
    fake_cases = [
        {"case_id": "bad_case", "family": "broken", "container": "INVALID", "manifest": []},
        generate_case("br_low", seed=901, container_type="20GP"),
    ]
    monkeypatch.setattr(run_bench, "load_suite", lambda suite_name, limit=None: fake_cases)
    report = run_bench.evaluate_suite("dev", engine="v2", budget_s=1.0, seed=42)
    assert report["summary"]["case_count"] == 2
    assert report["summary"]["crashed_cases"] == 1
    assert report["cases"][0]["status"] == "CRASHED"
    assert report["cases"][1]["status"] == "OK"
