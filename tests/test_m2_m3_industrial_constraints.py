"""M2 工业现场工艺公差与作业安全约束 + M3 齐套绑定与货物隔离规则单元测试。

覆盖范围：
1. M2 顶部叉车净空（ContainerSpec.top_forklift_clearance_m）：解析、effective_cH、前置门禁与端到端高度上限；
2. M2 瓦楞箱水平鼓包公差（GeometryPolicy.bulge_xy_m）：解析、X/Y 膨胀碰撞包络、Z 向正常堆叠与净坐标无碰撞；
3. M2 重箱人工举高上限（HandlingPolicy.max_manual_lift_z_m / 欧美合规档）：解析、前置拒放 MANUAL_LIFT_HEIGHT_EXCEEDED 与端到端限高；
4. M3 货物隔离规则（segregation_tag / incompatible_tags / min_separation_m）：解析、对称邻域校验、INCOMPATIBLE_NEIGHBOR 拒放、零接触与端到端隔离；
5. M3 齐套绑定比例协同（kit_group_id / kit_unit_qty）：解析、planning/allocation.py 整套对齐、余量进入 unplaced 与中文 suggestions、单柜求解协同；
6. 零回归默认行为：未启用 M2/M3 字段时所有开关保持关闭且 cargo_profile 为 None。
"""
import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    BoxDim,
    CargoProfile,
    CargoSKU,
    ContainerSpec,
    GeometryPolicy,
    HandlingPolicy,
    PlacementPolicy,
    QuantityPlan,
)
from backend.solver_v2.planning.allocation import (
    align_kit_manifest,
    align_kit_quantities,
    manifest_for_quantities,
)
from backend.solver_v2.solver.unified_solver import UnifiedSolver


class TestM2TopForkliftClearance:
    """M2-1: 顶部叉车预留净空约束。"""

    def test_adapter_parses_top_forklift_clearance(self):
        c1 = InputAdapter.parse_container({"L": 12.0, "W": 2.35, "H": 2.69, "topForkliftClearanceM": 0.05})
        c2 = InputAdapter.parse_container({"L": 12.0, "W": 2.35, "H": 2.69, "top_forklift_clearance_m": 0.08})
        c3 = InputAdapter.parse_container({"L": 12.0, "W": 2.35, "H": 2.69})
        assert c1.top_forklift_clearance_m == pytest.approx(0.05)
        assert c2.top_forklift_clearance_m == pytest.approx(0.08)
        assert c3.top_forklift_clearance_m == pytest.approx(0.0)

    def test_precheck_and_solve_respect_top_forklift_clearance(self):
        container = ContainerSpec(
            code="TEST-CLEAR",
            inner_dim=BoxDim(4.0, 2.0, 2.0),
            max_payload_kg=10000.0,
            top_forklift_clearance_m=0.15,
        )
        solver = UnifiedSolver(container=container)
        assert solver.effective_cH == pytest.approx(1.85)
        assert solver.cH == pytest.approx(1.85)

        rej = {}
        # 箱顶 1.90m > effective_cH 1.85m，前置门禁必须拒绝
        ok = solver._check_candidate_validity_with_reason(
            {"sku_id": "BOX-H", "x": 0.0, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 1.90},
            [],
            rejection_counts=rej,
        )
        assert ok is False
        assert rej.get("OUT_OF_CONTAINER", 0) >= 1

        # 端到端求解：0.6m 高箱最多叠 3 层（1.80m <= 1.85m），绝不超过 1.85m
        cargo = InputAdapter.parse_cargo_list([
            {"sku": "CUBE", "name": "标准纸箱", "w": 0.5, "d": 0.5, "h": 0.6, "weight": 5.0, "quantity": 20}
        ])
        sol = solver.solve(cargo, time_budget=3.0)
        assert sol.placed_count > 0
        assert all(p.max_z <= 1.85 + 1e-4 for p in sol.placements)


