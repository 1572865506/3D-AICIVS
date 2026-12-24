"""
P1-2 与 P1-3 通用空腔与安全参数修复专项回归测试。

覆盖项：
1. is_top_cap_sku 统一口径（blocks / objective / router 三方同源且全条件覆盖）；
2. dead_cavity_penalty 非零梯度（剪枝碎片体积累计 + 包络内部空腔率）；
3. 少 SKU 非整除场景（0°/90° 混宽+多排深度同步块生成与死缝惩罚）；
4. 高比例 top_cap + door_open_stability / door_seal_confine 显式接入与预算不放大；
5. 大中小混装 + 细长箱 -X 贴前墙落位 + EMSSet 中后段大空间保留 + LNS 空腔壳层拆除。
"""
import time

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoClass,
    CargoSKU,
    ContainerSpec,
    Orientation3D,
    OrientationPolicy,
    PackingRole,
    Placement,
    PlacementContext,
    Point3D,
    QuantityPlan,
    StackingPolicy,
    ZoneType,
)
from backend.solver_v2.engine import blocks as blocks_mod
from backend.solver_v2.engine import objective as obj_mod
from backend.solver_v2.engine import router as router_mod
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import PlacementState, solve_v2_construct
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.engine.lns import _select_cavity_shell_keep, improve_with_lns
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state


def test_unified_is_top_cap_sku_contract() -> None:
    """blocks / objective / router 必须调用同一份 is_top_cap_sku，且覆盖全部判定条件。"""
    assert blocks_mod.is_top_cap_sku is obj_mod._is_top_cap
    assert blocks_mod.is_top_cap_sku is router_mod.is_top_cap_sku

    fn = blocks_mod.is_top_cap_sku
    floor_sku = CargoSKU(
        "F1", "Floor", BoxDim(1.0, 1.0, 1.0), 20.0, QuantityPlan(2),
        stacking_policy=StackingPolicy(allow_stacking_on_top=False, must_be_on_floor=True),
        cargo_class=CargoClass.FRAGILE,
    )
    no_top = CargoSKU("NT", "NoTop", BoxDim(0.8, 0.8, 0.8), 10.0, QuantityPlan(2),
                      stacking_policy=StackingPolicy(allow_stacking_on_top=False))
    fragile = CargoSKU("FR", "Fragile", BoxDim(0.8, 0.8, 0.8), 10.0, QuantityPlan(2),
                       stacking_policy=StackingPolicy(allow_stacking_on_top=True),
                       cargo_class=CargoClass.FRAGILE)
    one_layer = CargoSKU("OL", "OneLayer", BoxDim(0.8, 0.8, 0.8), 10.0, QuantityPlan(2),
                         stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=1))
    low_bear = CargoSKU("LB", "LowBear", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(2),
                        stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_bearing_kg=25.0))
    normal = CargoSKU("OK", "Normal", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(2),
                      stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=3, max_bearing_kg=60.0))

    assert fn(floor_sku) is False
    assert fn(no_top) is True
    assert fn(fragile) is True
    assert fn(one_layer) is True
    assert fn(low_bear) is True
    assert fn(normal) is False


def test_dead_cavity_penalty_nonzero_gradient() -> None:
    """存在剪枝碎片与内部空腔时，dead_cavity_penalty 必须对 score_state 产生严格负梯度。"""
    c = ContainerSpec("20GP", BoxDim(5.9, 2.35, 2.39), max_payload_kg=28000.0)
    sku = CargoSKU("A", "BoxA", BoxDim(1.0, 1.0, 1.0), 10.0, QuantityPlan(10))
    ems_set = EMSSet(c.Lx, c.Ly, c.Lz)
    # 留出 0.25m 窄缝后被 min_dim=0.5 剪枝丢弃，应累计到 pruned_dead_vol
    ems_set.place(EMS(0.25, 0.0, 0.0, 1.25, 1.0, 1.0), min_dim=0.5)
    assert ems_set.dead_volume(0.5) > 0.0

    ori = Orientation3D(1.0, 1.0, 1.0, "UPRIGHT_NORMAL", is_upright=True)
    pls = [Placement("p1", "A#1", "A", Point3D(0.25, 0.0, 0.0), ori, 10.0, PlacementContext.MAIN_WALL, 1)]
    s_no_pen = score_state(c, pls, {"A": 9}, {"A": sku}, ems_set, ObjectiveWeights(dead_cavity_penalty=0.0))
    s_with_pen = score_state(c, pls, {"A": 9}, {"A": sku}, ems_set, ObjectiveWeights(dead_cavity_penalty=20.0))
    assert s_with_pen < s_no_pen - 0.1


