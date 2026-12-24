"""
商用/工业级 SKU 装柜规则语义引擎单元测试。

覆盖范围：
1. 竖装精密电子（显示器/一体机/便携屏/液晶/电视/面板等）默认禁止平放与侧放；
2. 出厂平装扁箱（b.z <= b.y）保持最矮平放态，禁止侧立翻转；
3. 易碎玻璃/液晶屏防重压保护（max_bearing_kg 与 forbidden_above_categories），且避免不可上压孤岛；
4. 重货高密度分级（CargoClass.HEAVY），同时不误伤可正常自堆叠的大尺寸显示器；
5. 中英文装柜备注全覆盖（朝向、堆叠、底层、承重、区域）；
6. 用户显式 allowFlat=True / allowedOrientation / 备注覆盖权；
7. 规则完全基于通用工业语义，与 SKU ID 无关。
"""
import pytest

from backend.solver_v2.api.adapter import InputAdapter, InputNormalizer
from backend.solver_v2.domain.models import (
    CargoClass,
    PackingRole,
    ZoneType,
)


class TestMonitorAndPrecisionOrientationRules:
    """精密显示器/屏幕/一体机与平装扁箱朝向规则。"""

    @pytest.mark.parametrize("name,w,d,h", [
        ("21.5寸 显示器 BG (DA)", 0.553, 0.08, 0.355),
        ("34寸显示器 MX340 (DA)", 0.978, 0.188, 0.488),
        ("27寸显示器 2886A (DA)", 0.68, 0.122, 0.44),
        ("21.5寸一体机整机 带键盘鼠标", 0.56, 0.145, 0.41),
        ("19寸一体机整机", 0.495, 0.145, 0.41),
        ("19寸 显示器 BG (DA)", 0.488, 0.08, 0.336),
        ("15.6寸便携屏", 0.42, 0.12, 0.30),
        ("55寸智能电视面板", 1.25, 0.16, 0.78),
        ("27-inch Gaming Monitor", 0.68, 0.14, 0.45),
        ("Industrial LCD Display Screen", 0.60, 0.15, 0.42),
    ])
    def test_upright_precision_display_forbids_flat_and_side(self, name, w, d, h):
        """竖装精密显示设备默认严禁平放和侧放，防止压碎屏幕。"""
        ori = InputNormalizer.parse_orientation_policy({
            "name": name,
            "w": w,
            "d": d,
            "h": h,
            "requirement": "封柜门",
        })
        assert ori.allow_upright is True
        assert ori.allow_flat is False
        assert ori.allow_side is False

    @pytest.mark.parametrize("name,w,d,h", [
        ("32寸智能显示器 (DA)", 0.833, 0.53, 0.23),
        ("23.8寸摄像头显示器", 0.595, 0.38, 0.15),
        ("15.6寸 双屏便携屏", 0.431, 0.422, 0.281),
        ("普通扁平配件箱", 0.60, 0.45, 0.20),
    ])
    def test_factory_flat_box_forbids_side_tilting(self, name, w, d, h):
        """出厂即为平装扁箱（b.z <= b.y），默认保持最矮平放态，禁止侧立。"""
        ori = InputNormalizer.parse_orientation_policy({
            "name": name,
            "w": w,
            "d": d,
            "h": h,
            "requirement": "放中间",
        })
        assert ori.allow_upright is True
        assert ori.allow_flat is False
        assert ori.allow_side is False

    def test_standard_non_fragile_upright_carton_keeps_flat_option(self):
        """普通非精密非易碎标准纸箱（b.z > b.y）仍默认允许平放以利用顶部余量。"""
        ori = InputNormalizer.parse_orientation_policy({
            "name": "普通日用百货纸箱",
            "w": 0.50,
            "d": 0.30,
            "h": 0.40,
            "requirement": "放中间",
        })
        assert ori.allow_upright is True
        assert ori.allow_flat is True
        assert ori.allow_side is False

    def test_explicit_allow_flat_overrides_precision_default(self):
        """用户显式 allowFlat=True 或备注“允许平放/必须平放”拥有最高覆盖权。"""
        # 1. 结构化字段 allowFlat=True
        ori1 = InputNormalizer.parse_orientation_policy({
            "name": "27寸显示器 2886A (DA)",
            "w": 0.68,
            "d": 0.122,
            "h": 0.44,
            "allowFlat": True,
        })
        assert ori1.allow_upright is True
        assert ori1.allow_flat is True

        # 2. 备注“允许平放”
        ori2 = InputNormalizer.parse_orientation_policy({
            "name": "21.5寸一体机整机",
            "w": 0.56,
            "d": 0.145,
            "h": 0.41,
            "requirement": "放中间; 允许平放",
        })
        assert ori2.allow_upright is True
        assert ori2.allow_flat is True

        # 3. 备注“必须平放”
        ori3 = InputNormalizer.parse_orientation_policy({
            "name": "19寸显示器",
            "w": 0.488,
            "d": 0.08,
            "h": 0.336,
            "requirement": "必须平放",
        })
        assert ori3.allow_upright is False
        assert ori3.allow_flat is True
        assert ori3.allow_side is False

        # 4. keepUpright=True 严格互锁
        ori4 = InputNormalizer.parse_orientation_policy({
            "name": "27寸显示器",
            "w": 0.68,
            "d": 0.122,
            "h": 0.44,
            "allowFlat": True,
            "keepUpright": True,
        })
        assert ori4.allow_upright is True
        assert ori4.allow_flat is False
        assert ori4.allow_side is False


