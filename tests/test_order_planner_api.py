"""订单级多柜 API 服务测试（解析 / 异步任务 / 路由）。

使用 FakePlanner + FakeLoadingAPI，不跑真实 3D 求解；真实求解器集成测试见
tests/test_order_planner_integration.py（M2 后续）。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from backend.api.orders import (
    OrderJobStore,
    OrderPlanService,
    parse_order_payload,
    safe_order_id,
)
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.planning import (
    ContainerOption,
    ContainerPlan,
    OrderPlan,
    OrderPlanRequest,
)


# ------------------------------------------------------------------ 测试替身


class FakeLoadingAPI:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def register_solver_output(self, job_id, solution, container, cargo,
                               plan_group_id=None, **kwargs):
        self.calls.append({
            "job_id": job_id,
            "container": container.code,
            "cargo": [c.sku_id for c in cargo],
            "plan_group_id": plan_group_id,
        })
        return {
            "id": job_id,
            "metrics": {
                "delivery_gate": {"verdict": "PASS", "checks": []},
                "sequence_feasible": True,
                "utilization_pct": 50.0,
                "placement_count": 2,
                "total_weight_kg": 20.0,
            },
        }


class FakePlanner:
    def __init__(self, plan: OrderPlan, delay: float = 0.0) -> None:
        self.plan_obj = plan
        self.delay = delay

    def plan(self, request: OrderPlanRequest) -> OrderPlan:
        if self.delay:
            time.sleep(self.delay)
        return self.plan_obj


def _spec(code: str = "20GP"):
    return InputAdapter.parse_container({
        "code": code,
        "usable": {"L": 5.9, "W": 2.35, "H": 2.39},
        "maxPayloadKg": 28000,
    })


def _cargo():
    return InputAdapter.parse_cargo_list([
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 1.0,
         "weight": 10, "quantity": 2, "unloadStop": 1},
    ])


def _request(max_containers: int = 2) -> OrderPlanRequest:
    return OrderPlanRequest(
        cargo_list=_cargo(),
        container_options=[ContainerOption("20GP", _spec(), cost=100.0)],
        objective="MIN_COST",
        max_containers=max_containers,
        total_time_budget_s=10.0,
        per_container_time_budget_s=1.0,
        final_time_budget_s=0.0,
        random_seed=42,
    )


def _fake_plan() -> OrderPlan:
    container = ContainerPlan(
        index=1,
        option=ContainerOption("20GP", _spec(), cost=100.0),
        assigned={"A": 2},
        solution=SimpleNamespace(),  # FakeLoadingAPI 不读取
        placed={"A": 2},
        utilization_pct=50.0,
        weight_kg=20.0,
        seed=42,
        stops=[{"stop": 1, "quantity": 2, "volume_m3": 2.0,
                "region": {"x_start": 0.0, "x_end": 3.0}}],
    )
    return OrderPlan(
        feasible=True,
        objective="MIN_COST",
        containers=[container],
        unplaced=[],
        suggestions=[],
        metrics={
            "containerCount": 1,
            "byType": {"20GP": 1},
            "totalCost": 100.0,
            "currency": "USD",
            "avgUtilizationPct": 50.0,
            "rigidCompletionPct": 100.0,
            "unplacedCartons": 0,
            "worstGateVerdict": "PASS",
        },
        runtime_ms=1.0,
        candidate="fake",
    )


def _payload() -> Dict[str, Any]:
    return {
        "manifest": [
            {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 1.0,
             "weight": 10, "quantity": 2, "unloadStop": 1},
        ],
        "containerTypes": [
            {"code": "20GP", "usable": {"L": 5.9, "W": 2.35, "H": 2.39},
             "maxPayloadKg": 28000, "cost": 100, "currency": "USD"},
        ],
        "objective": "MIN_COST",
        "maxContainers": 2,
        "timeBudgetSec": 10,
        "perContainerTimeBudgetSec": 1,
        "finalTimeBudgetSec": 0,
    }


def _wait_status(service: OrderPlanService, order_id: str, timeout: float = 3.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    record: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        record = service.get(order_id) or {}
        if record.get("status") in ("complete", "partial", "failed", "cancelled"):
            return record
        time.sleep(0.02)
    return record


# ------------------------------------------------------------------ 解析


class TestParseOrderPayload:
    def test_defaults_and_multi_stop(self):
        request = parse_order_payload(_payload())
        assert request.objective == "MIN_COST"
        assert len(request.cargo_list) == 1
        assert request.cargo_list[0].unload_stop == 1
        assert request.container_options[0].code == "20GP"
        assert request.container_options[0].cost == 100.0
        assert request.solver_options, "应复用单柜门区安全默认值"

    def test_missing_manifest_rejected(self):
        with pytest.raises(ValueError, match="manifest"):
            parse_order_payload({"containerTypes": []})

    def test_duplicate_container_codes_rejected(self):
        payload = _payload()
        payload["containerTypes"].append(dict(payload["containerTypes"][0]))
        with pytest.raises(ValueError, match="重复"):
            parse_order_payload(payload)

    def test_invalid_objective_rejected(self):
        payload = _payload()
        payload["objective"] = "CHEAPEST"
        with pytest.raises(ValueError, match="objective"):
            parse_order_payload(payload)

    def test_safe_order_id(self):
        assert safe_order_id("ord_123-abc") == "ord_123-abc"
        assert safe_order_id("../etc/passwd") is None


# ------------------------------------------------------------------ 任务存储


class TestOrderJobStore:
    def test_lru_eviction_and_ttl(self):
        clock = [0.0]
        store = OrderJobStore(max_jobs=2, ttl_s=10.0, clock=lambda: clock[0])
        store.put("a", {"status": "queued"})
        clock[0] = 1.0
        store.put("b", {"status": "queued"})
        clock[0] = 2.0
        store.put("c", {"status": "queued"})
        assert store.get("a") is None
        assert store.get("b") is not None
        clock[0] = 20.0
        assert store.get("b") is None
        assert store.get("c") is None


# ------------------------------------------------------------------ 异步服务


class TestOrderPlanService:
    def test_submit_complete_and_register_3d_job(self):
        loading = FakeLoadingAPI()
        service = OrderPlanService(
            loading_api=loading,
            planner_factory=lambda: FakePlanner(_fake_plan()),
        )
        try:
            record = service.submit(_request(), order_id="ord_test_1")
            # 假求解器极快，submit 返回时可能已经完成；三者都合法。
            assert record["status"] in ("queued", "running", "complete")
            final = _wait_status(service, "ord_test_1")
            assert final["status"] == "complete", final
            result = final["result"]
            assert result["feasible"] is True
            assert result["summary"]["containerCount"] == 1
            assert result["containers"][0]["gateVerdict"] == "PASS"
            assert result["containers"][0]["solutionId"] == "ord_test_1_c1"
            assert result["containers"][0]["stopOrder"] == [1]
            assert loading.calls and loading.calls[0]["job_id"] == "ord_test_1_c1"
        finally:
            service.shutdown()

    def test_idempotent_submit_same_order_id(self):
        service = OrderPlanService(
            loading_api=FakeLoadingAPI(),
            planner_factory=lambda: FakePlanner(_fake_plan()),
        )
        try:
            first = service.submit(_request(), order_id="ord_same")
            final = _wait_status(service, "ord_same")
            assert final["status"] == "complete"
            second = service.submit(_request(), order_id="ord_same")
            assert second["orderId"] == first["orderId"]
            assert second["status"] == "complete"
        finally:
            service.shutdown()

    def test_cancel_running_task(self):
        service = OrderPlanService(
            loading_api=FakeLoadingAPI(),
            planner_factory=lambda: FakePlanner(_fake_plan(), delay=0.2),
        )
        try:
            service.submit(_request(), order_id="ord_cancel")
            time.sleep(0.02)
            service.cancel("ord_cancel")
            final = _wait_status(service, "ord_cancel")
            assert final.get("cancelRequested") is True
            assert final["status"] in ("cancelled", "complete")
        finally:
            service.shutdown()

    def test_invalid_order_id_rejected(self):
        service = OrderPlanService(
            loading_api=FakeLoadingAPI(),
            planner_factory=lambda: FakePlanner(_fake_plan()),
        )
        try:
            with pytest.raises(ValueError, match="orderId"):
                service.submit(_request(), order_id="../bad")
        finally:
            service.shutdown()

    def test_order_max_workers_env_and_parallel_execution(self, monkeypatch):
        monkeypatch.delenv("AICIVS_ORDER_MAX_WORKERS", raising=False)
        svc_default = OrderPlanService(loading_api=FakeLoadingAPI())
        try:
            assert 2 <= svc_default.max_workers <= 4
        finally:
            svc_default.shutdown()

        monkeypatch.setenv("AICIVS_ORDER_MAX_WORKERS", "3")
        svc_env = OrderPlanService(
            loading_api=FakeLoadingAPI(),
            planner_factory=lambda: FakePlanner(_fake_plan(), delay=0.15),
        )
        try:
            assert svc_env.max_workers == 3
            t0 = time.monotonic()
            for idx in range(3):
                svc_env.submit(_request(), order_id=f"ord_par_{idx}")
            for idx in range(3):
                final = _wait_status(svc_env, f"ord_par_{idx}", timeout=3.0)
                assert final["status"] == "complete"
            elapsed = time.monotonic() - t0
            assert elapsed < 0.40  # 3 个各 0.15s 的任务并行完成，而非串行 0.45s+
        finally:
            svc_env.shutdown()


# ------------------------------------------------------------------ HTTP 路由


def _http_json(base_url: str, method: str, path: str,
               body: Optional[Dict[str, Any]] = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"{base_url}{path}", data=data,
        headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


class TestOrderRoutes:
    def test_post_plan_then_poll(self, monkeypatch):
        import backend.server as srv

        service = OrderPlanService(
            loading_api=FakeLoadingAPI(),
            planner_factory=lambda: FakePlanner(_fake_plan()),
        )
        monkeypatch.setattr(srv, "ORDER_PLAN_SERVICE", service)
        monkeypatch.delenv("AICIVS_SAAS_MODE", raising=False)
        monkeypatch.delenv("AICIVS_API_TOKEN", raising=False)

        httpd = srv.ThreadedHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            status, body = _http_json(base, "POST", "/api/v1/orders/plan", _payload())
            # 假求解器可能在提交线程返回前就完成：202=已入队，200=已完成。
            assert status in (200, 202), (status, body)
            order_id = body["orderId"]
            assert body["statusUrl"] == f"/api/v1/orders/{order_id}"

            final = {}
            for _ in range(100):
                status, final = _http_json(base, "GET", f"/api/v1/orders/{order_id}")
                if final.get("status") in ("complete", "partial", "failed", "cancelled"):
                    break
                time.sleep(0.02)
            assert status == 200
            assert final["status"] == "complete", final
            assert final["result"]["containers"][0]["solutionId"] == f"{order_id}_c1"
        finally:
            httpd.shutdown()
            httpd.server_close()
            service.shutdown()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
