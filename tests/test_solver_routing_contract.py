"""统一引擎分发、安全开关与全链路 Provenance 契约测试（tmp_path 隔离）。"""
from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
import threading
import urllib.error
import urllib.request

import pytest

from backend.api.orders import parse_order_payload
from backend.api.service import LoadingAPIService
from backend.api.solver_dispatch import (
    SolverDispatchError,
    build_algorithm_provenance,
    create_solver_for_mode,
    get_runtime_health_meta,
    resolve_solver_engine,
)
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.facade import RSISolverFacade


PROVENANCE_REQUIRED_KEYS = {
    "engine",
    "algorithmMode",
    "solver",
    "routingMode",
    "niche",
    "routedGroup",
    "snapshotId",
    "genomeId",
    "generation",
    "policyId",
    "policyLoaded",
    "policyError",
    "accelBackend",
    "budgetMode",
    "stepsUsed",
    "maxSteps",
}


def _sample_container():
    return InputAdapter.parse_container({
        "code": "40HQ", "usable": {"L": 12.0, "W": 2.35, "H": 2.69}, "maxPayloadKg": 26500.0,
    })


def _sample_cargo():
    return InputAdapter.parse_cargo_list([
        {"sku": "SKU_A", "dims": [0.6, 0.4, 0.4], "weightKg": 10.0, "requirement": 4}
    ])


def _sample_payload(**extra) -> dict:
    body = {
        "solverVersion": "v2",
        "container": {"code": "40HQ", "usable": {"L": 12.0, "W": 2.35, "H": 2.69}, "maxPayloadKg": 26500.0},
        "manifest": [
            {
                "sku": "SKU_A",
                "dims": [0.6, 0.4, 0.4],
                "weightKg": 10.0,
                "requirement": 4,
            }
        ],
        "timeBudgetSec": 1.5,
        "randomSeed": 42,
    }
    body.update(extra)
    return body


def _http_json(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.fixture()
def isolated_server(tmp_path, monkeypatch):
    monkeypatch.setenv("AICIVS_RSI_DATA_DIR", str(tmp_path / "rsi"))
    from backend import server as srv

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}", srv
    finally:
        httpd.shutdown()
        httpd.server_close()


class TestSolverDispatchUnit:
    def test_default_and_explicit_modes(self, monkeypatch):
        monkeypatch.delenv("AICIVS_SOLVER_MODE", raising=False)
        assert resolve_solver_engine(None).engine == "rsi"
        assert resolve_solver_engine("unified").engine == "unified"
        assert resolve_solver_engine("unified").use_engine_adapter is False
        assert resolve_solver_engine("v2").engine == "v2"
        assert resolve_solver_engine("auto").engine == "auto"

        monkeypatch.setenv("AICIVS_SOLVER_MODE", "v2")
        assert resolve_solver_engine(None).engine == "v2"
        # 显式传 unified 不受 AICIVS_SOLVER_MODE 劫持
        assert resolve_solver_engine("unified").engine == "unified"

        monkeypatch.setenv("AICIVS_SOLVER_MODE", "legacy")
        assert resolve_solver_engine(None).engine == "unified"

    def test_proto_modes_require_env_flag(self, monkeypatch):
        monkeypatch.delenv("AICIVS_ENABLE_PROTO_MODES", raising=False)
        with pytest.raises(SolverDispatchError) as exc_info:
            resolve_solver_engine("proto_ems")
        assert exc_info.value.status_code == 400

        monkeypatch.setenv("AICIVS_ENABLE_PROTO_MODES", "1")
        plan = resolve_solver_engine("proto_ems_flex6")
        assert plan.is_proto is True
        assert plan.engine == "proto_ems_flex6"

        with pytest.raises(SolverDispatchError):
            resolve_solver_engine("proto_ems", allow_proto=False)

    def test_invalid_mode_rejected(self):
        with pytest.raises(SolverDispatchError) as exc_info:
            resolve_solver_engine("nonexistent_mode")
        assert exc_info.value.status_code == 400