class TestM2HorizontalBulgeTolerance:
    """M2-2: 瓦楞纸箱水平鼓包公差。"""

    def test_adapter_parses_bulge_flat_and_profile(self):
        skus = InputAdapter.parse_cargo_list([
            {"sku": "B1", "name": "瓦楞箱A", "w": 0.5, "d": 0.4, "h": 0.4, "weight": 8.0, "quantity": 2, "bulgeXyM": 0.02},
            {
                "sku": "B2",
                "name": "瓦楞箱B",
                "w": 0.5,
                "d": 0.4,
                "h": 0.4,
                "weight": 8.0,
                "quantity": 2,
                "cargoProfile": {"geometryPolicy": {"bulge_xy_m": 0.03}},
            },
        ])
        assert skus[0].cargo_profile.geometry_policy.bulge_xy_m == pytest.approx(0.02)
        assert skus[1].cargo_profile.geometry_policy.bulge_xy_m == pytest.approx(0.03)

    def test_bulge_expands_xy_collision_only_and_preserves_z_stacking(self):
        container = ContainerSpec(code="TEST-BULGE", inner_dim=BoxDim(4.0, 2.0, 2.0), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        solver._bulge_half_by_sku = {"B1": 0.01}  # bulge_xy_m = 0.02 -> 每侧 +0.01m
        solver._has_any_bulge = True
        solver._max_bulge_half_m = 0.01

        placed = [{"sku_id": "B1", "x": 0.0, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.4, "dz": 0.4}]
        solver._rebuild_spatial_index(placed)

        # 紧贴放置（x=0.50，间隙 0.00 < 0.02m）必须判碰撞
        cand_touch = {"sku_id": "B1", "x": 0.50, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.4, "dz": 0.4}
        assert solver._has_collision(cand_touch, placed) is True

        # 留足鼓包裕量（x=0.52，间隙 0.02m == 0.01+0.01）不碰撞
        cand_clear = {"sku_id": "B1", "x": 0.52, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.4, "dz": 0.4}
        assert solver._has_collision(cand_clear, placed) is False

        # 正上方堆叠（z=0.40）Z 向不膨胀，不误报碰撞
        cand_top = {"sku_id": "B1", "x": 0.0, "y": 0.0, "z": 0.40, "dx": 0.5, "dy": 0.4, "dz": 0.4}
        assert solver._has_collision(cand_top, placed) is False


class TestM2ManualLiftHeightLimit:
    """M2-3: 重箱人工举高上限拦截。"""

    def test_adapter_and_precheck_manual_lift_height(self):
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "HEAVY-1",
                "name": "重型电机箱",
                "w": 0.5,
                "d": 0.5,
                "h": 0.4,
                "weight": 22.0,
                "quantity": 8,
                "maxManualLiftZM": 0.50,
            }
        ])
        assert skus[0].cargo_profile.handling_policy.max_manual_lift_z_m == pytest.approx(0.50)

        container = ContainerSpec(code="TEST-LIFT", inner_dim=BoxDim(3.0, 2.0, 2.0), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        tensors = solver._convert_cargo_skus_to_tensors(skus)
        solver._sku_tensor_map = {t.sku_id: t for t in tensors}

        rej = {}
        # z=0.80 > max_manual_lift_z_m=0.50 -> 前置直接拒放 MANUAL_LIFT_HEIGHT_EXCEEDED
        ok = solver._check_candidate_validity_with_reason(
            {"sku_id": "HEAVY-1", "x": 0.0, "y": 0.0, "z": 0.80, "dx": 0.5, "dy": 0.5, "dz": 0.4},
            [{"sku_id": "HEAVY-1", "x": 0.0, "y": 0.0, "z": 0.40, "dx": 0.5, "dy": 0.5, "dz": 0.4}],
            rejection_counts=rej,
        )
        assert ok is False
        assert rej.get("MANUAL_LIFT_HEIGHT_EXCEEDED", 0) == 1

        # 端到端求解：所有 HEAVY-1 箱底 z 均不超过 0.50m
        sol = solver.solve(skus, time_budget=3.0)
        assert sol.placed_count > 0
        assert all(p.position.z <= 0.50 + 1e-4 for p in sol.placements)

    def test_eu_us_compliance_option_enforces_heavy_lift_cap(self):
        skus = InputAdapter.parse_cargo_list([
            {"sku": "H-EU", "name": "五金件", "w": 0.5, "d": 0.5, "h": 0.5, "weight": 20.0, "quantity": 12}
        ])
        container = ContainerSpec(code="TEST-EU", inner_dim=BoxDim(2.0, 1.5, 2.5), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        sol = solver.solve(skus, options={"eu_us_compliance": True, "max_manual_lift_z_m": 0.60}, time_budget=3.0)
        assert sol.placed_count > 0
        assert all(p.position.z <= 0.60 + 1e-4 for p in sol.placements)


class TestM3SegregationConstraints:
    """M3-1: 货物隔离规则（对称校验 + 零接触/最小净距）。"""

    def test_adapter_parses_segregation_fields(self):
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "CHEM-1",
                "name": "清洗剂",
                "w": 0.5,
                "d": 0.5,
                "h": 0.5,
                "weight": 10.0,
                "quantity": 2,
                "segregationTag": "chemical",
                "incompatibleTags": ["food", "cosmetic"],
                "minSeparationM": 0.12,
            },
            {
                "sku": "FOOD-1",
                "name": "零食礼盒",
                "w": 0.5,
                "d": 0.5,
                "h": 0.5,
                "weight": 6.0,
                "quantity": 2,
                "cargoProfile": {"handlingPolicy": {"segregationTag": "FOOD"}},
            },
        ])
        hp_chem = skus[0].cargo_profile.handling_policy
        hp_food = skus[1].cargo_profile.handling_policy
        assert hp_chem.segregation_tag == "CHEMICAL"
        assert hp_chem.incompatible_tags == ("FOOD", "COSMETIC")
        assert hp_chem.min_separation_m == pytest.approx(0.12)
        assert hp_food.segregation_tag == "FOOD"
        assert hp_food.incompatible_tags == ()

    def test_symmetric_segregation_gate_and_separation_distance(self):
        container = ContainerSpec(code="TEST-SEG", inner_dim=BoxDim(4.0, 2.0, 2.0), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        # 仅 CHEM-1 声明排斥 FOOD，FOOD-1 未显式声明 incompatible_tags -> 对称校验双方均拦截
        solver._segregation_by_sku = {
            "CHEM-1": ("CHEMICAL", frozenset({"FOOD"}), 0.10),
            "FOOD-1": ("FOOD", frozenset(), 0.05),
        }
        solver._has_any_segregation = True
        solver._max_segregation_sep_m = 0.10

        placed_chem = [{"sku_id": "CHEM-1", "x": 0.0, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5}]
        solver._rebuild_spatial_index(placed_chem)

        # 距离 0.04m < 0.10m -> FOOD-1 靠近 CHEM-1 必须被对称拦截
        rej = {}
        ok_close = solver._check_candidate_validity_with_reason(
            {"sku_id": "FOOD-1", "x": 0.54, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5},
            placed_chem,
            rejection_counts=rej,
        )
        assert ok_close is False
        assert rej.get("INCOMPATIBLE_NEIGHBOR", 0) == 1

        # 距离 0.12m >= 0.10m -> 放行
        ok_far = solver._check_candidate_validity_with_reason(
            {"sku_id": "FOOD-1", "x": 0.62, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5},
            placed_chem,
            rejection_counts={},
        )
        assert ok_far is True

    def test_zero_contact_when_min_separation_zero(self):
        container = ContainerSpec(code="TEST-ZERO-CONTACT", inner_dim=BoxDim(4.0, 2.0, 2.0), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        solver._segregation_by_sku = {
            "A": ("MAGNET", frozenset({"SENSITIVE"}), 0.0),
            "B": ("SENSITIVE", frozenset(), 0.0),
        }
        solver._has_any_segregation = True
        solver._max_segregation_sep_m = 0.0

        placed = [{"sku_id": "A", "x": 0.0, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5}]
        solver._rebuild_spatial_index(placed)

        # 面接触（gap = 0.0）必须拒绝
        assert solver._check_segregation_constraints(
            {"sku_id": "B", "x": 0.5, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5},
            placed,
        ) is False
        # 离开 0.01m 即放行
        assert solver._check_segregation_constraints(
            {"sku_id": "B", "x": 0.51, "y": 0.0, "z": 0.0, "dx": 0.5, "dy": 0.5, "dz": 0.5},
            placed,
        ) is True


class TestM3KitRatioAllocation:
    """M3-2: 齐套绑定（Kit Ratio）整套配额协同与余量建议。"""

    def test_adapter_parses_kit_fields(self):
        skus = InputAdapter.parse_cargo_list([
            {"sku": "HOST", "name": "主机", "w": 0.5, "d": 0.4, "h": 0.4, "weight": 8.0, "quantity": 5, "kitGroupId": "KIT-A", "kitUnitQty": 1},
            {"sku": "ACC", "name": "配件包", "w": 0.3, "d": 0.3, "h": 0.3, "weight": 3.0, "quantity": 7, "kit_group_id": "KIT-A", "kit_unit_qty": 2},
        ])
        assert skus[0].cargo_profile.placement_policy.kit_group_id == "KIT-A"
        assert skus[0].cargo_profile.placement_policy.kit_unit_qty == 1
        assert skus[1].cargo_profile.placement_policy.kit_group_id == "KIT-A"
        assert skus[1].cargo_profile.placement_policy.kit_unit_qty == 2

    def test_align_kit_quantities_1_to_2_ratio_and_leftovers(self):
        skus = InputAdapter.parse_cargo_list([
            {"sku": "HOST", "name": "主机", "w": 0.5, "d": 0.4, "h": 0.4, "weight": 8.0, "quantity": 5, "kitGroupId": "KIT-1", "kitUnitQty": 1},
            {"sku": "ACC", "name": "配件", "w": 0.3, "d": 0.3, "h": 0.3, "weight": 3.0, "quantity": 7, "kitGroupId": "KIT-1", "kitUnitQty": 2},
            {"sku": "FREE", "name": "散件", "w": 0.4, "d": 0.4, "h": 0.4, "weight": 4.0, "quantity": 4},
        ])
        aligned, unplaced, suggestions = align_kit_quantities(skus, {"HOST": 5, "ACC": 7, "FREE": 4})
        # K = min(5 // 1, 7 // 2) = 3 套 -> HOST=3, ACC=6; 余量 HOST=2, ACC=1
        assert aligned == {"HOST": 3, "ACC": 6, "FREE": 4}
        assert unplaced == {"HOST": 2, "ACC": 1}
        assert len(suggestions) == 1
        assert "KIT-1" in suggestions[0]
        assert "3 套" in suggestions[0]
        assert "HOST" in suggestions[0] and "ACC" in suggestions[0]

        sub_manifest = manifest_for_quantities(skus, {"HOST": 5, "ACC": 7, "FREE": 4})
        sub_qty = {s.sku_id: s.quantity.required for s in sub_manifest}
        assert sub_qty == {"HOST": 3, "ACC": 6, "FREE": 4}

    def test_single_container_solver_aligns_kit_ratio(self):
        skus = InputAdapter.parse_cargo_list([
            {"sku": "KIT-M", "name": "主机", "w": 0.5, "d": 0.4, "h": 0.4, "weight": 6.0, "quantity": 3, "kitGroupId": "SET-9", "kitUnitQty": 1},
            {"sku": "KIT-S", "name": "从机", "w": 0.4, "d": 0.4, "h": 0.4, "weight": 4.0, "quantity": 5, "kitGroupId": "SET-9", "kitUnitQty": 2},
        ])
        container = ContainerSpec(code="TEST-KIT", inner_dim=BoxDim(4.0, 2.0, 2.0), max_payload_kg=10000.0)
        solver = UnifiedSolver(container=container)
        sol = solver.solve(skus, time_budget=3.0)
        counts = {}
        for p in sol.placements:
            counts[p.sku_id] = counts.get(p.sku_id, 0) + 1
        # 3 & 5 按 1:2 对齐为 2 套 -> 2 & 4，余量各 1 件
        assert counts.get("KIT-M", 0) == 2
        assert counts.get("KIT-S", 0) == 4
        assert solver._kit_unplaced == {"KIT-M": 1, "KIT-S": 1}
        assert sol.unplaced_count == 2
        assert len(solver._kit_suggestions) == 1
        assert "SET-9" in solver._kit_suggestions[0]


class TestZeroRegressionDefaults:
    """零回归守卫：未启用 M2/M3 字段时所有默认值为 0/None/()，不合成多余 CargoProfile。"""

    def test_defaults_when_unconfigured(self):
        container = InputAdapter.parse_container({"L": 12.032, "W": 2.352, "H": 2.698})
        assert container.top_forklift_clearance_m == 0.0
        skus = InputAdapter.parse_cargo_list([
            {"sku": "STD-1", "name": "标准纸箱", "w": 0.5, "d": 0.4, "h": 0.3, "weight": 5.0, "quantity": 10}
        ])
        assert skus[0].cargo_profile is None
        solver = UnifiedSolver(container=container)
        assert solver.effective_cH == pytest.approx(2.698)
        assert solver._has_any_bulge is False
        assert solver._has_any_segregation is False
        aligned, unplaced, suggestions = align_kit_manifest(skus)
        assert len(aligned) == 1 and aligned[0].quantity.required == 10
        assert unplaced == {}
        assert suggestions == []
