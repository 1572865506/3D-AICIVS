"""
R2 / R3 / R4 核心算法专项验收测试（ID-Beam + 约束内生复合块 + 地板优先 2D 分解）。

覆盖项：
1. 同 (instance, seed, budget) 连续运行 3 次，结果 SHA-256 哈希 100% 逐字节一致；
2. R3 约束内生复合块 100% 满足硬约束：同 unload_stop、同 Top-Cap 类别、显示器严格竖放、
   承重/层数不超限、底层支撑率 >= 0.70、重不压轻；
3. R4 地板优先 2D 分解在重货底座 + 必须落地禁顶叠 + 易碎顶帽混装上显著优于纯贪心且 0 违规；
4. R2 Anytime 迭代加宽束搜索（1 → 2 → 4）不因停滞早停，稳定提升低利用率货单且 0 违规。
"""
import hashlib
import json
from typing import Sequence

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    BoxDim, CargoClass, CargoSKU, ContainerSpec, OrientationPolicy,
    QuantityPlan, StackingPolicy,
)
from backend.solver_v2.engine import (
    EMS, gen_blocks, route_solver_config, solve_with_engine, validate_plan_hard_constraints,
)
from backend.solver_v2.engine.construct import PlacementState, greedy_rollout
from backend.solver_v2.engine.floor_first import run_floor_first_candidates
from backend.solver_v2.engine.id_beam import run_id_beam_search
from bench.generators import generate_case


def _plan_digest(placements: Sequence) -> str:
    """对装柜方案所有箱体坐标与尺寸计算确定性 SHA-256 哈希。"""
    payload = [
        (p.item_id, round(p.x, 5), round(p.y, 5), round(p.z, 5), round(p.dx, 5), round(p.dy, 5), round(p.dz, 5))
        for p in placements
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def test_r2_strict_three_run_hash_determinism() -> None:
    """同 (instance, seed, budget) 连续运行 3 次，输出哈希 100% 逐字节一致且 0 违规。"""
    for family, ctype, case_seed in (("industrial_mixed", "20GP", 1040), ("br_low", "20GP", 1002)):
        case = generate_case(family, seed=case_seed, container_type=ctype)
        container = InputAdapter.parse_container(case["container"])
        skus = InputAdapter.parse_cargo_list(case["manifest"])

        digests = []
        for _ in range(3):
            plan = solve_with_engine(container, skus, engine="v2", budget_s=2.5, seed=42)
            assert plan.score.is_valid is True
            assert plan.score.hard_violation_count == 0
            digests.append(_plan_digest(plan.placements))

        assert digests[0] == digests[1] == digests[2], f"{family} 连续 3 次运行哈希不一致"


def test_r3_composite_blocks_native_hard_constraints() -> None:
    """R3 约束内生复合块生成阶段即拦截全部违规组合：LIFO、竖放、重不压轻、支撑与承重。"""
    container = ContainerSpec("20GP", BoxDim(5.898, 2.352, 2.393), max_payload_kg=28000.0)
    base_s1 = CargoSKU(
        "BASE-S1", "Heavy Base S1", BoxDim(0.8, 0.8, 0.6), 30.0, QuantityPlan(required=12),
        stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=3, max_bearing_kg=100.0),
        cargo_class=CargoClass.HEAVY, unload_stop=1,
    )
    base_s2 = CargoSKU(
        "BASE-S2", "Heavy Base S2", BoxDim(0.8, 0.8, 0.6), 28.0, QuantityPlan(required=12),
        stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_stack_layers=3, max_bearing_kg=100.0),
        cargo_class=CargoClass.HEAVY, unload_stop=2,
    )
    disp_s2 = CargoSKU(
        "DISP-S2", "Upright Fragile Display", BoxDim(0.8, 0.3, 0.55), 8.0, QuantityPlan(required=10),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
        stacking_policy=StackingPolicy(allow_stacking_on_top=False, max_stack_layers=1),
        cargo_class=CargoClass.FRAGILE, unload_stop=2,
    )
    sku_map = {s.sku_id: s for s in (base_s1, base_s2, disp_s2)}
    rem = {s.sku_id: s.quantity.required for s in sku_map.values()}
    root = EMS(0.0, 0.0, 0.0, container.Lx, container.Ly, container.Lz)

    blocks = gen_blocks(
        rem, root, container, [], sku_map=sku_map, max_blocks=24,
        enable_composite=True, strict_tipping=True,
    )
    assert blocks, "应生成合法候选块"

    for blk in blocks:
        stops = {sku_map[it.sku_id].unload_stop for it in blk.items}
        assert len(stops) == 1, "复合块内不得混装不同 unload_stop"
        for it in blk.items:
            if it.sku_id == "DISP-S2":
                assert it.orientation.is_upright is True, "显示器件在块内必须严格竖放"
        # 逐块通过完整状态预检与独立硬约束门禁
        st = PlacementState(container, sku_map, rem)
        assert st.try_commit_block(root, blk, strict_tipping=True) is True
        rep = validate_plan_hard_constraints(container, st.placements, list(sku_map.values()))
        assert rep.is_valid is True and rep.total_hard_violations == 0


def test_r4_floor_first_outperforms_plain_greedy_on_mixed_floor_fragile() -> None:
    """R4 地板优先 2D 分解在必须落地禁顶叠 + 重货底座 + 多站混装上显著优于纯贪心且 0 违规。"""
    case = generate_case("multistop_and_long", seed=1051, container_type="40HQ")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    smap = {s.sku_id: s for s in skus}
    rem = {s.sku_id: s.quantity.required for s in skus}

    # 纯单策略贪心对照
    greedy_st = PlacementState(container, smap, rem)
    greedy_rollout(greedy_st, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=180, enable_composite=False)
    greedy_util = sum(p.volume for p in greedy_st.placements) / container.volume * 100.0

    # R4 地板优先 2D 分解
    ff_states = run_floor_first_candidates(container, smap, rem, rollout_max_steps=180)
    assert ff_states, "含落地锁定件与重货底座时必须产出地板优先候选"
    valid_ff = [s for s in ff_states if validate_plan_hard_constraints(container, s.placements, skus).is_valid]
    assert valid_ff, "地板优先候选必须 0 硬约束违规"
    best_ff_util = max(sum(p.volume for p in s.placements) / container.volume * 100.0 for s in valid_ff)
    assert best_ff_util >= greedy_util + 15.0, f"地板优先({best_ff_util:.2f}%)应显著优于纯贪心({greedy_util:.2f}%)"


def test_r2_id_beam_expands_widths_without_premature_stop() -> None:
    """R2 迭代加宽束搜索（1→2→4）在未满载货单上充分扩展且不劣于单次贪心，0 硬约束违规。"""
    case = generate_case("br_low", seed=1002, container_type="20GP")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    smap = {s.sku_id: s for s in skus}
    rem = {s.sku_id: s.quantity.required for s in skus}
    route = route_solver_config(container, skus, budget_s=3.0)
    assert route.beam_widths == (1, 2, 4)

    g_st = PlacementState(container, smap, rem)
    greedy_rollout(g_st, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=180, enable_composite=False)
    g_util = sum(p.volume for p in g_st.placements) / container.volume * 100.0

    cands = run_id_beam_search(container, smap, rem, route, seed=42)
    assert len(cands) >= 10, "迭代加宽束搜索应产出充足的前瞻候选，不得过早停滞"
    valid_utils = [
        sum(p.volume for p in st.placements) / container.volume * 100.0
        for _, _, st in cands
        if validate_plan_hard_constraints(container, st.placements, skus).is_valid
    ]
    assert valid_utils and max(valid_utils) >= g_util
