"""
P1 通用 3D 装柜内核属性测试与泛化验证。

覆盖项：
1. EMS 空间切分属性测试：放入若干箱后，所有 EMS 均不与任意已放箱重叠，且满足极大性（无冗余包含）；
2. 规整块生成器测试：严格遵守 OrientationPolicy（竖放件禁平放/侧放），复合双块 fill_ratio >= 0.85；
3. 统一评分函数测试：刚性未装完时弹性件抢占受到严格倒挂罚分；
4. engine='v2' 在 br_low / br_extreme / industrial_mixed / underfilled_rigid 场景下：
   0 碰撞、0 越界、0 硬约束违规，且同 seed 100% 确定性复现。
"""
import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    BoxDim,
    CargoClass,
    CargoSKU,
    ContainerSpec,
    OrientationPolicy,
    QuantityPlan,
    StackingPolicy,
)
from backend.solver_v2.engine import (
    EMS,
    EMSSet,
    ObjectiveWeights,
    gen_blocks,
    score_state,
    solve_with_engine,
    validate_plan_hard_constraints,
)
from bench.generators import generate_case


def test_ems_disjoint_and_dominance_invariant() -> None:
    """属性测试：连续放置若干不重叠箱体后，所有 EMS 与已放箱零重叠且两两互不包含。"""
    ems_set = EMSSet(12.0, 2.35, 2.69)
    placed = [
        (0.0, 0.0, 0.0, 1.2, 1.0, 1.0),
        (1.2, 0.0, 0.0, 2.4, 1.2, 1.5),
        (0.0, 1.0, 0.0, 1.0, 2.35, 1.2),
        (0.0, 0.0, 1.0, 1.2, 1.0, 2.0),
        (2.4, 0.5, 0.0, 3.6, 2.0, 1.8),
    ]
    for box in placed:
        ems_set.place(EMS(*box), min_dim=0.1)

    assert len(ems_set) > 0
    assert ems_set.verify_disjoint(placed), "存在与已放箱体严格重叠的 EMS"

    # Dominance 不变量：任意两个不同 EMS 不得存在严格包含关系
    spaces = ems_set.spaces
    for i, a in enumerate(spaces):
        for j, b in enumerate(spaces):
            if i != j:
                assert not a.contains(b, eps=1e-5), f"EMS Dominance 破坏: {a} 包含 {b}"

    # DBL 优先级：第一个候选应为最低 z 且最靠内 x
    top = ems_set.candidates(k=5, min_dim=0.1, strategy="dbl")
    assert len(top) >= 1
    assert top[0].z0 <= top[-1].z0 + 1e-3


def test_gen_blocks_respects_orientation_policy_and_composite_ratio() -> None:
    """块生成器必须 100% 遵守 OrientationPolicy，且复合双块填充率 >= 0.85。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    upright_sku = CargoSKU(
        sku_id="ITEM-UPRIGHT",
        name="Fragile Display",
        box=BoxDim(0.8, 0.5, 0.7),
        weight_kg=18.0,
        quantity=QuantityPlan(required=20, is_elastic=False),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
        stacking_policy=StackingPolicy(allow_stacking_on_top=False, max_stack_layers=1),
        cargo_class=CargoClass.FRAGILE,
    )
    companion_sku = CargoSKU(
        sku_id="ITEM-COMP",
        name="Standard Carton",
        box=BoxDim(0.8, 0.65, 0.7),
        weight_kg=15.0,
        quantity=QuantityPlan(required=20, is_elastic=False),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
        stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=3),
        cargo_class=CargoClass.STANDARD,
    )
    sku_map = {upright_sku.sku_id: upright_sku, companion_sku.sku_id: companion_sku}
    rem = {upright_sku.sku_id: 20, companion_sku.sku_id: 20}
    root = EMS(0.0, 0.0, 0.0, container.Lx, container.Ly, container.Lz)

    blocks = gen_blocks(rem, root, container, [], sku_map=sku_map, max_blocks=24)
    assert len(blocks) > 0
    for blk in blocks:
        assert blk.fill_ratio >= 0.85
        for item in blk.items:
            if item.sku_id == "ITEM-UPRIGHT":
                assert item.orientation.is_upright is True
                assert abs(item.orientation.dz - 0.7) < 1e-5


def test_objective_penalizes_elastic_priority_inversion() -> None:
    """刚性件未装完时，优先装刚性件的状态得分必须显著高于弹性件抢占状态。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    rigid = CargoSKU("R1", "Rigid", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(required=5, is_elastic=False))
    elastic = CargoSKU("E1", "Elastic", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(required=5, is_elastic=True))
    sku_map = {"R1": rigid, "E1": elastic}
    ems = EMSSet(container.Lx, container.Ly, container.Lz)

    plan_r = solve_with_engine(container, [rigid], engine="v2", budget_s=1.0, seed=7)
    plan_e = solve_with_engine(container, [elastic], engine="v2", budget_s=1.0, seed=7)

    sc_rigid = score_state(container, plan_r.raw_placements[:2], {"R1": 3, "E1": 5}, sku_map, ems, ObjectiveWeights())
    sc_elastic = score_state(container, plan_e.raw_placements[:2], {"R1": 5, "E1": 3}, sku_map, ems, ObjectiveWeights())
    assert sc_rigid > sc_elastic + 5.0


@pytest.mark.parametrize(
    ("family", "container_type", "seed"),
    [
        ("br_low", "20GP", 101),
        ("br_extreme", "45HQ", 202),
        ("industrial_mixed", "40HQ", 303),
        ("underfilled_rigid", "20GP", 404),
    ],
)
def test_v2_engine_zero_violations_across_families(family: str, container_type: str, seed: int) -> None:
    """v2 通用内核在四大典型泛化场景族下均保持 0 碰撞、0 越界、0 硬约束违规。"""
    case = generate_case(family, seed=seed, container_type=container_type)
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    plan = solve_with_engine(container, skus, engine="v2", budget_s=2.5, seed=42)
    assert plan.engine == "v2"
    assert plan.score.placed_count > 0
    assert plan.score.volume_utilization_pct > 20.0

    report = validate_plan_hard_constraints(container, plan.raw_placements, skus)
    assert report.collision_count == 0
    assert report.oob_count == 0
    assert report.upright_display_violations == 0
    assert report.heavy_on_light_violations == 0
    assert report.total_hard_violations == 0
    assert report.is_valid is True


def test_v2_engine_same_seed_determinism() -> None:
    """同一实例、同一 seed 连续两次调用 engine='v2'，落位坐标与数量 100% 一致。"""
    case = generate_case("br_low", seed=505, container_type="20GP")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    p1 = solve_with_engine(container, skus, engine="v2", budget_s=2.0, seed=42)
    p2 = solve_with_engine(container, skus, engine="v2", budget_s=2.0, seed=42)

    assert p1.score.placed_count == p2.score.placed_count
    assert p1.score.volume_utilization_pct == p2.score.volume_utilization_pct
    coords1 = [(x.item_id, x.x, x.y, x.z, x.dx, x.dy, x.dz) for x in p1.placements]
    coords2 = [(x.item_id, x.x, x.y, x.z, x.dx, x.dy, x.dz) for x in p2.placements]
    assert coords1 == coords2
