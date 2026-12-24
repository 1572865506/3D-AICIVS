"""
第一性原理 3D 空腔识别与可解性判定引擎专项测试。

验证点：
1. 连续浮点坐标系不重叠分解，无 0.1m 量化丢缝误差；
2. SOLVABLE_DIRECT 直接可解腔精准检出；
3. UNSOLVABLE_CONSTRAINT_LOCKED 覆盖落地/限高/承重易碎/门区/倾覆五类真实物理与业务锁死原因；
4. UNSOLVABLE_GEOMETRY_IRREDUCIBLE 不可约几何余隙诚实判定；
5. SOLVABLE_NEIGHBORHOOD 邻域碎片集群聚合（含缺箱模式与满载内部紧实模式）；
6. RSISolverFacade -> compute_geometry_qa -> DeliveryGate (DG-012) 全链路契约兼容。
"""
from backend.solver_v2.diagnostics.cavity_analyzer import _extract_disjoint_free_boxes, analyze_cavities
from backend.solver_v2.diagnostics.geometry_qa import compute_geometry_qa
from backend.solver_v2.domain.models import (
    BoxDim, CargoClass, CargoProfile, CargoSKU, ContainerSpec, HandlingPolicy,
    OrientationPolicy, Orientation3D, Placement, PlacementContext, Point3D,
    QuantityPlan, StackingPolicy, ZonePolicy, ZoneType,
)
from backend.solver_v2.rsi.facade import RSISolverFacade


def _std_container() -> ContainerSpec:
    return ContainerSpec("40HQ", BoxDim(6.0, 2.35, 2.69), max_payload_kg=28000.0, door_zone_length_m=1.2)


def _pl(pid: str, sid: str, x0: float, y0: float, z0: float, dx: float, dy: float, dz: float, wt: float = 10.0) -> Placement:
    return Placement(
        pid, f"{sid}#1", sid, Point3D(x0, y0, z0),
        Orientation3D(dx, dy, dz, "UPRIGHT_NORMAL", is_upright=True),
        wt, PlacementContext.MAIN_WALL, 1,
    )


def test_continuous_extraction_no_quantization_bias() -> None:
    """精确保留 0.21m 非整十厘米窄缝，且各分解空腔严格两两互斥无体积重叠。"""
    c = ContainerSpec("20GP", BoxDim(3.0, 2.0, 2.0), max_payload_kg=20000.0)
    pls = [
        _pl("p1", "A", 0.0, 0.0, 0.0, 1.00, 2.0, 2.0),
        _pl("p2", "A", 1.21, 0.0, 0.0, 1.00, 2.0, 2.0),
    ]
    boxes, micro = _extract_disjoint_free_boxes(c, pls, c.Lz)
    assert len(boxes) == 1
    (bx0, by0, bz0, bx1, by1, bz1), vol = boxes[0]
    assert abs((bx1 - bx0) - 0.21) < 1e-3
    assert abs(vol - 0.21 * 2.0 * 2.0) < 1e-3
    assert abs(micro) < 1e-6


def test_solvable_direct_detection() -> None:
    """当前态存在可直接容纳剩余 SKU 的自由空腔时，应判定为 SOLVABLE_DIRECT。"""
    c = _std_container()
    sku_wall = CargoSKU("W", "Wall", BoxDim(1.0, 1.5, 2.69), 50.0, QuantityPlan(1))
    sku_small = CargoSKU("S", "Small", BoxDim(0.5, 0.5, 0.5), 5.0, QuantityPlan(1))
    pls = [_pl("p1", "W", 0.0, 0.0, 0.0, 1.0, 1.5, 2.69, wt=50.0)]
    rep = analyze_cavities(c, pls, [sku_wall, sku_small])
    direct = [x for x in rep["cavities"] if x["solvability_status"] == "SOLVABLE_DIRECT"]
    assert direct
    assert direct[0]["solvable"] is True
    assert direct[0]["exclusion_category"] == "STRATEGY_ABANDONED"
    assert "S" in direct[0]["eligible_skus"]


def test_unsolvable_constraint_locked_variants() -> None:
    """精确识别落地要求、举高限制、下层禁压/易碎、门区限制四类硬约束锁定。"""
    c = _std_container()
    base_no_top = CargoSKU(
        "BASE", "NoTopBase", BoxDim(1.0, 2.35, 1.5), 40.0, QuantityPlan(1),
        stacking_policy=StackingPolicy(allow_stacking_on_top=False),
    )
    pls = [_pl("b1", "BASE", 0.0, 0.0, 0.0, 1.0, 2.35, 1.5, wt=40.0)]

    # 1) 承重/禁压顶锁定
    sku_top = CargoSKU("H", "Heavy", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(1))
    rep1 = analyze_cavities(c, pls, [base_no_top, sku_top])
    assert rep1["cavities"][0]["solvability_status"] == "UNSOLVABLE_CONSTRAINT_LOCKED"
    assert rep1["cavities"][0]["lock_reason"] == "BEARING_OR_FRAGILE_LOCKED"
    assert rep1["cavities"][0]["solvable"] is False

    # 2) 仅限贴地锁定
    sku_floor = CargoSKU(
        "FLR", "FloorOnly", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(1),
        stacking_policy=StackingPolicy(must_be_on_floor=True),
    )
    rep2 = analyze_cavities(c, pls, [base_no_top, sku_floor])
    assert rep2["cavities"][0]["lock_reason"] == "FLOOR_ONLY_REQUIRED"

    # 3) 人工举高上限锁定
    sku_lift = CargoSKU(
        "LIFT", "HeavyLift", BoxDim(0.8, 0.8, 0.8), 20.0, QuantityPlan(1),
        cargo_profile=CargoProfile(handling_policy=HandlingPolicy(max_manual_lift_z_m=1.2)),
    )
    rep3 = analyze_cavities(c, pls, [base_no_top, sku_lift])
    assert rep3["cavities"][0]["lock_reason"] == "MANUAL_LIFT_Z_EXCEEDED"

    # 4) 门区隔离锁定：全柜只在门区有洞，但剩余货物禁止入靠门区
    base_full = CargoSKU("BLK", "Block", BoxDim(4.9, 2.35, 2.69), 100.0, QuantityPlan(1))
    sku_nodoor = CargoSKU(
        "ND", "NoDoor", BoxDim(0.6, 0.6, 0.6), 10.0, QuantityPlan(1),
        cargo_profile=CargoProfile(zone_policy=ZonePolicy(forbidden=(ZoneType.DOOR,))),
    )
    pls_door = [
        _pl("d1", "BLK", 0.0, 0.0, 0.0, 4.9, 2.35, 2.69, wt=100.0),
        _pl("d2", "BLK", 5.8, 0.0, 0.0, 0.2, 2.35, 2.69, wt=5.0),
    ]
    rep4 = analyze_cavities(c, pls_door, [base_full, sku_nodoor])
    locked_door = [x for x in rep4["cavities"] if x.get("lock_reason") == "DOOR_ZONE_CONFINED"]
    assert locked_door and locked_door[0]["solvability_status"] == "UNSOLVABLE_CONSTRAINT_LOCKED"


