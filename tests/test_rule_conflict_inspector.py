"""
货单与 SKU 规则冲突只读预检器（rule_conflict_inspector）单元测试。

覆盖范围：
1. 6 类规则冲突在 raw_items（inspect_manifest_rule_conflicts）与 CargoSKU（inspect_cargo_rule_conflicts）双路径的检测；
2. 正常无冲突货单与防误报边界（默认 maxFlatLayers=1、已设承重/压强上限、高箱 >= 0.75*Lz、SELF_ONLY 等）；
3. 容器高度解析（ContainerSpec / dict / None 默认 2.698m）与嵌套字段（source / cargoProfile / placement_rules）；
4. 只读 HTTP 路由 POST /api/v1/loading/precheck-rules 端到端验证。
"""
import json
import threading
import urllib.error
import urllib.request

import pytest

from backend.server import AICIVSRequestHandler, ThreadedHTTPServer
from backend.solver_v2.api.rule_conflict_inspector import (
    inspect_cargo_rule_conflicts,
    inspect_manifest_rule_conflicts,
)
from backend.solver_v2.domain.models import (
    BoxDim,
    CargoClass,
    CargoProfile,
    CargoSKU,
    ContainerSpec,
    HandlingPolicy,
    OrientationPolicy,
    QuantityPlan,
    StackingPolicy,
    ZoneType,
)


def _codes(report):
    return [item["code"] for item in report["errors"] + report["warnings"]]