def test_non_divisible_few_sku_mixed_orient_blocks() -> None:
    """少 SKU 非整除宽度下，gen_blocks 应生成 0°/90° 混宽同步复合块且求解 0 硬违规。"""
    c = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    sku = CargoSKU(
        "NON-DIV", "NonDivisible", BoxDim(0.85, 0.55, 0.70), 14.0, QuantityPlan(36),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
    )
    root = EMS(0.0, 0.0, 0.0, c.Lx, c.Ly, c.Lz)
    blks = blocks_mod.gen_blocks(
        {"NON-DIV": 36}, root, c, [], sku_map={"NON-DIV": sku},
        max_blocks=24, enable_composite=True, min_composite_fill=0.80,
    )
    mixed = [b for b in blks if b.is_composite and len({it.orientation.dy for it in b.items}) >= 2]
    assert len(mixed) > 0
    assert all(b.fill_ratio >= 0.80 for b in mixed)

    pls = solve_v2_construct(c, [sku], budget_s=1.5, seed=42)
    rep = validate_plan_hard_constraints(c, pls, [sku])
    assert rep.is_valid is True and len(pls) > 0


def test_door_options_and_budget_wall_alignment() -> None:
    """door_open_stability / door_seal_confine 显式生效，且 wall 预算不再 3 倍放大。"""
    c = ContainerSpec("20GP", BoxDim(5.9, 2.35, 2.39), max_payload_kg=28000.0)
    thin = CargoSKU(
        "THIN", "ThinDoor", BoxDim(0.15, 0.8, 1.2), 8.0, QuantityPlan(4),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
    )
    ori = Orientation3D(0.15, 0.8, 1.2, "UPRIGHT_NORMAL", is_upright=True)
    blk = blocks_mod.CandidateBlock(
        0.15, 0.8, 1.2, (blocks_mod.BlockItemSpec("THIN", ori, 0.0, 0.0, 0.0, PlacementContext.MAIN_WALL),),
        (("THIN", 1),), 0.144, 1.0, True, 8.0, tipping_safe=False,
    )
    door_ems = EMS(c.Lx - 0.15, 0.0, 0.0, c.Lx, 0.8, 1.2)
    st_closed = PlacementState(c, {"THIN": thin}, {"THIN": 4}, door_open_stability=False)
    st_open = PlacementState(c, {"THIN": thin}, {"THIN": 4}, door_open_stability=True)
    assert st_closed.try_commit_block(door_ems, blk, strict_tipping=True) is True
    assert st_open.try_commit_block(door_ems, blk, strict_tipping=True) is False

    # door_seal_confine=True 禁止门封件放到门区之前
    door_sku = CargoSKU(
        "DS", "DoorSeal", BoxDim(0.3, 0.5, 0.5), 5.0, QuantityPlan(2),
        target_zone=ZoneType.DOOR, packing_roles=(PackingRole.DOOR_SEAL,),
    )
    d_ori = Orientation3D(0.3, 0.5, 0.5, "UPRIGHT_NORMAL", is_upright=True)
    d_blk = blocks_mod.CandidateBlock(
        0.3, 0.5, 0.5, (blocks_mod.BlockItemSpec("DS", d_ori, 0.0, 0.0, 0.0, PlacementContext.DOOR_SEAL),),
        (("DS", 1),), 0.075, 1.0, True, 5.0,
    )
    st_conf = PlacementState(c, {"DS": door_sku}, {"DS": 2}, door_seal_confine=True)
    assert st_conf.try_commit_block(EMS(0.0, 0.0, 0.0, 1.0, 1.0, 1.0), d_blk) is False

    rp = router_mod.route_solver_config(c, [thin, door_sku], budget_s=0.5, door_open_stability=True, door_seal_confine=True)
    assert rp.door_open_stability is True and rp.door_seal_confine is True and rp.lns_iters >= 4

    t0 = time.perf_counter()
    solve_v2_construct(c, [thin], budget_s=0.35, seed=7)
    assert (time.perf_counter() - t0) < 1.8


