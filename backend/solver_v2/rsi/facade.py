"""
RSI 生产求解门面与单/多柜统一兼容适配器（RSISolverFacade & solve_rsi_plan）。

用途：
- 提取货单 ManifestFeatures -> 识别 6 大场景 Niche -> 加载激活的特种兵基因组与进化算子；
- 调用 engine 主干求解，并强制经过 validate_plan_hard_constraints 与 IndependentGlobalValidator 双重复检；
- 暴露与 UnifiedSolver.solve() 完全一致的 RSISolverFacade 接口，无缝接入 server.py 与 OrderPlanner；
- 在线实战发现低分难单时自动脱敏写入错题本。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], budget_s, seed, options
- 输出：EnginePlan（供 engine/adapter）或 SolverSolution（供 server.py 与 OrderPlanner）

被谁调用：
- backend/solver_v2/__init__.py、engine/adapter.py、server.py、
  planning/planner_fill.py、api/orders.py
"""
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine._accel import accel_info
from backend.solver_v2.engine.bounds import compute_bounds
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.model import (
    EngineContainer,
    EngineItem,
    EnginePlacement,
    EnginePlan,
    EngineScore,
)
from backend.solver_v2.engine.router import extract_manifest_features
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.curriculum import capture_online_hard_case
from backend.solver_v2.rsi.distiller import ValueDistiller
from backend.solver_v2.rsi.failure_modes import classify_failure
from backend.solver_v2.rsi.genome import classify_manifest_niche
from backend.solver_v2.rsi.nn_infer import load_policy_hook_with_status
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.routing import merge_group, resolve_genome, routing_mode
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator


def _calibration_config(data_dir: Any) -> Tuple[Optional[int], float]:
    """读取 W4 生产等效步数标定及基准挂钟（env 优先，其次 <data_dir>/budget_calibration.json）。"""
    calib_budget_s = 10.0
    try:
        payload = json.loads((Path(data_dir) / "budget_calibration.json").read_text(encoding="utf-8"))
        raw_bs = float(payload.get("budget_s") or 0.0)
        if raw_bs > 0.0:
            calib_budget_s = raw_bs
    except (OSError, ValueError, TypeError):
        payload = {}
    env = os.environ.get("RSI_PROD_EQUIV_STEPS")
    if env:
        try:
            value = int(env)
            if value > 0:
                return value, calib_budget_s
        except ValueError:
            pass
    try:
        value = int(payload.get("prod_equiv_steps") or 0)
        return (value if value > 0 else None), calib_budget_s
    except (ValueError, TypeError):
        return None, calib_budget_s


def _calibration_steps(data_dir: Any) -> Optional[int]:
    """兼容旧调用：仅返回标定步数。"""
    return _calibration_config(data_dir)[0]


def _compute_ub_pct(container_spec: ContainerSpec, cargo_skus: Sequence[CargoSKU]) -> float:
    c_vol = float(container_spec.volume)
    if c_vol <= 1e-9:
        return 0.0
    total_cargo_vol = sum(s.box.volume * s.quantity.required for s in cargo_skus)
    return min(total_cargo_vol, c_vol) / c_vol * 100.0


