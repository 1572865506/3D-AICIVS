"""订单级多柜规划 API 服务（M2）。

用途：
    把 OrderPlanner 包装成异步订单任务：
    - POST /api/v1/orders/plan 入队，立即返回 orderId；
    - GET  /api/v1/orders/{id} 轮询进度/结果；
    - POST /api/v1/orders/{id}/cancel 请求取消。

输入 / 输出：
    - 输入：HTTP payload（manifest、containerTypes、objective、预算等）；
    - 输出：订单任务记录；每柜注册为独立 LoadingAPIService job，供 3D 拉取。

被谁调用：
    backend/server.py（路由挂载）、tests/test_order_planner_api.py。

约束：
    - 只调用 UnifiedSolver；订单编排层不改 PASS1–5；
    - 未装刚性件保留在 unplaced，不静默丢弃；
    - 异步任务失败只影响该订单，不拖垮 HTTP 线程。
"""

from __future__ import annotations

import copy
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from backend.api.request_limits import MAX_SKUS, validate_manifest_size
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.planning import (
    OBJECTIVE_MIN_COST,
    SUPPORTED_OBJECTIVES,
    ContainerOption,
    OrderPlanRequest,
    OrderPlanner,
)
from backend.solver_v2.planning.allocation import manifest_for_quantities

# 订单级限额（与单柜请求分开：订单要做多次求解，预算上限更高）。
MAX_ORDER_CONTAINERS = int(os.environ.get("AICIVS_MAX_ORDER_CONTAINERS", "20"))
MAX_ORDER_BUDGET_S = float(os.environ.get("AICIVS_MAX_ORDER_BUDGET_S", "300"))
DEFAULT_ORDER_BUDGET_S = 120.0
MAX_CONTAINER_BUDGET_S = 60.0
DEFAULT_CONTAINER_BUDGET_S = 8.0
DEFAULT_FINAL_BUDGET_S = 12.0

# 缺省柜型（请求不传 containerTypes 时使用 40HQ，运费 0）。
DEFAULT_CONTAINERS: Dict[str, Dict[str, Any]] = {
    "20GP": {"L": 5.898, "W": 2.352, "H": 2.393, "maxPayloadKg": 28000.0},
    "40GP": {"L": 12.032, "W": 2.352, "H": 2.393, "maxPayloadKg": 26700.0},
    "40HQ": {"L": 12.032, "W": 2.352, "H": 2.698, "maxPayloadKg": 26500.0},
    "45HQ": {"L": 13.556, "W": 2.352, "H": 2.698, "maxPayloadKg": 26500.0},
}