class TestManifestRuleConflicts:
    """原始货单字典（inspect_manifest_rule_conflicts）6 类冲突与边界测试。"""

    def test_err_ori_conflict_flat_only_and_keep_upright(self):
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-ORI-1",
                "name": "普通箱",
                "w": 0.5, "d": 0.4, "h": 0.3,
                "allowedOrientation": "flat_only",
                "keepUpright": True,
            },
            {
                "sku": "SKU-ORI-2",
                "name": "普通箱2",
                "w": 0.5, "d": 0.4, "h": 0.3,
                "allowUpright": False,
                "allowFlat": True,
                "keepUpright": True,
            },
        ])
        assert report["has_errors"] is True
        assert report["error_count"] == 2
        assert report["warning_count"] == 0
        assert [e["code"] for e in report["errors"]] == ["ERR_ORI_CONFLICT", "ERR_ORI_CONFLICT"]
        assert {e["sku_id"] for e in report["errors"]} == {"SKU-ORI-1", "SKU-ORI-2"}
        for item in report["errors"]:
            assert item["severity"] == "ERROR"
            assert item["message"] and item["suggestion"]

    def test_warn_dead_flat_param(self):
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-DEAD-1",
                "name": "立放箱",
                "w": 0.5, "d": 0.4, "h": 0.6,
                "allowedOrientation": "upright",
                "allowFlat": False,
                "flatOnlyOnTop": True,
            },
            {
                "sku": "SKU-DEAD-2",
                "name": "立放箱2",
                "w": 0.5, "d": 0.4, "h": 0.6,
                "keepUpright": True,
                "allowFlat": False,
                "maxFlatLayers": 2,
            },
        ])
        assert report["has_errors"] is False
        assert report["warning_count"] == 2
        assert _codes(report) == ["WARN_DEAD_FLAT_PARAM", "WARN_DEAD_FLAT_PARAM"]

    def test_warn_column_lock_and_height_threshold(self):
        # 默认 Lz=2.698，0.75 * 2.698 = 2.0235m
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-LOCK-LOW",
                "name": "矮重货",
                "w": 0.8, "d": 0.6, "h": 0.9,
                "mustBeOnFloor": True,
                "topStackPermission": "FORBIDDEN",
            },
            {
                "sku": "SKU-LOCK-TALL",
                "name": "高机柜",
                "w": 0.8, "d": 0.6, "h": 2.1,
                "mustBeOnFloor": True,
                "topStackPermission": "FORBIDDEN",
            },
        ])
        assert report["has_errors"] is False
        assert report["warning_count"] == 1
        assert report["warnings"][0]["code"] == "WARN_COLUMN_LOCK"
        assert report["warnings"][0]["sku_id"] == "SKU-LOCK-LOW"

        # 自定义矮柜（20GP Lz=2.393，0.75*2.393=1.79475m），h=1.85m 不触发，h=1.5m 触发
        report_20gp = inspect_manifest_rule_conflicts(
            [
                {"sku": "S1", "name": "货1", "w": 0.6, "d": 0.5, "h": 1.85, "mustBeOnFloor": True, "allowStackingOnTop": False},
                {"sku": "S2", "name": "货2", "w": 0.6, "d": 0.5, "h": 1.50, "mustBeOnFloor": True, "allowStackingOnTop": False},
            ],
            container={"usable": {"L": 5.898, "W": 2.352, "H": 2.393}},
        )
        assert [w["sku_id"] for w in report_20gp["warnings"]] == ["S2"]

    def test_warn_forbidden_layers(self):
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-FL-1",
                "name": "禁压多层箱",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "topStackPermission": "FORBIDDEN",
                "maxStackLayers": 3,
            },
            {
                "sku": "SKU-FL-SELF",
                "name": "同款自叠箱",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "topStackPermission": "SELF_ONLY",
                "maxStackLayers": 3,
            },
        ])
        assert report["has_errors"] is False
        assert report["warning_count"] == 1
        assert report["warnings"][0]["code"] == "WARN_FORBIDDEN_LAYERS"
        assert report["warnings"][0]["sku_id"] == "SKU-FL-1"

    def test_warn_fragile_unprotected(self):
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-FR-1",
                "name": "钢化玻璃面板",
                "w": 0.6, "d": 0.4, "h": 0.5,
                "allowStackingOnTop": True,
            },
            {
                "sku": "SKU-FR-2",
                "name": "精密仪器",
                "w": 0.6, "d": 0.4, "h": 0.5,
                "fragile": True,
                "allowStackingOnTop": True,
            },
            {
                "sku": "SKU-FR-PROTECTED",
                "name": "易碎陶瓷件",
                "w": 0.6, "d": 0.4, "h": 0.5,
                "fragile": True,
                "allowStackingOnTop": True,
                "maxBearingKg": 25.0,
            },
            {
                "sku": "SKU-FR-PRESSURE",
                "name": "玻璃制品",
                "w": 0.6, "d": 0.4, "h": 0.5,
                "allowStackingOnTop": True,
                "maxPressureKgM2": 120.0,
            },
        ])
        assert report["has_errors"] is False
        assert report["warning_count"] == 2
        assert [w["code"] for w in report["warnings"]] == ["WARN_FRAGILE_UNPROTECTED", "WARN_FRAGILE_UNPROTECTED"]
        assert {w["sku_id"] for w in report["warnings"]} == {"SKU-FR-1", "SKU-FR-2"}

    def test_warn_zone_stop_conflict(self):
        report = inspect_manifest_rule_conflicts([
            {
                "sku": "SKU-ZS-1",
                "name": "首站货A",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "unloadStop": 1,
                "targetZone": "REAR",
            },
            {
                "sku": "SKU-ZS-2",
                "name": "首站货B",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "unloadStop": 1,
                "requirement": "放最里面",
            },
            {
                "sku": "SKU-ZS-OK",
                "name": "二站货",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "unloadStop": 2,
                "requirement": "放柜尾",
            },
        ])
        assert report["has_errors"] is False
        assert report["warning_count"] == 2
        assert [w["code"] for w in report["warnings"]] == ["WARN_ZONE_STOP_CONFLICT", "WARN_ZONE_STOP_CONFLICT"]
        assert {w["sku_id"] for w in report["warnings"]} == {"SKU-ZS-1", "SKU-ZS-2"}

    def test_clean_manifest_and_empty_edge_cases(self):
        assert inspect_manifest_rule_conflicts([]) == {
            "has_errors": False,
            "error_count": 0,
            "warning_count": 0,
            "errors": [],
            "warnings": [],
        }
        clean = inspect_manifest_rule_conflicts([
            {
                "sku": "CLEAN-1",
                "name": "普通纸箱",
                "w": 0.5, "d": 0.4, "h": 0.4,
                "allowedOrientation": "upright",
                "allowFlat": False,
                "maxFlatLayers": 1,  # 前端默认值不应误报
                "topStackPermission": "ALLOW_ALL",
                "maxStackLayers": 4,
                "unloadStop": 1,
                "targetZone": "DOOR",
            },
            {
                "sku": "CLEAN-2",
                "name": "允许平放箱",
                "w": 0.6, "d": 0.4, "h": 0.5,
                "allowFlat": True,
                "flatOnlyOnTop": True,
                "maxFlatLayers": 2,
            },
        ])
        assert clean["has_errors"] is False
        assert clean["error_count"] == 0
        assert clean["warning_count"] == 0