def solve_rsi_plan(
    container_spec: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    *,
    budget_s: float = 10.0,
    seed: int = 42,
    options: Optional[Dict[str, Any]] = None,
    archive: Optional[MAPElitesArchive] = None,
    registry: Optional[OperatorRegistry] = None,
) -> EnginePlan:
    """调度当前激活的 6 大场景特种兵冠军求解，并返回经硬约束审计的 EnginePlan。"""
    sku_list = list(cargo_skus)
    arch = archive or MAPElitesArchive()
    reg = registry or OperatorRegistry(data_dir=arch.data_dir)
    distiller = ValueDistiller(arch, reg, arch.ledger, data_dir=arch.data_dir)

    t0 = time.perf_counter()
    features = extract_manifest_features(container_spec, sku_list)
    niche = classify_manifest_niche(features)
    genome = resolve_genome(arch, niche)
    route = genome.to_route_plan(budget_s=float(budget_s), features=features)

    block_fn = reg.load_callable("block", genome.operators.block_op_id)
    scorer_fn = reg.load_callable("scorer", genome.operators.scorer_op_id)
    lns_extra = reg.load_callable("lns", genome.operators.lns_op_id)
    pruner_fn = distiller.load_pruner_hook(genome.operators.value_pruner_id)
    pruner_id = genome.operators.value_pruner_id
    pruner_loaded = pruner_fn is not None
    pruner_error = None if (pruner_loaded or not pruner_id) else "LOAD_FAILED"
    if pruner_id and not pruner_loaded:
        logging.warning("RSI 价值剪枝加载失败 niche=%s model=%s", niche, pruner_id)

    policy_id = getattr(genome.operators, "policy_id", None)
    policy_fn, policy_error = (None, None)
    if policy_id:
        policy_fn, policy_error = load_policy_hook_with_status(
            arch.data_dir, policy_id, beta=1.5, niche=niche)
        if policy_fn is None:
            logging.warning("RSI 策略先验加载失败 niche=%s model=%s: %s",
                            niche, policy_id, policy_error)

    opts = dict(options) if options else {}
    provided_budget = "exec_budget" in opts
    total_req_units = sum(int(s.quantity.required) for s in sku_list)
    calib_steps, calib_budget_s = _calibration_config(arch.data_dir)
    exec_budget = opts.get("exec_budget")
    if exec_budget is None:
        eff_max_steps: Optional[int] = None
        if calib_steps is not None:
            time_scale = max(1.0, float(budget_s) / max(calib_budget_s, 1e-3))
            eff_max_steps = max(int(calib_steps * time_scale), total_req_units * 160)
        exec_budget = ExecutionBudget(
            max_steps=eff_max_steps, wall_timeout_s=float(budget_s), deterministic=False)
        opts["exec_budget"] = exec_budget
    opts.setdefault("route_plan", route)
    opts.setdefault("block_generator_fn", block_fn)
    opts.setdefault("state_scorer_fn", scorer_fn)
    if lns_extra is not None:
        opts.setdefault("lns_extra_ops", (lns_extra,))
    if pruner_fn is not None:
        opts.setdefault("value_pruner_fn", pruner_fn)
    if policy_fn is not None:
        opts.setdefault("block_policy_fn", policy_fn)

    raw_placements: List[Placement] = solve_v2_construct(
        container_spec, sku_list, budget_s=float(budget_s), seed=int(seed), options=opts,
    )
    hard_report = validate_plan_hard_constraints(container_spec, raw_placements, sku_list)

    # 安全兜底：当出现非法解、有货却返回空柜，或强制开启 legacy_guard 时，用冻结老单体对比兜底
    selected_mode = f"rsi:{niche}:{genome.genome_id}"
    empty_failure = (len(raw_placements) == 0 and total_req_units > 0)
    if (not hard_report.is_valid) or empty_failure or opts.get("legacy_guard", False):
        c_vol = max(container_spec.volume, 1e-9)
        rsi_vol = sum(p.volume for p in raw_placements)
        if (not hard_report.is_valid) or empty_failure or (rsi_vol / c_vol * 100.0) < _compute_ub_pct(container_spec, sku_list) - 8.0:
            from backend.solver_v2.solver.unified_solver import UnifiedSolver
            leg_sol = UnifiedSolver(container_spec).solve(
                sku_list, seed=int(seed), time_budget=max(1.5, float(budget_s) * 0.4), options=options,
            )
            leg_rep = validate_plan_hard_constraints(container_spec, leg_sol.placements, sku_list)
            leg_vol = sum(p.volume for p in leg_sol.placements)
            if leg_rep.is_valid and ((not hard_report.is_valid) or empty_failure or leg_vol > rsi_vol + 1e-4):
                raw_placements = list(leg_sol.placements)
                hard_report = leg_rep
                selected_mode = "legacy_guard"

    runtime_s = time.perf_counter() - t0
    c_vol = max(container_spec.volume, 1e-9)
    util_pct = sum(p.volume for p in raw_placements) / c_vol * 100.0
    total_req = sum(int(s.quantity.required) for s in sku_list)
    placed_count = len(raw_placements)
    unplaced_count = max(0, total_req - placed_count)
    total_weight_kg = sum(float(p.weight_kg) for p in raw_placements)
    upper_pct = _compute_ub_pct(container_spec, sku_list)
    gap_pct = max(0.0, upper_pct - util_pct)
    status = "OPTIMAL" if placed_count >= total_req else "FEASIBLE"

    # 实战难单自动脱敏收集（非测试禁用时）
    if opts.get("record_hard_cases", True) and sku_list:
        placed_by_sku: Dict[str, int] = {}
        for p in raw_placements:
            placed_by_sku[p.sku_id] = placed_by_sku.get(p.sku_id, 0) + 1
        rigid_req = sum(int(s.quantity.required) for s in sku_list if not s.quantity.is_elastic)
        rigid_placed = sum(placed_by_sku.get(s.sku_id, 0) for s in sku_list if not s.quantity.is_elastic)
        rigid_pct = (rigid_placed / rigid_req * 100.0) if rigid_req > 0 else 100.0
        try:
            failure_mode = classify_failure(
                container_spec, sku_list, raw_placements, hard_report,
                gap_pct=gap_pct,
            )
            capture_online_hard_case(container_spec, sku_list, util_pct, rigid_pct,
                                     arch.ledger, failure_mode=failure_mode)
        except Exception:
            pass

    from backend.solver_v2.engine.tail_stability import compute_industrial_metrics
    industrial_metrics = compute_industrial_metrics(container_spec, raw_placements)

    score = EngineScore(
        volume_utilization_pct=round(util_pct, 4),
        theoretical_upper_bound_pct=round(upper_pct, 4),
        upper_bound_gap_pct=round(gap_pct, 4),
        placed_count=placed_count,
        unplaced_count=unplaced_count,
        total_weight_kg=round(total_weight_kg, 3),
        hard_violation_count=int(hard_report.total_hard_violations),
        is_valid=bool(hard_report.is_valid),
    )

    return EnginePlan(
        engine="rsi",
        status=status,
        container=EngineContainer.from_domain(container_spec),
        items=tuple(EngineItem.from_domain(s) for s in sku_list),
        placements=tuple(EnginePlacement.from_domain(p) for p in raw_placements),
        score=score,
        runtime_s=round(runtime_s, 4),
        raw_placements=tuple(raw_placements),
        metadata={
            "seed": int(seed),
            "budget_s": float(budget_s),
            "route_profile": route.profile_name,
            "niche": niche,
            "routing_mode": routing_mode(),
            "routed_group": merge_group(niche),
            "genome_id": genome.genome_id,
            "generation": genome.generation,
            "steps_used": int(getattr(exec_budget, "steps_used", 0)),
            "max_steps": getattr(exec_budget, "max_steps", None),
            "budget_mode": ("provided" if provided_budget else
                            ("calibrated" if calib_steps is not None else "wall_only")),
            "policy_id": policy_id,
            "policy_loaded": policy_fn is not None,
            "policy_error": policy_error,
            "value_pruner_id": pruner_id,
            "pruner_loaded": pruner_loaded if pruner_id else True,
            "pruner_error": pruner_error,
            "snapshot_id": arch.get_active_state().get("active_snapshot_id"),
            "accel_backend": str(accel_info().get("backend") or "python"),
            "selected_engine": selected_mode,
            "industrial_metrics": industrial_metrics,
            "tail_warning": industrial_metrics.get("tail_warning"),
            "hard_constraint_report": {
                "is_valid": hard_report.is_valid,
                "collision_count": hard_report.collision_count,
                "oob_count": hard_report.oob_count,
                "validator_fatal_count": hard_report.validator_fatal_count,
                "upright_display_violations": hard_report.upright_display_violations,
                "heavy_on_light_violations": hard_report.heavy_on_light_violations,
                "multistop_lifo_violations": hard_report.multistop_lifo_violations,
                "total_hard_violations": hard_report.total_hard_violations,
                "reasons": list(hard_report.reasons),
            },
        },
    )


