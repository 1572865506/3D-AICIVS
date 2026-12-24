"""
硬边界按类逐堵横墙构造器单元测试（Phase 2）。

验证：
1. 多品类大批量货单下，横墙构造器将同类 SKU 紧凑排成横墙（同类 X 跨度远小于整柜长），
   不出现纵向劈厢条带，且 100% 通过硬约束核验；
2. 不满柜（半柜/低载重占比）自动生成低重心平铺候选，显著降低最大堆高与倾覆风险；
3. 端到端 `solve_v2_construct` 集成横墙构造 + 尾墙退台后，0 硬违规且输出合格解。
"""
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.tail_stability import compute_industrial_metrics
from backend.solver_v2.engine.wall_planner import plan_wall_sequence
from backend.solver_v2.engine.wall_section import build_wall_section_candidates


def _std_40hq():
    return InputAdapter.parse_container(
        {"code": "40HQ", "inner": {"x": 12.03, "y": 2.35, "z": 2.69}, "maxPayloadKg": 28600.0}
    )


def _make_skus(specs):
    return InputAdapter.parse_cargo_list([
        {
            "sku": sid,
            "name": sid,
            "dimensions": {"length": x, "width": y, "height": z},
            "weightKg": weight,
            "quantity": qty,
            "isElastic": False,
        }
        for sid, x, y, z, qty, weight in specs
    ])


def test_wall_section_transverse_clustering_multi_sku():
    """多 SKU 满柜货单应按类逐堵横墙推进，同类 X 跨度远小于 12m 柜长，0 硬违规。"""
    c = _std_40hq()
    skus = _make_skus([
        ("SKU_A", 0.60, 0.55, 0.50, 80, 14.0),
        ("SKU_B", 0.50, 0.58, 0.44, 90, 12.0),
        ("SKU_C", 0.70, 0.45, 0.52, 70, 10.0),
        ("SKU_D", 0.55, 0.55, 0.42, 80, 11.0),
    ])
    sku_map = {s.sku_id: s for s in skus}
    init_rem = {s.sku_id: s.quantity.required for s in skus}

    cands = build_wall_section_candidates(c, sku_map, init_rem)
    assert len(cands) >= 1
    best = max(cands, key=lambda st: sum(p.volume for p in st.placements))
    hard = validate_plan_hard_constraints(c, best.placements, skus)
    assert hard.is_valid, f"wall_section hard violations: {hard.reasons}"

    metrics = compute_industrial_metrics(c, best.placements)
    assert metrics["weighted_sku_x_span_m"] < 4.0, f"expected compact walls, got {metrics}"
    assert metrics["wall_transverse_score"] >= 80.0


def test_partial_load_generates_low_profile_candidate():
    """不满柜（估填率 < 0.72）规划器应生成低重心平铺候选，显著降低车头堆高。"""
    c = _std_40hq()
    skus = _make_skus([
        ("HEAVY_A", 0.60, 0.55, 0.45, 48, 180.0),
        ("HEAVY_B", 0.55, 0.55, 0.45, 48, 180.0),
    ])
    sku_map = {s.sku_id: s for s in skus}
    init_rem = {s.sku_id: s.quantity.required for s in skus}

    plan = plan_wall_sequence(c, sku_map, init_rem, eff_lz=c.Lz)
    assert plan.is_partial_load is True
    assert len(plan.target_heights) == 2
    assert plan.target_heights[1][1] < c.Lz - 0.3

    cands = build_wall_section_candidates(c, sku_map, init_rem)
    assert len(cands) >= 2
    low_cand = cands[0]
    max_z = max(p.max_z for p in low_cand.placements)
    assert max_z <= plan.target_heights[1][1] + 0.02
    assert validate_plan_hard_constraints(c, low_cand.placements, skus).is_valid


def test_solve_v2_construct_end_to_end_with_wall_and_step_down():
    """端到端求解不满柜场景：同时启用横墙构造与货尾退台，0 硬违规且货尾倾覆列为 0。"""
    c = _std_40hq()
    skus = _make_skus([
        ("PART_A", 0.50, 0.55, 0.45, 40, 15.0),
        ("PART_B", 0.50, 0.55, 0.45, 32, 14.0),
    ])
    pls = solve_v2_construct(c, skus, budget_s=2.0, seed=42)
    assert len(pls) == 72  # 全部装入不丢箱
    hard = validate_plan_hard_constraints(c, pls, skus)
    assert hard.is_valid, f"end-to-end hard violations: {hard.reasons}"
    metrics = compute_industrial_metrics(c, pls)
    assert metrics["tail_tipping_risk_cols"] == 0, f"expected 0 tail risk cols, got {metrics}"


def test_wall_section_backfills_sparse_hetero_slice():
    """多 SKU 杂散货单触发切片回填与贴地扫尾后，应保持高密实度、极低隐蔽空洞且 0 硬违规。"""
    from backend.solver_v2.diagnostics.geometry_qa import compute_geometry_qa

    c = _std_40hq()
    specs = [(f"H{i:02d}", 0.45 + (i % 4) * 0.05, 0.30 + (i % 3) * 0.06, 0.35 + (i % 2) * 0.08, 45 + (i % 5) * 8, 9.0) for i in range(14)]
    skus = _make_skus(specs)
    sku_map = {s.sku_id: s for s in skus}
    init_rem = {s.sku_id: s.quantity.required for s in skus}

    cands = build_wall_section_candidates(c, sku_map, init_rem)
    assert len(cands) >= 1
    best = max(cands, key=lambda st: sum(p.volume for p in st.placements))
    hard = validate_plan_hard_constraints(c, best.placements, skus)
    assert hard.is_valid, f"hetero wall_section hard violations: {hard.reasons}"
    qa = compute_geometry_qa(c, best.placements)
    hidden_pct = (qa.get("cavities") or {}).get("hidden_void_pct_of_bbox", 99.0)
    metrics = compute_industrial_metrics(c, best.placements)
    assert hidden_pct < 2.5, f"unexpected hidden void pct: {hidden_pct}%"
    assert metrics["internal_cavity_ratio"] < 22.0, f"unexpectedly high cavity ratio: {metrics}"