_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _invalid(message: str) -> None:
    raise ValueError(f"ORDER_INPUT_INVALID: {message}")


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _clamp_number(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if number != number:  # NaN
        number = default
    return max(low, min(high, number))


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def safe_order_id(raw: Any) -> Optional[str]:
    """校验客户端传入的 orderId，防止路径/ID 注入。"""
    if raw is None:
        return None
    value = str(raw).strip()
    return value if _ORDER_ID_RE.match(value) else None


def parse_order_payload(payload: Dict[str, Any]) -> OrderPlanRequest:
    """把 HTTP payload 转成 OrderPlanRequest；非法输入抛 ValueError。"""
    if not isinstance(payload, dict):
        _invalid("请求体必须是 JSON 对象")

    raw_manifest = payload.get("manifest") or payload.get("cargo") or payload.get("sku") or []
    if not isinstance(raw_manifest, list) or not raw_manifest:
        _invalid("manifest 不能为空，且必须是数组")
    cargo = InputAdapter.parse_cargo_list(raw_manifest)
    if len(cargo) > MAX_SKUS:
        _invalid(f"SKU 数 {len(cargo)} 超过上限 {MAX_SKUS}")
    validate_manifest_size(cargo)
    if not cargo:
        _invalid("manifest 解析后为空")

    raw_types = payload.get("containerTypes") or payload.get("containers") or []
    if raw_types and not isinstance(raw_types, list):
        _invalid("containerTypes 必须是数组")
    options: List[ContainerOption] = []
    seen_codes = set()
    for raw in raw_types:
        if not isinstance(raw, dict):
            _invalid("containerTypes 的每一项必须是对象")
        spec = InputAdapter.parse_container(raw)
        if spec.code in seen_codes:
            _invalid(f"containerTypes 存在重复 code: {spec.code}")
        seen_codes.add(spec.code)
        cost = _clamp_number(raw.get("cost"), 0.0, 0.0, 1e12)
        available = raw.get("available")
        options.append(ContainerOption(
            code=spec.code,
            spec=spec,
            cost=cost,
            currency=str(raw.get("currency") or "USD").upper()[:8],
            available=(None if available is None else _clamp_int(available, 0, 0, 10000)),
        ))
    if not options:
        spec = InputAdapter.parse_container({
            "code": "40HQ",
            "usable": DEFAULT_CONTAINERS["40HQ"],
            "maxPayloadKg": DEFAULT_CONTAINERS["40HQ"]["maxPayloadKg"],
        })
        options.append(ContainerOption("40HQ", spec, 0.0))

    objective = str(payload.get("objective") or OBJECTIVE_MIN_COST).upper()
    if objective not in SUPPORTED_OBJECTIVES:
        _invalid(f"objective 必须是 {SUPPORTED_OBJECTIVES}")

    total_budget = _clamp_number(
        payload.get("timeBudgetSec"), DEFAULT_ORDER_BUDGET_S, 1.0, MAX_ORDER_BUDGET_S)
    per_budget = _clamp_number(
        payload.get("perContainerTimeBudgetSec"), DEFAULT_CONTAINER_BUDGET_S,
        0.5, MAX_CONTAINER_BUDGET_S)
    final_budget = _clamp_number(
        payload.get("finalTimeBudgetSec"), DEFAULT_FINAL_BUDGET_S,
        0.0, MAX_CONTAINER_BUDGET_S)
    max_containers = _clamp_int(
        payload.get("maxContainers"), MAX_ORDER_CONTAINERS, 1, MAX_ORDER_CONTAINERS)
    policy = str(payload.get("policy") or payload.get("planStrategy") or "SAFETY_FIRST").upper()

    # 与单柜产品路径共用同一套门区安全默认值。
    from backend.api.solver_dispatch import resolve_solver_engine
    from backend.solver_v2.evaluation.product import build_product_options

    dispatch = resolve_solver_engine(
        payload.get("algorithmMode") or payload.get("algorithm_mode"),
        allow_proto=False,
    )
    solver_options = build_product_options(cargo, policy=policy, payload=payload)
    # 订单规划放行正式模式，拒绝 proto_ems*，并把规范化后的模式透传给求解器工厂。
    solver_options["algorithm_mode"] = dispatch.algorithm_mode

    return OrderPlanRequest(
        cargo_list=cargo,
        container_options=options,
        objective=objective,
        max_containers=max_containers,
        total_time_budget_s=total_budget,
        per_container_time_budget_s=per_budget,
        final_time_budget_s=final_budget,
        mode=str(payload.get("mode") or "BALANCED").upper(),
        policy=policy,
        random_seed=_clamp_int(payload.get("randomSeed"), 42, 0, 2**31 - 1),
        include_elastic=_as_bool(payload.get("includeElastic"), True),
        multi_stop=_as_bool(payload.get("multiStop"), True),
        solver_options=solver_options,
    )


class OrderJobStore:
    """订单任务存储：LRU + 空闲 TTL，线程安全；返回深拷贝避免外部篡改。"""

    def __init__(self, max_jobs: int = 32, ttl_s: float = 3600.0,
                 clock=None) -> None:
        self._records: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._lock = threading.RLock()
        self._max_jobs = max(1, int(max_jobs))
        self._ttl_s = max(1.0, float(ttl_s))
        self._clock = clock or time.monotonic

    def put(self, order_id: str, record: Dict[str, Any]) -> List[str]:
        with self._lock:
            now = self._clock()
            record["lastAccess"] = now
            self._records[order_id] = record
            self._records.move_to_end(order_id)
            return self._evict_locked(now)

    def get(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            now = self._clock()
            self._evict_locked(now)
            record = self._records.get(order_id)
            if record is None:
                return None
            if now - float(record.get("lastAccess", now)) > self._ttl_s:
                self._records.pop(order_id, None)
                return None
            record["lastAccess"] = now
            self._records.move_to_end(order_id)
            return copy.deepcopy(record)

    def update(self, order_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            record = self._records.get(order_id)
            if record is None:
                return None
            record.update(fields)
            record["updatedAt"] = time.time()
            record["lastAccess"] = self._clock()
            return copy.deepcopy(record)

    def cancel(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            record = self._records.get(order_id)
            if record is None:
                return None
            record["cancelRequested"] = True
            if record.get("status") == "queued":
                record["status"] = "cancelled"
                record["stage"] = "done"
                record["updatedAt"] = time.time()
            return copy.deepcopy(record)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def _evict_locked(self, now: float) -> List[str]:
        evicted: List[str] = []
        while self._records:
            first_id = next(iter(self._records))
            first = self._records[first_id]
            expired = now - float(first.get("lastAccess", now)) > self._ttl_s
            if not expired and len(self._records) <= self._max_jobs:
                break
            self._records.pop(first_id, None)
            evicted.append(first_id)
        return evicted


class _GatedSolver:
    """按单柜求解加全局闸门；避免订单任务与单柜请求同时抢 CPU。"""

    def __init__(self, solver: Any, gate: Any, wait_s: float = 15.0) -> None:
        self._solver = solver
        self._gate = gate
        self._wait_s = max(1.0, float(wait_s))

    def solve(self, *args: Any, **kwargs: Any) -> Any:
        if self._gate is None:
            return self._solver.solve(*args, **kwargs)
        deadline = time.monotonic() + self._wait_s
        while not self._gate.try_acquire():
            if time.monotonic() >= deadline:
                raise RuntimeError("SOLVER_BUSY: 求解器被其他任务占用，请稍后重试")
            time.sleep(0.05)
        try:
            return self._solver.solve(*args, **kwargs)
        finally:
            self._gate.release()


def default_order_max_workers() -> int:
    """默认订单并发工作线程数：优先环境变量，否则 clamp(cpu_count, 2, 4)。"""
    raw = (os.environ.get("AICIVS_ORDER_MAX_WORKERS") or "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return max(2, min(4, os.cpu_count() or 2))


class OrderPlanService:
    """异步订单规划服务。"""

    def __init__(
        self,
        store: Optional[OrderJobStore] = None,
        loading_api: Any = None,
        gate: Any = None,
        planner_factory: Optional[Any] = None,
        max_workers: Optional[int] = None,
    ) -> None:
        self.store = store or OrderJobStore()
        self._loading_api = loading_api
        self._gate = gate
        self.max_workers = default_order_max_workers() if max_workers is None else max(1, int(max_workers))
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="order-plan")
        self._planner_factory = planner_factory or (
            lambda: OrderPlanner(solver_factory=self._solver_factory))

    # -------------------------------------------------------------- 对外接口

    def submit(self, request: OrderPlanRequest, order_id: Optional[str] = None,
               user_id: Optional[str] = None) -> Dict[str, Any]:
        if order_id is not None and safe_order_id(order_id) is None:
            raise ValueError("ORDER_INPUT_INVALID: orderId 只允许字母数字_-，长度 1-64")
        oid = safe_order_id(order_id) or f"ord_{int(time.time() * 1000)}_{os.urandom(4).hex()}"
        existing = self.store.get(oid)
        if existing is not None:
            return existing
        record = {
            "orderId": oid,
            "status": "queued",
            "stage": "queued",
            "userId": user_id,
            "createdAt": time.time(),
            "updatedAt": time.time(),
            "cancelRequested": False,
            "request": {
                "objective": request.objective,
                "maxContainers": request.max_containers,
                "containerCount": len(request.container_options),
                "skuCount": len(request.cargo_list),
            },
            "result": None,
            "error": None,
        }
        self.store.put(oid, record)
        self._executor.submit(self._run, oid, request)
        return self.store.get(oid) or record

    def get(self, order_id: str) -> Optional[Dict[str, Any]]:
        return self.store.get(order_id)

    def cancel(self, order_id: str) -> Optional[Dict[str, Any]]:
        return self.store.cancel(order_id)

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)

    # -------------------------------------------------------------- 后台执行

    def _run(self, order_id: str, request: OrderPlanRequest) -> None:
        current = self.store.get(order_id)
        if current and current.get("cancelRequested"):
            self.store.update(order_id, status="cancelled", stage="done")
            return
        self.store.update(order_id, status="running", stage="filling")
        try:
            planner = self._planner_factory()
            plan = planner.plan(request)
            current = self.store.get(order_id)
            if current and current.get("cancelRequested"):
                self.store.update(order_id, status="cancelled", stage="done")
                return
            self.store.update(order_id, stage="registering")
            public = self._public_result(order_id, plan, request)
            status = "complete" if plan.feasible else "partial"
            self.store.update(order_id, status=status, stage="done",
                              result=public, error=None)
        except Exception as exc:  # 单订单失败不拖垮服务
            self.store.update(order_id, status="failed", stage="done", error={
                "type": type(exc).__name__,
                "message": str(exc),
            })

    # -------------------------------------------------------------- 结果转换

    def _public_result(self, order_id: str, plan: Any, request: OrderPlanRequest) -> Dict[str, Any]:
        containers: List[Dict[str, Any]] = []
        order_provenance: Optional[Dict[str, Any]] = None
        for container in plan.containers:
            cargo = manifest_for_quantities(request.cargo_list, container.assigned)
            solution_id = f"{order_id}_c{container.index}"
            gate: Optional[Dict[str, Any]] = None
            sequence_feasible: Optional[bool] = None
            container_prov: Optional[Dict[str, Any]] = None
            utilization = float(container.utilization_pct)
            placed_count = int(container.placed_count)
            weight_kg = float(container.weight_kg)
            try:
                loading = self._register_container(solution_id, container, cargo, order_id)
                if loading is not None:
                    metrics = loading.get("metrics") or {}
                    gate = metrics.get("delivery_gate")
                    sequence_feasible = metrics.get("sequence_feasible")
                    container_prov = metrics.get("algorithm_provenance")
                    if order_provenance is None and isinstance(container_prov, dict):
                        order_provenance = container_prov
                    utilization = float(metrics.get("utilization_pct") or utilization)
                    placed_count = int(metrics.get("placement_count") or placed_count)
                    weight_kg = float(metrics.get("total_weight_kg") or weight_kg)
            except Exception as exc:
                container.warnings.append(f"3D job 注册失败: {exc}")
            gate_verdict = (gate or {}).get("verdict") if isinstance(gate, dict) else None
            containers.append({
                "index": int(container.index),
                "type": container.option.code,
                "cost": float(container.option.cost),
                "currency": container.option.currency,
                "placed": [
                    {"sku": sku_id, "qty": int(qty)}
                    for sku_id, qty in sorted(container.placed.items())
                ],
                "placedCount": placed_count,
                "utilizationPct": round(utilization, 2),
                "weightKg": round(weight_kg, 2),
                "stops": container.stops,
                "stopOrder": [s.get("stop") for s in container.stops],
                "gateVerdict": str(gate_verdict or "UNKNOWN").upper(),
                "gate": gate,
                "sequenceFeasible": sequence_feasible,
                "algorithm_provenance": container_prov,
                "solutionId": solution_id,
                "loadingApiBase": f"/api/v1/loading/{solution_id}",
                "seed": int(container.seed),
                "warnings": list(container.warnings),
            })

        stop_values = {st.get("stop") for c in containers for st in (c.get("stops") or [])}
        # 订单汇总的 gate 以每柜真实交付门禁为准（planner 阶段尚未注册 3D job）。
        gate_rank = {"PASS": 0, "WARN": 1, "REJECT": 2}
        worst_gate = str(plan.metrics.get("worstGateVerdict") or "UNKNOWN").upper()
        for item in containers:
            verdict = str(item.get("gateVerdict") or "").upper()
            if verdict in gate_rank and (worst_gate not in gate_rank
                                         or gate_rank[verdict] > gate_rank[worst_gate]):
                worst_gate = verdict
        summary = {
            "containerCount": int(plan.metrics.get("containerCount", len(containers))),
            "byType": plan.metrics.get("byType") or {},
            "totalCost": float(plan.metrics.get("totalCost", 0.0)),
            "currency": plan.metrics.get("currency", "USD"),
            "avgUtilizationPct": float(plan.metrics.get("avgUtilizationPct", 0.0)),
            "rigidCompletionPct": float(plan.metrics.get("rigidCompletionPct", 0.0)),
            "unplacedCartons": int(plan.metrics.get("unplacedCartons", 0)),
            "worstGateVerdict": worst_gate,
            "runtimeMs": float(plan.runtime_ms),
            "stopCount": len(stop_values),
        }
        return {
            "orderId": order_id,
            "feasible": bool(plan.feasible),
            "objective": plan.objective,
            "candidate": plan.candidate,
            "summary": summary,
            "containers": containers,
            "algorithm_provenance": order_provenance,
            "unplaced": plan.unplaced,
            "suggestions": plan.suggestions,
            "warnings": plan.warnings,
            "deadlineExceeded": bool(plan.deadline_exceeded),
        }

    def _register_container(self, solution_id: str, container: Any,
                            cargo: List[Any], order_id: str) -> Optional[Dict[str, Any]]:
        if container.solution is None:
            return None
        api = self._get_loading_api()
        if api is None:
            return None
        from backend.api.solver_dispatch import build_algorithm_provenance
        prov = build_algorithm_provenance(
            solution=container.solution,
            extra={"orderId": order_id, "profile": "STRICT_A"},
        )
        return api.register_solver_output(
            solution_id,
            container.solution,
            container.option.spec,
            cargo,
            plan_group_id=order_id,
            algorithm_provenance=prov,
        )

    def _get_loading_api(self) -> Any:
        if self._loading_api is None:
            from backend.api.service import DEFAULT_LOADING_API

            self._loading_api = DEFAULT_LOADING_API
        return self._loading_api

    def _solver_factory(self, spec: Any, algorithm_mode: Optional[str] = None) -> Any:
        from backend.api.solver_dispatch import create_solver_for_mode

        solver, _ = create_solver_for_mode(spec, algorithm_mode=algorithm_mode, allow_proto=False)
        return _GatedSolver(solver, self._gate) if self._gate is not None else solver