class RSISolverFacade:
    """兼容 UnifiedSolver.solve() 接口契约的生产门面（供单柜 API 与 OrderPlanner 调用）。"""

    def __init__(
        self,
        container: ContainerSpec,
        *,
        legacy_guard: bool = False,
        archive: Optional[MAPElitesArchive] = None,
    ) -> None:
        self.container = container
        self.legacy_guard = bool(legacy_guard)
        self.archive = archive

    def solve(
        self,
        cargo_list: List[CargoSKU],
        mode: str = "BALANCED",
        seed: int = 42,
        time_budget: Optional[float] = None,
        options: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> SolverSolution:
        merged_opts = dict(options or {})
        merged_opts.update(kwargs)
        merged_opts.setdefault("legacy_guard", self.legacy_guard)
        budget = float(time_budget if time_budget is not None else merged_opts.get("time_budget", 10.0))

        if not cargo_list:
            val_res = IndependentGlobalValidator.validate(self.container, [], cargo_list)
            return SolverSolution(
                status="SUCCESS",
                container=self.container,
                placements=[],
                placed_count=0,
                unplaced_count=0,
                volume_utilization_pct=0.0,
                total_weight_kg=0.0,
                validation_result=val_res,
                telemetry=SolverTelemetry(),
            )

        plan = solve_rsi_plan(
            self.container,
            cargo_list,
            budget_s=budget,
            seed=int(seed),
            options=merged_opts,
            archive=self.archive,
        )
        from backend.solver_v2.diagnostics.cavity_analyzer import analyze_cavities

        placements = list(plan.raw_placements)
        skus_list = list(cargo_list)
        val_res = IndependentGlobalValidator.validate(self.container, placements, skus_list)
        cav_report = analyze_cavities(self.container, placements, skus_list, options=merged_opts)
        telemetry = SolverTelemetry(
            runtime_ms=round(float(plan.runtime_s) * 1000.0, 2),
            steps_committed=len(placements),
        )
        telemetry.solver_time_ms = telemetry.runtime_ms
        telemetry.cavity_diagnostics = cav_report["cavities"]
        telemetry.wall_plan_search_metrics = {
            "engine": str(plan.engine),
            "engine_metadata": dict(plan.metadata or {}),
            "cavity_summary": cav_report["summary"],
        }
        return SolverSolution(
            status="SUCCESS" if plan.score.is_valid else str(plan.status),
            container=self.container,
            placements=placements,
            placed_count=int(plan.score.placed_count),
            unplaced_count=int(plan.score.unplaced_count),
            volume_utilization_pct=float(plan.score.volume_utilization_pct),
            total_weight_kg=float(plan.score.total_weight_kg),
            validation_result=val_res,
            telemetry=telemetry,
        )