def test_minus_x_flush_ems_retention_and_mixed_sizes() -> None:
    """-X 贴前墙落位、EMS 后段大空间保留、LNS 局部壳层拆除与大中小混装无饥饿。"""
    c = ContainerSpec("20GP", BoxDim(5.9, 2.35, 2.39), max_payload_kg=28000.0)
    front_sku = CargoSKU("FRT", "Front", BoxDim(0.8, 1.0, 1.2), 20.0, QuantityPlan(2))
    tall_thin = CargoSKU(
        "TT", "TallThin", BoxDim(0.2, 0.8, 1.2), 10.0, QuantityPlan(2),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
    )
    st = PlacementState(c, {"FRT": front_sku, "TT": tall_thin}, {"FRT": 2, "TT": 2})
    f_ori = Orientation3D(0.8, 1.0, 1.2, "UPRIGHT_NORMAL", is_upright=True)
    f_blk = blocks_mod.CandidateBlock(
        0.8, 1.0, 1.2, (blocks_mod.BlockItemSpec("FRT", f_ori, 0.0, 0.0, 0.0, PlacementContext.MAIN_WALL),),
        (("FRT", 1),), 0.96, 1.0, True, 20.0,
    )
    assert st.try_commit_block(EMS(1.0, 0.0, 0.0, 1.8, 1.0, 1.2), f_blk, exact_origin=True) is True
    t_ori = Orientation3D(0.2, 0.8, 1.2, "UPRIGHT_NORMAL", is_upright=True)
    t_blk = blocks_mod.CandidateBlock(
        0.2, 0.8, 1.2, (blocks_mod.BlockItemSpec("TT", t_ori, 0.0, 0.0, 0.0, PlacementContext.MAIN_WALL),),
        (("TT", 1),), 0.192, 1.0, True, 10.0, tipping_safe=False,
    )
    # 凹槽 [0.0, 1.0] 前方 x=1.0 有前箱挡住：-X 贴前墙落位在 x=0.8..1.0，strict_tipping 必须通过
    assert st.try_commit_block(EMS(0.0, 0.0, 0.0, 1.0, 1.0, 1.2), t_blk, strict_tipping=True) is True
    assert abs(st.placements[-1].max_x - 1.0) < 1e-4

    # EMSSet 截断不得丢弃后段大空间
    ems_small = EMSSet(5.9, 2.35, 2.39, max_spaces=8)
    for k in range(10):
        ems_small.place(EMS(0.1 * k, 0.0, 0.0, 0.1 * k + 0.08, 0.5, 0.5), min_dim=0.05)
    assert any(sp.x0 >= 0.9 and sp.volume > 10.0 for sp in ems_small.spaces)

    # 高比例 top_cap + 大中小混装端到端求解：0 硬违规且无刚性饥饿
    skus = [
        CargoSKU("BIG", "BigBase", BoxDim(1.1, 1.0, 0.9), 30.0, QuantityPlan(8)),
        CargoSKU("MID", "Mid", BoxDim(0.7, 0.55, 0.6), 14.0, QuantityPlan(18)),
        CargoSKU("SML", "Small", BoxDim(0.4, 0.35, 0.35), 5.0, QuantityPlan(24)),
        CargoSKU("CAP", "FragileCap", BoxDim(0.8, 0.7, 0.5), 6.0, QuantityPlan(16),
                 stacking_policy=StackingPolicy(allow_stacking_on_top=False, max_stack_layers=1),
                 cargo_class=CargoClass.FRAGILE),
    ]
    pls = solve_v2_construct(c, skus, budget_s=2.0, seed=42)
    rep = validate_plan_hard_constraints(c, pls, skus)
    assert rep.is_valid is True
    placed_ids = {p.sku_id for p in pls}
    assert placed_ids == {"BIG", "MID", "SML", "CAP"}

    # LNS 局部壳层拆除可触发并保持合法
    st_lns = improve_with_lns(c, skus, pls[:10], seed=42, max_iters=4, enable_gap_fill=True)
    assert len(st_lns) >= 10
    assert _select_cavity_shell_keep(st) is not None