class TestFragileAndHeavyCargoRules:
    """易碎玻璃防重压与重货底层承重分级。"""

    def test_glass_panel_bearing_protection_without_island_regression(self):
        """玻璃/液晶屏自动配置顶面承重上限与禁止重货压顶，同时保持可自堆叠避免孤岛。"""
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "CUSTOM-GLASS-A",
                "name": "19寸液晶屏 / 19寸液晶屏玻璃",
                "w": 0.49,
                "d": 0.28,
                "h": 0.35,
                "weight": 15.5,
                "quantity": 22,
                "requirement": "放中间",
            }
        ])
        sku = skus[0]
        assert sku.cargo_class == CargoClass.FRAGILE
        assert sku.orientation_policy.allow_flat is False
        assert sku.stacking_policy.allow_stacking_on_top is True
        assert sku.stacking_policy.stack_on_self is True
        assert sku.stacking_policy.max_bearing_kg is not None
        assert 20.0 <= sku.stacking_policy.max_bearing_kg <= 40.0
        assert CargoClass.HEAVY in sku.stacking_policy.forbidden_above_categories

    def test_explicit_max_bearing_overrides_glass_default(self):
        """用户显式提供 maxBearingKg 时优先使用用户配置。"""
        policy = InputNormalizer.parse_stacking_policy({
            "name": "钢化玻璃面板",
            "weight": 10.0,
            "maxBearingKg": 12.5,
        })
        assert policy.max_bearing_kg == pytest.approx(12.5)

    def test_heavy_cargo_classification_and_monitor_non_interference(self):
        """重货高密度分类正确，且不误伤需正常自堆叠的 20.8kg 32寸智能显示器。"""
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "RAND-01",
                "name": "电源线",
                "w": 0.48,
                "d": 0.31,
                "h": 0.34,
                "weight": 25.5,
                "quantity": 10,
                "requirement": "放中间",
            },
            {
                "sku": "RAND-02",
                "name": "电源",
                "w": 0.43,
                "d": 0.41,
                "h": 0.19,
                "weight": 15.5,
                "quantity": 50,
                "requirement": "放中间",
            },
            {
                "sku": "RAND-03",
                "name": "电源线 (小箱)",
                "w": 0.18,
                "d": 0.18,
                "h": 0.34,
                "weight": 5.5,
                "quantity": 1,
                "requirement": "放中间",
            },
            {
                "sku": "RAND-04",
                "name": "32寸智能显示器 (DA)",
                "w": 0.833,
                "d": 0.53,
                "h": 0.23,
                "weight": 20.8,
                "quantity": 100,
                "requirement": "放中间",
            },
            {
                "sku": "RAND-05",
                "name": "高密度工业备件箱",
                "w": 0.40,
                "d": 0.35,
                "h": 0.35,
                "weight": 30.0,
                "quantity": 12,
                "requirement": "放中间",
            },
        ])
        by_name = {s.name: s for s in skus}

        # 电源线 25.5kg & 电源 15.5kg & 高密度备件 30kg -> HEAVY
        assert by_name["电源线"].cargo_class == CargoClass.HEAVY
        assert by_name["电源"].cargo_class == CargoClass.HEAVY
        assert by_name["高密度工业备件箱"].cargo_class == CargoClass.HEAVY

        # 小箱 5.5kg -> STANDARD
        assert by_name["电源线 (小箱)"].cargo_class == CargoClass.STANDARD

        # 32寸智能显示器 20.8kg 100箱 -> FRAGILE，允许正常自堆叠且不强制贴地
        smart_mon = by_name["32寸智能显示器 (DA)"]
        assert smart_mon.cargo_class == CargoClass.FRAGILE
        assert smart_mon.stacking_policy.must_be_on_floor is False
        assert smart_mon.stacking_policy.allow_stacking_on_top is True
        assert smart_mon.stacking_policy.stack_on_self is True
        assert CargoClass.HEAVY in smart_mon.stacking_policy.forbidden_above_categories