class TestOrdersAndProvenanceContract:
    def test_orders_whitelist_allows_official_and_blocks_proto(self, monkeypatch):
        monkeypatch.setenv("AICIVS_ENABLE_PROTO_MODES", "1")
        req_default = parse_order_payload({
            "manifest": [{"sku": "A", "dims": [0.5, 0.4, 0.3], "weightKg": 5.0, "requirement": 2}]
        })
        assert req_default.solver_options["algorithm_mode"] == "rsi"

        for m in ("rsi", "v2", "unified", "auto"):
            req = parse_order_payload({
                "algorithmMode": m,
                "manifest": [{"sku": "A", "dims": [0.5, 0.4, 0.3], "weightKg": 5.0, "requirement": 2}],
            })
            assert req.solver_options["algorithm_mode"] == m

        with pytest.raises(SolverDispatchError):
            parse_order_payload({
                "algorithmMode": "proto_ems",
                "manifest": [{"sku": "A", "dims": [0.5, 0.4, 0.3], "weightKg": 5.0, "requirement": 2}],
            })

    def test_service_does_not_forge_unified_solver(self, tmp_path):
        arch = MAPElitesArchive(data_dir=tmp_path / "rsi")
        sol = RSISolverFacade(_sample_container(), archive=arch).solve(
            _sample_cargo(), time_budget=1.0, options={"record_hard_cases": False},
        )
        svc = LoadingAPIService()
        out = svc.register_solver_output("job_rsi_1", sol, _sample_container(), _sample_cargo())
        prov = out["metrics"]["algorithm_provenance"]
        assert PROVENANCE_REQUIRED_KEYS.issubset(prov.keys())
        assert prov["engine"] == "rsi"
        assert prov["solver"] == "RSISolverFacade"
        assert prov["snapshotId"] is not None

    def test_create_solver_for_mode_unified_and_rsi(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AICIVS_RSI_DATA_DIR", str(tmp_path / "rsi"))
        solver_u, plan_u = create_solver_for_mode(_sample_container(), "unified")
        assert plan_u.solver_name == "UnifiedSolver"
        assert type(solver_u).__name__ == "UnifiedSolver"

        solver_r, plan_r = create_solver_for_mode(_sample_container(), "rsi")
        assert plan_r.solver_name == "RSISolverFacade"
        assert type(solver_r).__name__ == "RSISolverFacade"

        meta = get_runtime_health_meta()
        assert {"rsi_snapshot_id", "policy_loaded", "accel_backend"}.issubset(meta.keys())


class TestServerRoutingAndSecurityHTTP:
    def test_health_exposes_runtime_meta(self, isolated_server):
        base_url, _ = isolated_server
        status, data = _http_json(f"{base_url}/api/v1/health")
        assert status == 200
        assert "rsi_snapshot_id" in data
        assert "policy_loaded" in data
        assert "accel_backend" in data

    def test_legacy_v1_pack_blocked_by_default(self, isolated_server, monkeypatch):
        base_url, _ = isolated_server
        monkeypatch.delenv("AICIVS_ALLOW_LEGACY_V1", raising=False)
        status, data = _http_json(
            f"{base_url}/api/v1/pack",
            method="POST",
            body={
                "containerSpec": {"code": "40HQ", "L": 12.0, "W": 2.35, "H": 2.69, "maxPayloadKg": 26500},
                "manifest": [{"sku": "A", "dims": [0.5, 0.4, 0.3], "weightKg": 5.0, "requirement": 2}],
            },
        )
        assert status == 400
        assert data["code"] == "LEGACY_V1_DISABLED"

    def test_v2_pack_blocks_proto_by_default_and_honors_unified_and_rsi(self, isolated_server, monkeypatch):
        base_url, _ = isolated_server
        monkeypatch.delenv("AICIVS_ENABLE_PROTO_MODES", raising=False)

        st_proto, d_proto = _http_json(
            f"{base_url}/api/v2/pack", method="POST", body=_sample_payload(algorithmMode="proto_ems"),
        )
        assert st_proto == 400
        assert d_proto["code"] == "PROTO_MODE_DISABLED"

        st_rsi, d_rsi = _http_json(
            f"{base_url}/api/v2/pack", method="POST", body=_sample_payload(),
        )
        assert st_rsi == 200
        prov_rsi = d_rsi["metrics"]["algorithm_provenance"]
        assert PROVENANCE_REQUIRED_KEYS.issubset(prov_rsi.keys())
        assert prov_rsi["engine"] == "rsi"
        assert prov_rsi["algorithmMode"] == "rsi"

        st_uni, d_uni = _http_json(
            f"{base_url}/api/v2/pack", method="POST", body=_sample_payload(algorithmMode="unified"),
        )
        assert st_uni == 200
        prov_uni = d_uni["metrics"]["algorithm_provenance"]
        assert prov_uni["engine"] == "unified"
        assert prov_uni["solver"] == "UnifiedSolver"

    def test_progressive_endpoint_requires_saas_auth_when_enabled(self, isolated_server, monkeypatch):
        base_url, _ = isolated_server
        monkeypatch.setenv("AICIVS_PROGRESSIVE_EXPERIMENT", "1")
        monkeypatch.setenv("AICIVS_SAAS_MODE", "1")
        status, data = _http_json(
            f"{base_url}/api/v1/loading/jobs/progressive",
            method="POST",
            body=_sample_payload(),
        )
        assert status == 401
        assert data["success"] is False

    def test_build_algorithm_provenance_helper_fields(self):
        plan = resolve_solver_engine("rsi")
        prov = build_algorithm_provenance(dispatch=plan)
        assert PROVENANCE_REQUIRED_KEYS.issubset(prov.keys())
        assert prov["engine"] == "rsi"

    def test_compact_progress_item_supports_dict_and_placement_object(self):
        from backend.api.service import LoadingAPIService
        from backend.solver_v2.domain.models import Orientation3D, Placement, PlacementContext, Point3D

        svc = LoadingAPIService()
        svc.begin_progress("job_p", total=2)

        plc = Placement(
            placement_id="P1", instance_id="I1", sku_id="SKU_OBJ",
            position=Point3D(x=1.23456, y=0.5, z=0.0),
            orientation=Orientation3D(dx=0.6, dy=0.4, dz=0.3, name="LWH", is_upright=True),
            weight_kg=10.0, context=PlacementContext.MAIN_WALL, step_index=3,
        )
        dct = {"step": 4, "sku_id": "SKU_DICT", "x": 2.0, "y": 0.5, "z": 0.0,
               "dx": 0.5, "dy": 0.4, "dz": 0.3, "orientation": "WLH", "context": "GAP_FILL"}
        svc.apply_progress_event("job_p", {"type": "snapshot", "trial": 1, "placements": [plc, dct]})
        snap = svc.get_progress("job_p")
        assert snap["placed"] == 2
        assert len(snap["items"]) == 2
        assert snap["items"][0]["sku"] == "SKU_OBJ"
        assert snap["items"][0]["x"] == 1.2346
        assert snap["items"][0]["orientation"] == "LWH"
        assert snap["items"][0]["context"] == "MAIN_WALL"
        assert snap["items"][1]["sku"] == "SKU_DICT"

    def test_pack_pipeline_default_budget_and_single_delivery_gate(self, isolated_server, monkeypatch):
        import backend.api.pack_pipeline as pp

        assert pp.DEFAULT_TIME_BUDGET_S == 20.0
        calls = []
        orig_eval = pp.evaluate_delivery

        def _counting_eval(*args, **kwargs):
            calls.append(1)
            return orig_eval(*args, **kwargs)

        monkeypatch.setattr(pp, "evaluate_delivery", _counting_eval)
        base_url, _ = isolated_server
        payload = _sample_payload()
        payload.pop("timeBudgetSec", None)
        st, data = _http_json(f"{base_url}/api/v2/pack", method="POST", body=payload)
        assert st == 200
        assert data["metrics"]["algorithm_provenance"]["timeBudgetSec"] == 20.0
        assert len(calls) == 1, f"同一方案不应重复跑 evaluate_delivery，实际调用 {len(calls)} 次"

    def test_pallet_unwrapper_forwards_budget_seed_and_solver_factory(self):
        from backend.solver_v2.domain.models import BoxDim, CargoSKU, ContainerSpec, QuantityPlan
        from backend.solver_v2.palletization.pallet_unwrapper import solve_palletized
        from backend.solver_v2.solver.unified_solver import UnifiedSolver

        captured = {}

        class _SpySolver:
            def __init__(self, cont):
                self._inner = UnifiedSolver(cont)

            def solve(self, cargo_list, **kwargs):
                captured["seed"] = kwargs.get("seed")
                captured["time_budget"] = kwargs.get("time_budget")
                return self._inner.solve(cargo_list, **kwargs)

        cont = ContainerSpec(code="40HQ", inner_dim=BoxDim(12.024, 2.35, 2.69), max_payload_kg=26000.0)
        sku = CargoSKU(sku_id="S1", name="S1", box=BoxDim(0.5, 0.4, 0.3), weight_kg=10.0, quantity=QuantityPlan(required=12))
        res = solve_palletized(
            cont, [sku], pallet_code="EUR_EPAL", time_budget=3.5, seed=77,
            solver_factory=lambda c: _SpySolver(c),
        )
        assert captured == {"seed": 77, "time_budget": 3.5}
        assert res.pallet_count >= 1
        assert res.unwrapped_issues == []