def test_elevated_dual_y_fallback_and_hidden_column_void() -> None:
    """高层 EMS 右缘悬空时 try_alt_y 应自动改落左实底；体素柱隐蔽空腔应严格扣分。"""
    c = ContainerSpec("20GP", BoxDim(5.9, 2.352, 2.698), max_payload_kg=28000.0)
    base = CargoSKU("BASE", "Base", BoxDim(1.0, 1.80, 1.0), 25.0, QuantityPlan(2))
    top_box = CargoSKU("TOP", "Top", BoxDim(0.6, 0.50, 0.4), 5.0, QuantityPlan(4))
    sku_map = {"BASE": base, "TOP": top_box}
    st = PlacementState(c, sku_map, {"BASE": 2, "TOP": 4})

    b_ori = Orientation3D(1.0, 1.80, 1.0, "UPRIGHT_NORMAL", is_upright=True)
    b_blk = blocks_mod.CandidateBlock(
        1.0, 1.80, 1.0, (blocks_mod.BlockItemSpec("BASE", b_ori, 0.0, 0.0, 0.0, PlacementContext.MAIN_WALL),),
        (("BASE", 1),), 1.8, 1.0, True, 25.0,
    )
    assert st.try_commit_block(EMS(0.0, 0.0, 0.0, 1.0, 1.80, 1.0), b_blk, exact_origin=True) is True

    # 高层 EMS y=[0.35, 2.352]：y0=0.35 > Ly-y1=0.0，主落点贴右缘 y=1.852 完全悬空，try_alt_y 应落到 y=0.35 实底上
    t_ori = Orientation3D(0.6, 0.50, 0.4, "UPRIGHT_NORMAL", is_upright=True)
    t_blk = blocks_mod.CandidateBlock(
        0.6, 0.50, 0.4, (blocks_mod.BlockItemSpec("TOP", t_ori, 0.0, 0.0, 0.0, PlacementContext.TOP_FILL),),
        (("TOP", 1),), 0.12, 1.0, True, 5.0,
    )
    elev_ems = EMS(0.0, 0.35, 1.0, 1.0, 2.352, 2.698)
    assert st.try_commit_block(elev_ems, t_blk, strict_tipping=True, try_alt_y=False) is False
    assert st.try_commit_block(elev_ems, t_blk, strict_tipping=True, try_alt_y=True) is True
    assert abs(st.placements[-1].min_y - 0.35) < 1e-4

    # 等放置体积下，中间留出空柱的蜂窝排版应比紧凑排布得分严格更低
    ems_dummy = EMSSet(c.Lx, c.Ly, c.Lz)
    unit_ori = Orientation3D(1.0, 1.0, 1.0, "UPRIGHT_NORMAL", is_upright=True)
    solid_pls = [
        Placement("s1", "BASE#1", "BASE", Point3D(0.0, 0.0, 0.0), unit_ori, 10.0, PlacementContext.MAIN_WALL, 1),
        Placement("s2", "BASE#2", "BASE", Point3D(1.0, 0.0, 0.0), unit_ori, 10.0, PlacementContext.MAIN_WALL, 2),
    ]
    hollow_pls = [
        Placement("h1", "BASE#1", "BASE", Point3D(0.0, 0.0, 0.0), unit_ori, 10.0, PlacementContext.MAIN_WALL, 1),
        Placement("h2", "BASE#2", "BASE", Point3D(2.0, 0.0, 0.0), unit_ori, 10.0, PlacementContext.MAIN_WALL, 2),
    ]
    sc_solid = score_state(c, solid_pls, {"BASE": 0}, {"BASE": base}, ems_dummy, ObjectiveWeights())
    sc_hollow = score_state(c, hollow_pls, {"BASE": 0}, {"BASE": base}, ems_dummy, ObjectiveWeights())
    assert sc_solid > sc_hollow