class TestBilingualRequirementParsing:
    """中英文装柜备注规则全覆盖。"""

    @pytest.mark.parametrize("text,expected_zone,expected_role", [
        ("放柜尾", ZoneType.REAR, PackingRole.FOUNDATION),
        ("放最里面", ZoneType.REAR, PackingRole.FOUNDATION),
        ("放柜子最里面", ZoneType.REAR, PackingRole.FOUNDATION),
        ("rear wall only", ZoneType.REAR, PackingRole.FOUNDATION),
        ("封柜门", ZoneType.DOOR, PackingRole.DOOR_SEAL),
        ("放门口; 可以减少点", ZoneType.DOOR, PackingRole.DOOR_SEAL),
        ("near door", ZoneType.DOOR, PackingRole.DOOR_SEAL),
        ("放中间", ZoneType.MIDDLE, PackingRole.MAIN_WALL),
        ("middle section", ZoneType.MIDDLE, PackingRole.MAIN_WALL),
    ])
    def test_zone_and_roles_bilingual(self, text, expected_zone, expected_role):
        zone, roles = InputNormalizer.parse_zone_and_roles(text)
        assert zone == expected_zone
        assert expected_role in roles

    @pytest.mark.parametrize("text", [
        "不可平放",
        "仅竖放",
        "不可侧放",
        "禁止平放; 向上",
        "upright only",
        "no flat",
        "do not lay flat",
        "this side up",
    ])
    def test_orientation_upright_text_bilingual(self, text):
        ori = InputNormalizer.parse_orientation_policy({
            "name": "普通纸箱",
            "w": 0.50,
            "d": 0.30,
            "h": 0.40,
            "requirement": text,
        })
        assert ori.allow_upright is True
        assert ori.allow_flat is False
        assert ori.allow_side is False

    def test_stacking_text_rules_bilingual(self):
        # 1. 禁止压顶
        p1 = InputNormalizer.parse_stacking_policy({"name": "精密件", "requirement": "禁止压顶"})
        assert p1.allow_stacking_on_top is False
        assert p1.stack_on_self is False

        # 2. 不可叠放
        p2 = InputNormalizer.parse_stacking_policy({"name": "设备箱", "requirement": "不可叠放"})
        assert p2.allow_stacking_on_top is False
        assert p2.stack_on_self is False
        assert p2.max_stack_layers == 1

        # 3. 仅放底层 / 必须贴地
        p3 = InputNormalizer.parse_stacking_policy({"name": "重型底座", "requirement": "仅放底层"})
        assert p3.must_be_on_floor is True
        p4 = InputNormalizer.parse_stacking_policy({"name": "重型底座", "requirement": "必须贴地"})
        assert p4.must_be_on_floor is True

        # 4. 英文规则与限高 N 层
        p5 = InputNormalizer.parse_stacking_policy({
            "name": "Battery Pack",
            "requirement": "floor only; do not stack on top; max 2 layers",
        })
        assert p5.must_be_on_floor is True
        assert p5.allow_stacking_on_top is False
        assert p5.max_stack_layers == 2
        assert p5.stack_on_self is True

        p6 = InputNormalizer.parse_stacking_policy({
            "name": "Carton",
            "requirement": "最多叠3层",
        })
        assert p6.max_stack_layers == 3

        p7 = InputNormalizer.parse_stacking_policy({
            "name": "Carton",
            "requirement": "do not stack",
        })
        assert p7.allow_stacking_on_top is False
        assert p7.stack_on_self is False
        assert p7.max_stack_layers == 1