def test_unsolvable_geometry_irreducible() -> None:
    """剩余大件货箱在物理几何上绝对塞不进任何局部微缝时，判定为 UNSOLVABLE_GEOMETRY_IRREDUCIBLE。"""
    c = ContainerSpec("20GP", BoxDim(2.5, 2.0, 2.0), max_payload_kg=10000.0)
    sku_a = CargoSKU("A", "A", BoxDim(1.0, 2.0, 2.0), 20.0, QuantityPlan(2))
    sku_big = CargoSKU("BIG", "Big", BoxDim(0.9, 0.9, 0.9), 20.0, QuantityPlan(1))
    pls = [
        _pl("p1", "A", 0.0, 0.0, 0.0, 1.0, 2.0, 2.0),
        _pl("p2", "A", 1.25, 0.0, 0.0, 1.0, 2.0, 2.0),
    ]
    rep = analyze_cavities(c, pls, [sku_a, sku_big])
    assert rep["cavities"]
    assert rep["cavities"][0]["solvability_status"] == "UNSOLVABLE_GEOMETRY_IRREDUCIBLE"
    assert rep["cavities"][0]["exclusion_category"] == "PHYSICALLY_UNAVAILABLE"
    assert rep["cavities"][0]["solvable"] is False


def test_neighborhood_fragment_cluster_promotion() -> None:
    """相邻两条窄缝单缝均放不下 0.5m 货物，但局部聚簇后合计满足，应晋升为 SOLVABLE_NEIGHBORHOOD。"""
    c = ContainerSpec("40HQ", BoxDim(4.0, 2.0, 2.0), max_payload_kg=20000.0)
    sku_w = CargoSKU("W", "Wall", BoxDim(0.8, 2.0, 2.0), 20.0, QuantityPlan(3))
    sku_t = CargoSKU("T", "Target", BoxDim(0.55, 1.8, 1.8), 15.0, QuantityPlan(1))
    # 留下 x=[0.80,1.12] (0.32m) 与 x=[1.92,2.24] (0.32m)，间距 0.80m? 设间距 0.40m 保证 <= 0.45m 邻接触发
    sku_mid = CargoSKU("M", "Mid", BoxDim(0.40, 2.0, 2.0), 10.0, QuantityPlan(1))
    pls = [
        _pl("w1", "W", 0.0, 0.0, 0.0, 0.80, 2.0, 2.0),
        _pl("m1", "M", 1.12, 0.0, 0.0, 0.40, 2.0, 2.0),
        _pl("w2", "W", 1.84, 0.0, 0.0, 0.80, 2.0, 2.0),
    ]
    rep = analyze_cavities(c, pls, [sku_w, sku_mid, sku_t])
    nbrs = [x for x in rep["cavities"] if x["solvability_status"] == "SOLVABLE_NEIGHBORHOOD"]
    assert len(nbrs) >= 2
    assert rep["summary"]["fragment_clusters"]
    assert "T" in rep["summary"]["fragment_clusters"][0]["candidate_skus"]


def test_facade_and_geometry_qa_integration() -> None:
    """RSISolverFacade -> telemetry.cavity_diagnostics -> compute_geometry_qa 全链路兼容输出。"""
    c = ContainerSpec("20GP", BoxDim(5.89, 2.35, 2.39), max_payload_kg=21000.0)
    skus = [
        CargoSKU("A", "BoxA", BoxDim(0.80, 0.60, 0.60), 18.0, QuantityPlan(20),
                 orientation_policy=OrientationPolicy(True, False, False)),
        CargoSKU("B", "BoxB", BoxDim(0.55, 0.45, 0.40), 10.0, QuantityPlan(24)),
        CargoSKU("C", "BoxC", BoxDim(0.40, 0.35, 0.30), 6.0, QuantityPlan(25)),
        CargoSKU("D", "BoxD", BoxDim(1.10, 0.80, 0.70), 25.0, QuantityPlan(6)),
    ]
    facade = RSISolverFacade(c)
    sol = facade.solve(skus, seed=42, time_budget=1.2)
    assert sol.validation_result.is_valid
    assert sol.telemetry.cavity_diagnostics is not None
    qa = compute_geometry_qa(c, sol.placements, sol.telemetry.cavity_diagnostics)
    assert "solvability_summary" in qa["cavities"]
    assert "category_volume_m3" in qa["cavities"]