class TestCargoSkuRuleConflicts:
    """规范化 CargoSKU（inspect_cargo_rule_conflicts）6 类冲突与边界测试。"""

    def test_all_six_rules_on_cargo_skus(self):
        container = ContainerSpec(code="40HQ", inner_dim=BoxDim(12.032, 2.352, 2.698), max_payload_kg=26500.0)
        skus = [
            # 1. ERR_ORI_CONFLICT
            CargoSKU(
                sku_id="C-ORI",
                name="冲突件",
                box=BoxDim(0.5, 0.4, 0.3),
                weight_kg=10.0,
                quantity=QuantityPlan(required=5),
                orientation_policy=OrientationPolicy(allow_upright=False, allow_flat=True),
                cargo_profile=CargoProfile(handling_policy=HandlingPolicy(keep_upright=True)),
            ),
            # 2. WARN_DEAD_FLAT_PARAM
            CargoSKU(
                sku_id="C-DEAD",
                name="立放死参件",
                box=BoxDim(0.5, 0.4, 0.6),
                weight_kg=10.0,
                quantity=QuantityPlan(required=5),
                orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, flat_only_on_top=True),
            ),
            # 3 & 4. WARN_COLUMN_LOCK + WARN_FORBIDDEN_LAYERS
            CargoSKU(
                sku_id="C-LOCK",
                name="底层禁压件",
                box=BoxDim(0.6, 0.5, 0.8),
                weight_kg=20.0,
                quantity=QuantityPlan(required=4),
                stacking_policy=StackingPolicy(
                    must_be_on_floor=True,
                    allow_stacking_on_top=False,
                    stack_on_self=False,
                    max_stack_layers=3,
                ),
            ),
            # 5. WARN_FRAGILE_UNPROTECTED
            CargoSKU(
                sku_id="C-FRAG",
                name="易碎玻璃箱",
                box=BoxDim(0.5, 0.4, 0.4),
                weight_kg=8.0,
                quantity=QuantityPlan(required=6),
                cargo_class=CargoClass.FRAGILE,
                stacking_policy=StackingPolicy(allow_stacking_on_top=True, max_bearing_kg=None, max_pressure_kg_m2=None),
            ),
            # 6. WARN_ZONE_STOP_CONFLICT
            CargoSKU(
                sku_id="C-STOP",
                name="首站柜尾件",
                box=BoxDim(0.5, 0.4, 0.4),
                weight_kg=10.0,
                quantity=QuantityPlan(required=6),
                target_zone=ZoneType.REAR,
                unload_stop=1,
            ),
        ]
        report = inspect_cargo_rule_conflicts(skus, container=container)
        assert report["has_errors"] is True
        assert report["error_count"] == 1
        assert report["warning_count"] == 5
        assert set(_codes(report)) == {
            "ERR_ORI_CONFLICT",
            "WARN_DEAD_FLAT_PARAM",
            "WARN_COLUMN_LOCK",
            "WARN_FORBIDDEN_LAYERS",
            "WARN_FRAGILE_UNPROTECTED",
            "WARN_ZONE_STOP_CONFLICT",
        }


class TestPrecheckRulesEndpoint:
    """只读预检 HTTP 接口 POST /api/v1/loading/precheck-rules 端到端测试。"""

    def test_precheck_rules_http_route(self):
        httpd = ThreadedHTTPServer(("127.0.0.1", 0), AICIVSRequestHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}/api/v1/loading/precheck-rules"
            payload = {
                "container": {"L": 12.032, "W": 2.352, "H": 2.698},
                "manifest": [
                    {
                        "sku": "HTTP-1",
                        "name": "玻璃镜片",
                        "w": 0.5, "d": 0.4, "h": 0.5,
                        "allowedOrientation": "flat_only",
                        "keepUpright": True,
                        "unloadStop": 1,
                        "targetZone": "REAR",
                    }
                ],
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
            assert data["success"] is True
            assert data["has_errors"] is True
            assert data["error_count"] == 1
            assert data["warning_count"] == 2
            assert set(_codes(data)) == {
                "ERR_ORI_CONFLICT",
                "WARN_FRAGILE_UNPROTECTED",
                "WARN_ZONE_STOP_CONFLICT",
            }

            # 非法 manifest 类型返回 400
            bad_req = urllib.request.Request(
                url,
                data=json.dumps({"manifest": "not-a-list"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(bad_req, timeout=5)
            assert exc_info.value.code == 400
        finally:
            httpd.shutdown()
            httpd.server_close()
