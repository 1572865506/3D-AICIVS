"""统一求解引擎分发、运行态健康元数据与 Provenance 构造（单一真源）。

用途：
- resolve_solver_engine() 进行 algorithmMode 白名单校验与引擎路由解析；
- create_solver_for_mode() 供单柜 API、OrderPlanner 等统一实例化求解器；
- get_runtime_health_meta() 返回 rsi_snapshot_id、policy_loaded、accel_backend；
- build_algorithm_provenance() 统一全链路 algorithm_provenance 标准字段。

输入/输出：algorithm_mode、allow_proto、ContainerSpec -> SolverDispatchPlan / 求解器 / 元数据。
被谁调用：server.py、orders.py、service.py、planner_fill.py。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any, Dict, Optional, Sequence, Tuple

OFFICIAL_SOLVER_MODES: Tuple[str, ...] = ("rsi", "v2", "unified", "auto")
PROTO_SOLVER_MODES: Tuple[str, ...] = ("proto_ems", "proto_ems_flex6")


class SolverDispatchError(ValueError):
    """非法或未启用的 algorithmMode 异常（HTTP 层映射为 400）。"""

    def __init__(self, message: str, *, code: str = "INVALID_ALGORITHM_MODE", status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class SolverDispatchPlan:
    """求解引擎分发决策。"""

    algorithm_mode: str
    engine: str
    solver_name: str
    is_proto: bool
    use_engine_adapter: bool


def resolve_default_algorithm_mode() -> str:
    """未显式传 algorithmMode 时，按 AICIVS_SOLVER_MODE（默认 'rsi'）解析。"""
    raw = os.environ.get("AICIVS_SOLVER_MODE", "rsi").strip().lower()
    if not raw:
        return "rsi"
    if raw == "legacy":
        return "unified"
    return raw if raw in OFFICIAL_SOLVER_MODES else "rsi"


def proto_modes_enabled() -> bool:
    """原型模式仅在 AICIVS_ENABLE_PROTO_MODES=1 时允许启用。"""
    return os.environ.get("AICIVS_ENABLE_PROTO_MODES", "").strip() == "1"


def resolve_solver_engine(
    algorithm_mode: Optional[str] = None, *, allow_proto: Optional[bool] = None,
) -> SolverDispatchPlan:
    """解析并校验 algorithmMode，返回言行一致的求解引擎分发方案。"""
    raw = "" if algorithm_mode is None else str(algorithm_mode).strip().lower()
    mode = resolve_default_algorithm_mode() if not raw else raw
    if mode in OFFICIAL_SOLVER_MODES:
        names = {
            "rsi": "RSISolverFacade", "v2": "GeneralEngine(v2)",
            "auto": "GeneralEngine(auto)", "unified": "UnifiedSolver",
        }
        return SolverDispatchPlan(mode, mode, names[mode], False, mode in ("rsi", "v2", "auto"))
    if mode in PROTO_SOLVER_MODES:
        can_proto = proto_modes_enabled() if allow_proto is None else bool(allow_proto)
        if not can_proto:
            raise SolverDispatchError(
                f"原型算法模式 {mode!r} 未启用（需设置 AICIVS_ENABLE_PROTO_MODES=1）",
                code="PROTO_MODE_DISABLED", status_code=400,
            )
        return SolverDispatchPlan(mode, mode, f"UnifiedSolver({mode})", True, False)
    raise SolverDispatchError(
        f"不支持的 algorithmMode: {algorithm_mode!r}，允许值为 {OFFICIAL_SOLVER_MODES}",
        code="INVALID_ALGORITHM_MODE", status_code=400,
    )


def engine_plan_to_solver_solution(engine_plan: Any, container_spec: Any, cargo_skus: Sequence[Any]) -> Any:
    """将 EnginePlan 转换为标准 SolverSolution，并保留引擎遥测元数据。"""
    from backend.solver_v2.diagnostics.cavity_analyzer import analyze_cavities
    from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
    from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator

    placements = list(engine_plan.raw_placements)
    skus_list = list(cargo_skus)
    meta = dict(getattr(engine_plan, "metadata", None) or {})
    val_res = IndependentGlobalValidator.validate(container_spec, placements, skus_list)
    cav_report = analyze_cavities(container_spec, placements, skus_list, options=meta)
    telemetry = SolverTelemetry()
    telemetry.solver_time_ms = round(float(engine_plan.runtime_s) * 1000.0, 2)
    telemetry.cavity_diagnostics = cav_report["cavities"]
    telemetry.wall_plan_search_metrics = {
        "engine": str(getattr(engine_plan, "engine", "") or ""),
        "engine_metadata": meta,
        "cavity_summary": cav_report["summary"],
    }
    return SolverSolution(
        status=str(engine_plan.status), container=container_spec, placements=placements,
        placed_count=len(placements), unplaced_count=int(engine_plan.score.unplaced_count),
        volume_utilization_pct=float(engine_plan.score.volume_utilization_pct),
        total_weight_kg=float(engine_plan.score.total_weight_kg),
        validation_result=val_res, telemetry=telemetry,
    )


class _EngineAdapterSolver:
    """将 solve_with_engine 包装为兼容 UnifiedSolver.solve() 的求解器。"""

    def __init__(self, container_spec: Any, engine: str) -> None:
        self._container_spec, self._engine = container_spec, engine

    def solve(self, cargo_list: Sequence[Any], mode: str = "BALANCED", seed: int = 42,
              time_budget: Optional[float] = None, options: Optional[Dict[str, Any]] = None,
              **kwargs: Any) -> Any:
        from backend.solver_v2.engine.adapter import solve_with_engine
        opts = {**dict(options or {}), **kwargs}
        budget = float(time_budget if time_budget is not None else opts.get("time_budget", 10.0))
        plan = solve_with_engine(
            self._container_spec, list(cargo_list), engine=self._engine,
            budget_s=budget, seed=int(seed), options=opts,
        )
        return engine_plan_to_solver_solution(plan, self._container_spec, cargo_list)


def create_solver_for_mode(
    container_spec: Any, algorithm_mode: Optional[str] = None, *, allow_proto: Optional[bool] = None,
) -> Tuple[Any, SolverDispatchPlan]:
    """按分发策略创建统一接口求解器（供 OrderPlanner 与单柜路由复用）。"""
    plan = resolve_solver_engine(algorithm_mode, allow_proto=allow_proto)
    if plan.engine == "rsi":
        from backend.solver_v2.rsi.facade import RSISolverFacade
        return RSISolverFacade(container_spec), plan
    if plan.use_engine_adapter:
        return _EngineAdapterSolver(container_spec, plan.engine), plan
    from backend.solver_v2.solver.unified_solver import UnifiedSolver
    return UnifiedSolver(container_spec), plan


def get_runtime_health_meta() -> Dict[str, Any]:
    """返回 /api/v1/health 所需的 RSI 快照、策略权重与加速核状态。"""
    accel_backend = "python"
    try:
        from backend.solver_v2.engine._accel import accel_info
        accel_backend = str(accel_info().get("backend") or "python")
    except Exception:
        pass
    snapshot_id, policy_id, policy_loaded = None, None, False
    try:
        from backend.solver_v2.rsi.archive import MAPElitesArchive
        from backend.solver_v2.rsi.nn_infer import load_policy_hook_with_status
        from backend.solver_v2.rsi.routing import resolve_genome
        arch = MAPElitesArchive()
        snapshot_id = arch.get_active_state().get("active_snapshot_id")
        policy_id = getattr(resolve_genome(arch, "general_standard").operators, "policy_id", None)
        if policy_id:
            fn, _ = load_policy_hook_with_status(arch.data_dir, policy_id, niche="general_standard")
            policy_loaded = fn is not None
        else:
            policy_loaded = True
    except Exception:
        pass
    return {
        "rsi_snapshot_id": snapshot_id,
        "policy_id": policy_id,
        "policy_loaded": policy_loaded,
        "accel_backend": accel_backend,
    }


def build_algorithm_provenance(
    *, dispatch: Optional[SolverDispatchPlan] = None,
    engine_metadata: Optional[Dict[str, Any]] = None,
    solution: Any = None, extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """构造全链路标准 algorithm_provenance 字典。"""
    wall = getattr(getattr(solution, "telemetry", None), "wall_plan_search_metrics", None) or {}
    meta = dict(engine_metadata or wall.get("engine_metadata") or {})
    engine = (dispatch.engine if dispatch else None) or wall.get("engine") or meta.get("engine")
    if not engine:
        engine = "unified" if type(solution).__name__ != "EnginePlan" else "rsi"
    algo_mode = (dispatch.algorithm_mode if dispatch else None) or engine
    solver_name = (dispatch.solver_name if dispatch else None) or (
        "RSISolverFacade" if engine == "rsi" else
        f"GeneralEngine({engine})" if engine in ("v2", "auto") else "UnifiedSolver"
    )
    accel_backend = meta.get("accel_backend") or get_runtime_health_meta().get("accel_backend", "python")
    prov: Dict[str, Any] = {
        "engine": engine, "algorithmMode": algo_mode, "solver": solver_name,
        "routingMode": meta.get("routing_mode"), "niche": meta.get("niche"),
        "routedGroup": meta.get("routed_group"), "snapshotId": meta.get("snapshot_id"),
        "genomeId": meta.get("genome_id"), "generation": meta.get("generation"),
        "policyId": meta.get("policy_id"), "policyLoaded": bool(meta.get("policy_loaded", False)),
        "policyError": meta.get("policy_error"), "accelBackend": accel_backend,
        "budgetMode": meta.get("budget_mode"), "stepsUsed": meta.get("steps_used"),
        "maxSteps": meta.get("max_steps"),
    }
    if extra:
        prov.update(extra)
    return prov