class TestNoSkuIdHardcoding:
    """严禁按 SKU ID 硬编码：任意 SKU ID 替换后规则输出必须完全一致。"""

    def test_identical_policy_regardless_of_sku_id(self):
        item_a = {
            "sku": "SKU-02",
            "name": "21.5寸 显示器 BG (DA)",
            "w": 0.553,
            "d": 0.08,
            "h": 0.355,
            "weight": 8.4,
            "quantity": 50,
            "requirement": "封柜门",
        }
        item_b = dict(item_a, sku="ARBITRARY-ITEM-9999")
        sku_a, sku_b = InputAdapter.parse_cargo_list([item_a, item_b])

        assert sku_a.cargo_class == sku_b.cargo_class == CargoClass.FRAGILE
        assert sku_a.orientation_policy == sku_b.orientation_policy
        assert sku_a.stacking_policy == sku_b.stacking_policy
        assert sku_a.target_zone == sku_b.target_zone == ZoneType.DOOR
        assert sku_a.packing_roles == sku_b.packing_roles


class TestCommercialProfileAndRuleSafety:
    """商业与工业级 CargoProfile 规则：易碎防重压与 M2/M3 工业参数往返一致性。"""

    def test_fragile_cargo_profile_gets_heavy_above_protection(self):
        protected, overridden, rated = InputAdapter.parse_cargo_list([
            {
                "sku": "FR-1",
                "name": "Precision Module",
                "w": 0.5, "d": 0.4, "h": 0.3, "weight": 6.0, "quantity": 10,
                "cargoProfile": {
                    "stackPolicy": {"source": "USER_DEFINED", "allowStackingOnTop": True},
                    "handlingPolicy": {"source": "USER_DEFINED", "fragile": True},
                },
            },
            {
                "sku": "FR-2",
                "name": "Precision Module",
                "w": 0.5, "d": 0.4, "h": 0.3, "weight": 6.0, "quantity": 10,
                "cargoProfile": {
                    "stackPolicy": {
                        "source": "USER_DEFINED",
                        "allowStackingOnTop": True,
                        "forbiddenAboveCategories": [],
                    },
                    "handlingPolicy": {"source": "USER_DEFINED", "fragile": True},
                },
            },
            {
                "sku": "FR-3",
                "name": "Precision Module",
                "w": 0.5, "d": 0.4, "h": 0.3, "weight": 6.0, "quantity": 10,
                "cargoProfile": {
                    "stackPolicy": {"source": "USER_DEFINED", "allowStackingOnTop": True},
                    "compressionPolicy": {"source": "USER_DEFINED", "maxTopLoad": 200.0},
                    "handlingPolicy": {"source": "USER_DEFINED", "fragile": True},
                },
            },
        ])
        assert CargoClass.HEAVY in protected.stacking_policy.forbidden_above_categories
        assert overridden.stacking_policy.forbidden_above_categories == ()
        assert rated.stacking_policy.max_bearing_kg == 200.0
        assert rated.stacking_policy.forbidden_above_categories == ()

    def test_cargo_profile_roundtrips_m2_m3_industrial_fields(self):
        [sku] = InputAdapter.parse_cargo_list([{
            "sku": "IND-01",
            "name": "工业原料箱",
            "w": 0.6, "d": 0.4, "h": 0.4, "weight": 22.0, "quantity": 12,
            "cargoProfile": {
                "geometryPolicy": {"source": "USER_DEFINED", "bulgeXyM": 0.008},
                "placementPolicy": {"source": "USER_DEFINED", "kitGroupId": "KIT-9", "kitUnitQty": 2},
                "handlingPolicy": {
                    "source": "USER_DEFINED",
                    "maxManualLiftZM": 1.2,
                    "segregationTag": "chem",
                    "incompatibleTags": ["food", "medic"],
                    "minSeparationM": 0.15,
                },
            },
        }])
        prof = sku.cargo_profile
        assert prof is not None
        assert prof.geometry_policy.bulge_xy_m == pytest.approx(0.008)
        assert prof.placement_policy.kit_group_id == "KIT-9"
        assert prof.placement_policy.kit_unit_qty == 2
        assert prof.handling_policy.max_manual_lift_z_m == pytest.approx(1.2)
        assert prof.handling_policy.segregation_tag == "CHEM"
        assert prof.handling_policy.incompatible_tags == ("FOOD", "MEDIC")
        assert prof.handling_policy.min_separation_m == pytest.approx(0.15)

    def test_v2_engine_enforces_user_fragile_bulge_and_kit_binding(self):
        from backend.solver_v2.domain.models import BoxDim, ContainerSpec
        from backend.solver_v2.engine.construct import solve_v2_construct

        c = ContainerSpec(code="20GP", inner_dim=BoxDim(4.0, 2.0, 2.0), max_payload_kg=20000.0)

        # 1) 用户手动标易碎 -> CargoClass.FRAGILE，且引擎禁止重货压在上方
        skus_fragile = InputAdapter.parse_cargo_list([
            {
                "sku": "STD-FRAG", "name": "常规包装组件",
                "w": 1.0, "d": 1.0, "h": 0.5, "weight": 8.0, "quantity": 4,
                "cargoProfile": {
                    "stackPolicy": {"source": "USER_DEFINED", "allowStackingOnTop": True},
                    "handlingPolicy": {"source": "USER_DEFINED", "fragile": True},
                },
            },
            {
                "sku": "HVY-TOP", "name": "五金重箱",
                "w": 1.0, "d": 1.0, "h": 0.5, "weight": 30.0, "quantity": 4,
            },
        ])
        assert skus_fragile[0].cargo_class == CargoClass.FRAGILE
        pls_f = solve_v2_construct(c, skus_fragile, budget_s=1.0, seed=42)
        for up in pls_f:
            if up.sku_id != "HVY-TOP":
                continue
            for lo in pls_f:
                if lo.sku_id != "STD-FRAG":
                    continue
                if abs(up.min_z - lo.max_z) <= 1e-3:
                    ox = min(up.max_x, lo.max_x) - max(up.min_x, lo.min_x)
                    oy = min(up.max_y, lo.max_y) - max(up.min_y, lo.min_y)
                    assert ox <= 1e-4 or oy <= 1e-4

        # 2) M2 纸箱鼓包裕量 bulgeXyM=0.04m -> 同层邻箱水平间隙 >= 0.04m
        skus_bulge = InputAdapter.parse_cargo_list([
            {
                "sku": "BULGE-1", "name": "纸箱",
                "w": 0.6, "d": 0.6, "h": 0.5, "weight": 5.0, "quantity": 4,
                "bulgeXyM": 0.04,
            },
        ])
        pls_b = solve_v2_construct(c, skus_bulge, budget_s=0.8, seed=7)
        assert len(pls_b) == 4
        for i in range(len(pls_b)):
            for j in range(i + 1, len(pls_b)):
                a, b = pls_b[i], pls_b[j]
                if min(a.max_z, b.max_z) - max(a.min_z, b.min_z) > 1e-3:
                    gx = max(0.0, a.min_x - b.max_x, b.min_x - a.max_x)
                    gy = max(0.0, a.min_y - b.max_y, b.min_y - a.max_y)
                    assert max(gx, gy) >= 0.04 - 1e-4

        # 3) M3 齐套绑定 -> SKU-A (qty=5, kitUnitQty=2) 与 SKU-B (qty=1, kitUnitQty=1) 只能成套 2:1
        skus_kit = InputAdapter.parse_cargo_list([
            {
                "sku": "KIT-A", "name": "桌板",
                "w": 0.5, "d": 0.4, "h": 0.3, "weight": 5.0, "quantity": 5,
                "kitGroupId": "SET-1", "kitUnitQty": 2,
            },
            {
                "sku": "KIT-B", "name": "支架",
                "w": 0.5, "d": 0.4, "h": 0.3, "weight": 4.0, "quantity": 1,
                "kitGroupId": "SET-1", "kitUnitQty": 1,
            },
        ])
        pls_k = solve_v2_construct(c, skus_kit, budget_s=0.8, seed=11)
        cnt_a = sum(1 for p in pls_k if p.sku_id == "KIT-A")
        cnt_b = sum(1 for p in pls_k if p.sku_id == "KIT-B")
        assert cnt_a == 2 and cnt_b == 1

    def test_wall_section_advances_to_door_zone_and_protects_bare_panel_name(self):
        from backend.solver_v2.domain.models import BoxDim, ContainerSpec
        from backend.solver_v2.engine.wall_section import build_wall_section_candidates

        skus = InputAdapter.parse_cargo_list([
            {
                "sku": f"MAIN-{i:02d}", "name": "21.5寸K5-F-屏+屏线",
                "w": 0.56, "d": 0.28, "h": 0.36, "weight": 15.0, "quantity": 18,
            }
            for i in range(28)
        ] + [
            {
                "sku": "DOOR-END", "name": "21.5寸液晶屏",
                "w": 0.56, "d": 0.28, "h": 0.36, "weight": 12.0, "quantity": 10,
                "requirement": "最后装",
            }
        ])
        assert skus[0].orientation_policy.allow_flat is False
        c = ContainerSpec(code="40HQ", inner_dim=BoxDim(12.032, 2.352, 2.698), max_payload_kg=26500.0)
        sku_map = {s.sku_id: s for s in skus}
        init_rem = {s.sku_id: s.quantity.required for s in skus}
        cands = build_wall_section_candidates(c, sku_map, init_rem, door_seal_confine=True)
        assert any(st.placed_counts.get("DOOR-END", 0) > 0 for st in cands)

    def test_unitized_pallet_and_heavy_cargo_stay_upright_without_modal_save(self):
        """托盘/重货整装件未弹窗显式保存时，同样默认立放不侧卧。"""
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "EUR-PLT", "name": "欧标托盘货物 (1.2×0.8m)",
                "w": 1.20, "d": 0.80, "h": 1.30, "weight": 420.0, "quantity": 44, "requirement": "随意放置",
            },
            {
                "sku": "HEAVY-45", "name": "常规重箱",
                "w": 0.60, "d": 0.40, "h": 0.50, "weight": 45.0, "quantity": 10, "requirement": "随意放置",
            },
        ])
        for s in skus:
            assert s.orientation_policy.allow_upright is True
            assert s.orientation_policy.allow_flat is False
            assert s.orientation_policy.allow_side is False
        # 托盘不该被误标为 FRAGILE（依然是 HEAVY）
        assert skus[0].cargo_class == CargoClass.HEAVY

    def test_cargo_profile_preserves_allow_flat_and_glass_bearing_parity(self):
        """CargoProfile 路径不丢失 allowFlat/allowSide，且玻璃品保持一致默认承重上限。"""
        skus = InputAdapter.parse_cargo_list([
            {
                "sku": "FLAT-PROF", "name": "常规箱", "w": 0.5, "d": 0.3, "h": 0.4,
                "weight": 5.0, "quantity": 5,
                "cargoProfile": {
                    "orientationPolicy": {
                        "source": "USER_DEFINED", "allowUpright": True, "allowFlat": True, "allowSide": False,
                        "rules": [
                            {"orientation": "UPRIGHT", "allowedRegions": ["MAIN_BODY"], "condition": "ALWAYS"},
                            {"orientation": "FLAT", "allowedRegions": ["MAIN_BODY"], "condition": "UPRIGHT_DOES_NOT_FIT"},
                        ],
                    },
                    "stackPolicy": {"source": "USER_DEFINED", "allowStackingOnTop": True, "stackOnSelf": True},
                },
            },
            {
                "sku": "GLASS-PROF", "name": "19寸液晶屏玻璃", "w": 0.49, "d": 0.28, "h": 0.35,
                "weight": 15.5, "quantity": 10,
                "cargoProfile": {
                    "orientationPolicy": {"source": "USER_DEFINED", "allowUpright": True, "allowFlat": False, "allowSide": False,
                                          "rules": [{"orientation": "UPRIGHT", "allowedRegions": ["MAIN_BODY"], "condition": "ALWAYS"}]},
                    "stackPolicy": {"source": "USER_DEFINED", "allowStackingOnTop": True, "stackOnSelf": True, "forbiddenAboveCategories": ["HEAVY"]},
                    "handlingPolicy": {"source": "USER_DEFINED", "keepUpright": True, "fragile": True},
                },
            },
        ])
        assert skus[0].orientation_policy.allow_flat is True
        assert skus[1].stacking_policy.max_bearing_kg == pytest.approx(31.0)
