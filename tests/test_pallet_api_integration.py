"""
端到端集成测试：M2 工业工艺公差快捷档位、M4 两阶段托盘化 API 链路与 SaaS 套餐权益联动。

覆盖：
1. /api/v1/loading/jobs + GET /api/v1/loading/{job_id} 在 palletMode="EUR_EPAL" / "US_GMA" 下返回
   metrics.palletization.pallet_bases 与 scene.objects 中的 PALLET_BASE（metadata.isPalletBase=True），
   且展开原箱零碰撞、零越界、与托盘底座严丝合缝，同时完整通过 DeliveryGate；
2. /api/v1/loading/jobs/progressive 渐进式端点在托盘模式下产出同样结构与零碰撞结果；
3. industrialTolerancePreset="forklift_bulge" 正确注入顶隙 0.05m、纸箱鼓胀 0.005m、重货(>=25kg)人工举升限高 1.50m，
   且不覆盖用户显式配置，端到端 API 正常求解；
4. 默认 palletMode="none" / 缺省保持 100% 原散箱路径零回归；
5. SaaS PLANS 权益字段（pro / business / enterprise 为 True，free 为 False）准确联动。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

import pytest

from backend.saas.plans import PLANS, get_plan
from backend.server import (
    _apply_industrial_tolerance_preset,
    _parse_pallet_params,
)
from backend.solver_v2.api.adapter import InputAdapter

EPS = 1e-4


def _http_json(
    base_url: str,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


@pytest.fixture()
def api_server(monkeypatch: pytest.MonkeyPatch):
    import backend.server as srv

    monkeypatch.delenv("AICIVS_SAAS_MODE", raising=False)
    monkeypatch.delenv("AICIVS_API_TOKEN", raising=False)
    monkeypatch.setenv("AICIVS_PROGRESSIVE_EXPERIMENT", "1")

    httpd = srv.ThreadedHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _sample_container() -> Dict[str, Any]:
    return {
        "code": "40HQ",
        "usable": {"L": 12.024, "W": 2.350, "H": 2.690},
        "maxPayloadKg": 26000.0,
    }


def _sample_manifest() -> list[Dict[str, Any]]:
    return [
        {
            "sku": "PAL-A",
            "name": "工业电机箱",
            "w": 0.50,
            "d": 0.40,
            "h": 0.30,
            "weight": 15.0,
            "quantity": 36,
        },
        {
            "sku": "PAL-B",
            "name": "配件纸箱",
            "w": 0.40,
            "d": 0.30,
            "h": 0.25,
            "weight": 8.0,
            "quantity": 20,
        },
    ]


def _assert_zero_collision_cargo(loading_result: Dict[str, Any]) -> None:
    """独立校验 LoadingResult.cargo 中全部箱体零碰撞且零越界。"""
    dims = loading_result["container"]["dimension"]
    lx, ly, lz = float(dims["length"]), float(dims["width"]), float(dims["height"])
    boxes = []
    for item in loading_result["cargo"]:
        pos = item["position"]
        occ = item.get("occupiedDimensions")
        if occ:
            dx, dy, dz = float(occ["width"]), float(occ["depth"]), float(occ["height"])
        else:
            sz = item["size"]
            dx, dy, dz = float(sz["w"]), float(sz["d"]), float(sz["h"])
        x, y, z = float(pos["x"]), float(pos["y"]), float(pos["z"])
        assert x >= -EPS and y >= -EPS and z >= -EPS
        assert x + dx <= lx + EPS and y + dy <= ly + EPS and z + dz <= lz + EPS
        boxes.append((item["id"], x, y, z, x + dx, y + dy, z + dz))

    n = len(boxes)
    for i in range(n):
        id_a, ax0, ay0, az0, ax1, ay1, az1 = boxes[i]
        for j in range(i + 1, n):
            id_b, bx0, by0, bz0, bx1, by1, bz1 = boxes[j]
            ox = min(ax1, bx1) - max(ax0, bx0)
            oy = min(ay1, by1) - max(ay0, by0)
            oz = min(az1, bz1) - max(az0, bz0)
            assert not (ox > EPS and oy > EPS and oz > EPS), f"API 原箱碰撞: {id_a} vs {id_b}"


@pytest.mark.parametrize("pallet_code", ["EUR_EPAL", "US_GMA"])
def test_loading_jobs_pallet_mode_e2e(api_server: str, pallet_code: str) -> None:
    """验证 /api/v1/loading/jobs 在 EUR_EPAL / US_GMA 托盘模式下的完整链路与零碰撞。"""
    st, job = _http_json(
        api_server,
        "POST",
        "/api/v1/loading/jobs",
        {
            "container": _sample_container(),
            "manifest": _sample_manifest(),
            "palletMode": pallet_code,
            "palletDoubleStack": True,
            "timeBudgetSec": 8.0,
        },
    )
    assert st == 200, f"创建托盘任务失败: {job}"
    assert job["status"] == "complete"
    result_url = job["result_url"]

    st2, res = _http_json(api_server, "GET", result_url)
    assert st2 == 200
    assert res["metrics"]["placement_count"] > 0
    assert "delivery_gate" in res["metrics"]

    pal = res["metrics"].get("palletization")
    assert pal is not None and pal["enabled"] is True
    assert pal["pallet_code"] == pallet_code
    assert pal["pallet_count"] == len(pal["pallet_bases"]) > 0
    assert pal["unwrapped_issues"] == []

    for base in pal["pallet_bases"]:
        assert base["isPalletBase"] is True
        assert base["pallet_code"] == pallet_code
        assert base["dx"] > 0 and base["dy"] > 0 and base["dz"] > 0

    scene_pallet_objs = [
        obj for obj in res["scene"]["objects"]
        if (obj.get("metadata") or {}).get("isPalletBase") is True
    ]
    assert len(scene_pallet_objs) == pal["pallet_count"]
    for obj, base in zip(scene_pallet_objs, pal["pallet_bases"]):
        assert obj["type"] == "PALLET_BASE"
        assert obj["scale"] == pytest.approx([base["dx"], base["dy"], base["dz"]], abs=1e-4)
        assert obj["position"] == pytest.approx(
            [base["x"] + base["dx"] / 2.0, base["y"] + base["dy"] / 2.0, base["z"] + base["dz"] / 2.0],
            abs=1e-4,
        )

    _assert_zero_collision_cargo(res)


def test_loading_jobs_progressive_pallet_mode_e2e(api_server: str) -> None:
    """验证 /api/v1/loading/jobs/progressive 在托盘模式下异步产出完整 palletization 与底座对象。"""
    st, job = _http_json(
        api_server,
        "POST",
        "/api/v1/loading/jobs/progressive",
        {
            "container": _sample_container(),
            "manifest": _sample_manifest(),
            "palletMode": "EUR_EPAL",
            "palletDoubleStack": True,
            "timeBudgetSec": 8.0,
        },
    )
    assert st == 200 and job["success"] is True

    deadline = time.time() + 15.0
    final_status = None
    while time.time() < deadline:
        pst, prog = _http_json(api_server, "GET", job["progress_url"])
        assert pst == 200
        if prog["status"] in ("COMPLETE", "FAILED"):
            final_status = prog["status"]
            assert prog["status"] == "COMPLETE", f"progressive 失败: {prog.get('error')}"
            break
        time.sleep(0.15)
    assert final_status == "COMPLETE"

    rst, res = _http_json(api_server, "GET", job["result_url"])
    assert rst == 200
    pal = res["metrics"].get("palletization")
    assert pal is not None and pal["enabled"] is True
    assert pal["pallet_code"] == "EUR_EPAL"
    assert pal["pallet_count"] > 0
    scene_pallet_objs = [
        obj for obj in res["scene"]["objects"]
        if (obj.get("metadata") or {}).get("isPalletBase") is True
    ]
    assert len(scene_pallet_objs) == pal["pallet_count"]
    _assert_zero_collision_cargo(res)


def test_industrial_tolerance_preset_forklift_bulge_unit_and_api(api_server: str) -> None:
    """验证 industrialTolerancePreset='forklift_bulge' 注入规则与 API 端到端生效。"""
    raw_container = _sample_container()
    raw_manifest = [
        {"sku": "HEAVY-1", "w": 0.60, "d": 0.40, "h": 0.35, "weight": 28.0, "quantity": 6},
        {"sku": "LIGHT-1", "w": 0.40, "d": 0.30, "h": 0.25, "weight": 10.0, "quantity": 6},
        {
            "sku": "CUSTOM-1",
            "w": 0.50,
            "d": 0.40,
            "h": 0.30,
            "weight": 30.0,
            "quantity": 4,
            "bulge_xy_m": 0.012,
            "max_manual_lift_z_m": 1.20,
        },
    ]

    # standard 档位保持零改动
    c_std, m_std = _apply_industrial_tolerance_preset(raw_container, raw_manifest, "standard")
    spec_std = InputAdapter.parse_container(c_std)
    skus_std = InputAdapter.parse_cargo_list(m_std)
    assert spec_std.top_forklift_clearance_m == pytest.approx(0.0)
    assert skus_std[0].cargo_profile is None

    # forklift_bulge 档位注入顶隙/鼓胀/重货限高，且保留显式字段
    c_fb, m_fb = _apply_industrial_tolerance_preset(raw_container, raw_manifest, "forklift_bulge")
    spec_fb = InputAdapter.parse_container(c_fb)
    skus_fb = InputAdapter.parse_cargo_list(m_fb)
    assert spec_fb.top_forklift_clearance_m == pytest.approx(0.05)

    by_id = {s.sku_id: s for s in skus_fb}
    assert by_id["HEAVY-1"].cargo_profile.geometry_policy.bulge_xy_m == pytest.approx(0.005)
    assert by_id["HEAVY-1"].cargo_profile.handling_policy.max_manual_lift_z_m == pytest.approx(1.50)
    assert by_id["LIGHT-1"].cargo_profile.geometry_policy.bulge_xy_m == pytest.approx(0.005)
    assert by_id["LIGHT-1"].cargo_profile.handling_policy.max_manual_lift_z_m is None
    assert by_id["CUSTOM-1"].cargo_profile.geometry_policy.bulge_xy_m == pytest.approx(0.012)
    assert by_id["CUSTOM-1"].cargo_profile.handling_policy.max_manual_lift_z_m == pytest.approx(1.20)

    # API 端到端校验：所有货箱顶高 <= H - 0.05，重货底高 <= 1.50
    st, job = _http_json(
        api_server,
        "POST",
        "/api/v1/loading/jobs",
        {
            "container": raw_container,
            "manifest": raw_manifest,
            "industrialTolerancePreset": "forklift_bulge",
            "timeBudgetSec": 6.0,
        },
    )
    assert st == 200
    rst, res = _http_json(api_server, "GET", job["result_url"])
    assert rst == 200
    assert res["metrics"]["algorithm_provenance"]["industrialTolerancePreset"] == "forklift_bulge"
    for item in res["cargo"]:
        z = float(item["position"]["z"])
        h = float(item.get("occupiedDimensions", {}).get("height", item["size"]["h"]))
        assert z + h <= 2.690 - 0.05 + 1e-3
        if item["sku"] == "HEAVY-1":
            assert z <= 1.50 + 1e-3


def test_default_pallet_mode_none_zero_regression(api_server: str) -> None:
    """验证默认 palletMode='none' 100% 保持原散箱路径零回归。"""
    assert _parse_pallet_params({}) == (None, True)
    assert _parse_pallet_params({"palletMode": "none"}) == (None, True)
    assert _parse_pallet_params({"palletMode": ""}) == (None, True)
    assert _parse_pallet_params({"palletMode": "EUR_EPAL", "palletDoubleStack": False}) == ("EUR_EPAL", False)

    st, job = _http_json(
        api_server,
        "POST",
        "/api/v1/loading/jobs",
        {
            "container": _sample_container(),
            "manifest": _sample_manifest(),
            "palletMode": "none",
            "timeBudgetSec": 6.0,
        },
    )
    assert st == 200
    rst, res = _http_json(api_server, "GET", job["result_url"])
    assert rst == 200
    assert "palletization" not in res["metrics"]
    assert res["metrics"]["placement_count"] > 0
    assert not any((obj.get("metadata") or {}).get("isPalletBase") for obj in res["scene"]["objects"])
    _assert_zero_collision_cargo(res)


def test_saas_plans_palletization_and_tolerances_entitlements() -> None:
    """验证 SaaS 套餐权益字段：pro / business / enterprise 开启托盘化与工业公差，free 关闭。"""
    free_plan = get_plan("free")
    pro_plan = get_plan("pro")
    biz_plan = get_plan("business")
    ent_plan = get_plan("enterprise")

    assert free_plan is not None and pro_plan is not None and biz_plan is not None and ent_plan is not None
    assert free_plan["features"]["palletization"] is False
    assert free_plan["features"]["industrial_tolerances"] is False
    assert free_plan["allow_palletization"] is False
    assert free_plan["allow_industrial_tolerances"] is False

    for plan in (pro_plan, biz_plan, ent_plan):
        assert plan["features"]["palletization"] is True
        assert plan["features"]["industrial_tolerances"] is True
        assert plan["allow_palletization"] is True
        assert plan["allow_industrial_tolerances"] is True

    assert set(PLANS.keys()) >= {"free", "pro", "business", "enterprise"}
