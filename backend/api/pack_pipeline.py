"""单柜装柜统一请求管线（解析、鉴权、求解、评估与任务注册）。

用途：
- 合并 /api/v1/loading/jobs、/api/v2/pack、/api/v1/jobs、/api/v1/loading/jobs/progressive 四条路由的重复管线；
- 消除同一方案重复执行 IndependentGlobalValidator / evaluate_delivery / compute_loading_order 的冗余；
- 统一默认时间预算口径为 20.0s，并确保 progressive 回调在默认 RSI 模式下透传至引擎。

输入/输出：HTTP payload + headers + 依赖服务对象 -> 同步响应字典或异步 200/202 入队结果。
被谁调用：backend/server.py（AICIVSRequestHandler.do_POST）。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.api.job_queue import QueueFullError, STATUS_QUEUED
from backend.api.request_limits import (
    validate_alternative_budget, validate_alternative_profiles, validate_alternatives,
    validate_manifest_size, validate_seed, validate_time_budget)
from backend.api.solver_dispatch import (
    SolverDispatchError, SolverDispatchPlan, build_algorithm_provenance,
    create_solver_for_mode, engine_plan_to_solver_solution, resolve_solver_engine)
from backend.saas import authenticate_request
from backend.solver_v2.api.adapter import InputAdapter, OutputAdapter
from backend.solver_v2.evaluation import compare_plans, detect_scenario, evaluate_plan, rank_plans
from backend.solver_v2.evaluation.product import build_product_options
from backend.solver_v2.learning import suggest_policy
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.config_precheck import precheck_manifest
from backend.solver_v2.validation.delivery_gate import evaluate_delivery

DEFAULT_TIME_BUDGET_S = 20.0
VALID_PALLET_MODES = ("EUR_EPAL", "US_GMA", "ISO_1100")
_ALT_PROFILES = ("VOLUME_FIRST", "BALANCED", "SAFETY_FIRST")
_ALT_LABELS = {"VOLUME_FIRST": "装载率优先（无门端安全约束）", "BALANCED": "均衡（封门件归位、不做门端台阶）", "SAFETY_FIRST": "安全优先（门端台阶）"}


class PackPipelineError(Exception):
    """管线可控 HTTP 错误。"""
    def __init__(self, status_code: int, code: str, message: str, *, saas_error: bool = False,
                 locale: Optional[str] = None, extra_headers: Optional[Dict[str, str]] = None,
                 extra_body: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status_code, self.code = status_code, code
        self.saas_error, self.locale = saas_error, locale
        self.extra_headers, self.extra_body = extra_headers or {}, extra_body or {}


@dataclass
class PackRequestContext:
    """单柜请求解析与鉴权后的上下文。"""
    payload: Dict[str, Any]; container_spec: Any; cargo_skus: List[Any]; time_budget: float
    mode_str: str; seed: int; version_num: int; tol_preset: str; pallet_mode: Optional[str]
    pallet_double_stack: bool; dispatch: SolverDispatchPlan; scenario: Dict[str, Any]
    policy: str; solve_options: Dict[str, Any]; entitlements: Dict[str, Any]
    learning_suggestion: Optional[Dict[str, Any]] = None


def build_palletized_solver_solution(pallet_res: Any, container_spec: Any, allow_double_stack: bool) -> Tuple[Any, Dict[str, Any]]:
    """将两阶段托盘化结果转换为标准 SolverSolution 与 metrics.palletization 元数据。"""
    from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
    from backend.solver_v2.validation.types import ValidationResult
    inner = pallet_res.solver_solution
    gross_w = (round(sum(float(b.get("gross_weight_kg", 0.0)) for b in pallet_res.pallet_bases), 2)
               if pallet_res.pallet_bases else round(sum(float(p.weight_kg) for p in pallet_res.placements), 2))
    sol = SolverSolution(
        status=pallet_res.status, container=container_spec, placements=list(pallet_res.placements),
        placed_count=len(pallet_res.placements), unplaced_count=sum(int(v) for v in (pallet_res.unplaced_skus or {}).values()),
        volume_utilization_pct=float(pallet_res.utilization), total_weight_kg=gross_w,
        validation_result=pallet_res.validation_result or ValidationResult(is_valid=True, violations=[]),
        telemetry=inner.telemetry if inner is not None else SolverTelemetry())
    return sol, {"enabled": True, "pallet_code": pallet_res.pallet_spec.code, "pallet_name": pallet_res.pallet_spec.name,
                 "allow_double_stack": bool(allow_double_stack), "pallet_count": int(pallet_res.pallet_count),
                 "pallet_bases": list(pallet_res.pallet_bases), "unwrapped_issues": list(pallet_res.unwrapped_issues)}


def parse_pack_request(
    payload: Dict[str, Any], headers: Any, *, apply_tolerance_fn: Callable[[Any, Any, Any], Tuple[Any, Any]],
    parse_pallet_fn: Callable[[Dict[str, Any]], Tuple[Optional[str], bool]], saas_enabled: bool,
    has_saas_header: bool, saas_store: Any, req_locale_fn: Callable[..., str], with_learning: bool = False,
) -> PackRequestContext:
    """统一执行请求体解析、工业公差/托盘参数解析、策略路由、预检与 SaaS 鉴权扣额。"""
    raw_c = payload.get("container") or payload.get("containerSpec", {})
    raw_m = payload.get("manifest") or payload.get("cargo") or payload.get("sku", [])
    tol_preset = payload.get("industrialTolerancePreset") or payload.get("industrial_tolerance_preset") or "standard"
    raw_c, raw_m = apply_tolerance_fn(raw_c, raw_m, tol_preset)
    pallet_mode, pallet_double_stack = parse_pallet_fn(payload)
    container_spec, cargo_skus = InputAdapter.parse_container(raw_c), InputAdapter.parse_cargo_list(raw_m)
    validate_manifest_size(cargo_skus)
    time_budget = validate_time_budget(payload.get("timeBudgetSec", DEFAULT_TIME_BUDGET_S))
    mode_str, seed, version_num = str(payload.get("mode", "BALANCED")).upper(), validate_seed(payload.get("randomSeed", 42)), int(payload.get("version", 1))
    try:
        dispatch = resolve_solver_engine(payload.get("algorithmMode") or payload.get("algorithm_mode"))
    except SolverDispatchError as exc:
        raise PackPipelineError(exc.status_code, exc.code, str(exc)) from exc
    scenario = detect_scenario(cargo_skus, container_spec, requested_policy=payload.get("policy") or payload.get("planStrategy"))
    policy = scenario["policy"]
    solve_options = build_product_options(cargo_skus, policy=policy, payload=payload)
    if dispatch.is_proto:
        solve_options["algorithm_mode"] = dispatch.algorithm_mode
    pre = precheck_manifest(cargo_skus, container_spec, options=solve_options)
    if pre["errors"]:
        code = pre["errors"][0].get("code", "CONFIG_UNSATISFIABLE")
        if code not in ("DOOR_SEAL_CAPACITY_UNSATISFIABLE", "MULTISTOP_UNSATISFIABLE"):
            code = "CONFIG_UNSATISFIABLE"
        raise PackPipelineError(422, code, f"{code}: " + "；".join(e["message"] for e in pre["errors"][:5]))
    entitlements: Dict[str, Any] = {"plan_id": "local_dev", "watermark": False, "allow_export_report": True, "remaining_quota": None}
    if saas_enabled or has_saas_header:
        user, auth_err = authenticate_request(headers, saas_store)
        if auth_err or not user:
            raise PackPipelineError(401, auth_err or "AUTH_REQUIRED", auth_err or "AUTH_REQUIRED", saas_error=True, locale=req_locale_fn())
        ok, q_err, q_info = saas_store.check_and_consume_solve(user["id"], sku_count=len(cargo_skus), algorithm_mode=dispatch.algorithm_mode)
        if not ok:
            raise PackPipelineError(402 if q_err == "QUOTA_EXCEEDED" else 403, q_err or "QUOTA_EXCEEDED", q_err or "QUOTA_EXCEEDED", saas_error=True, locale=req_locale_fn(user))
        entitlements = {"plan_id": q_info.get("plan_id", "free"), "watermark": bool(q_info.get("watermark", True)),
                        "allow_export_report": bool(q_info.get("allow_export", False)), "remaining_quota": q_info.get("total_remaining")}
    return PackRequestContext(
        payload=payload, container_spec=container_spec, cargo_skus=cargo_skus, time_budget=time_budget, mode_str=mode_str,
        seed=seed, version_num=version_num, tol_preset=str(tol_preset).strip().lower(), pallet_mode=pallet_mode,
        pallet_double_stack=pallet_double_stack, dispatch=dispatch, scenario=scenario, policy=policy, solve_options=solve_options,
        entitlements=entitlements, learning_suggestion=suggest_policy(cargo_skus, container_spec) if with_learning else None)


def solve_single_plan(
    ctx: PackRequestContext, *, options: Optional[Dict[str, Any]] = None, budget_s: Optional[float] = None,
    seed: Optional[int] = None, progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None, allow_pallet: bool = True,
) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """统一求解入口：兼容托盘化、通用引擎适配器（RSI/V2/Auto）与冻结 UnifiedSolver。"""
    opts = dict(ctx.solve_options if options is None else options)
    eff_budget, eff_seed = float(ctx.time_budget if budget_s is None else budget_s), int(ctx.seed if seed is None else seed)
    if progress_callback is not None:
        opts["progress_callback"] = progress_callback
        opts["progress_single_trial"] = False
    if allow_pallet and ctx.pallet_mode in VALID_PALLET_MODES:
        from backend.solver_v2.palletization import solve_palletized
        opts["time_budget_sec"] = eff_budget
        pallet_res = solve_palletized(
            ctx.container_spec, ctx.cargo_skus, pallet_code=ctx.pallet_mode, allow_double_stack=ctx.pallet_double_stack,
            options=opts, time_budget=eff_budget, seed=eff_seed,
            solver_factory=lambda c: create_solver_for_mode(c, algorithm_mode=ctx.dispatch.algorithm_mode)[0])
        return build_palletized_solver_solution(pallet_res, ctx.container_spec, ctx.pallet_double_stack)
    if ctx.dispatch.use_engine_adapter:
        from backend.solver_v2.engine.adapter import solve_with_engine
        eng_plan = solve_with_engine(ctx.container_spec, ctx.cargo_skus, engine=ctx.dispatch.engine, budget_s=eff_budget, seed=eff_seed, options=opts)
        return engine_plan_to_solver_solution(eng_plan, ctx.container_spec, ctx.cargo_skus), None
    return UnifiedSolver(ctx.container_spec).solve(ctx.cargo_skus, mode=ctx.mode_str, seed=eff_seed, time_budget=eff_budget, options=opts), None


def _base_prov_extra(ctx: PackRequestContext, *, progressive: bool = False, async_queue: bool = False) -> Dict[str, Any]:
    extra: Dict[str, Any] = {
        "profile": "STRICT_A", "policy": ctx.policy, "scenario": (ctx.scenario or {}).get("scenario"),
        "mode": ctx.mode_str, "timeBudgetSec": ctx.time_budget,
        "container": {"L": ctx.container_spec.Lx, "W": ctx.container_spec.Ly, "H": ctx.container_spec.Lz},
        "doorOpenStability": bool(float(ctx.solve_options.get("door_step_depth", 0) or 0) > 0 or ctx.solve_options.get("door_open_stability")),
        "doorStepDepth": ctx.solve_options.get("door_step_depth"), "industrialTolerancePreset": ctx.tol_preset,
        "palletMode": ctx.pallet_mode or "none", "palletDoubleStack": ctx.pallet_double_stack,
        "wsls": False, "placementsByModel": False}
    if progressive: extra["progressive"] = True
    if async_queue: extra["asyncQueue"] = True
    return extra


def _run_async_pack_solve_task(ctx: PackRequestContext) -> Tuple[Any, Optional[Dict[str, Any]], Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """顶层可 pickle 异步单柜求解任务（供 ProcessPoolExecutor spawn 子进程执行）。"""
    sol, pal_meta = solve_single_plan(ctx)
    seq, gate, ev = _evaluate_candidate(ctx, sol)
    return sol, pal_meta, seq, gate, ev


def _register_async_pack_result(
    ctx: PackRequestContext, loading_api: Any, prov_extra: Dict[str, Any],
    job_id: str, solved: Tuple[Any, Optional[Dict[str, Any]], Dict[str, Any], Dict[str, Any], Dict[str, Any]],
) -> Dict[str, Any]:
    """在主进程注册异步求解结果到 LoadingAPIService 并生成公开摘要。"""
    sol, pal_meta, seq, gate, ev = solved
    prov = build_algorithm_provenance(dispatch=ctx.dispatch, solution=sol, extra={**prov_extra, "gate": gate.get("verdict")})
    plan_public = {k: v for k, v in (ev or {}).items() if k != "qa"}
    loading_api.register_solver_output(
        job_id, sol, ctx.container_spec, ctx.cargo_skus, plan_score=plan_public, plans=[], recommended_plan="main",
        plan_group_id=job_id, sequence_report=seq, algorithm_provenance=prov, palletization=pal_meta, delivery_gate=gate)
    return {"job_id": job_id, "placed_count": int(sol.placed_count), "unplaced_count": int(sol.unplaced_count),
            "utilization": round(float(sol.volume_utilization_pct), 2), "gate_verdict": gate.get("verdict"), "result_url": f"/api/v1/loading/{job_id}"}


def submit_async_pack(ctx: PackRequestContext, *, solve_queue: Any, loading_api: Any, idempotency_key: Optional[str], progressive: bool) -> Dict[str, Any]:
    """统一异步入队管线（/api/v1/jobs 与 /api/v1/loading/jobs/progressive）。"""
    job_id, total_req = solve_queue.generate_job_id(), sum(c.quantity.required for c in ctx.cargo_skus)
    prov_extra = _base_prov_extra(ctx, progressive=progressive, async_queue=not progressive)

    def _progressive_worker() -> Dict[str, Any]:
        try:
            cb = lambda ev: loading_api.apply_progress_event(job_id, ev)
            sol, pal_meta = solve_single_plan(ctx, progress_callback=cb)
            seq, gate, ev = _evaluate_candidate(ctx, sol)
            prov = build_algorithm_provenance(dispatch=ctx.dispatch, solution=sol, extra={**prov_extra, "gate": gate.get("verdict")})
            plan_public = {k: v for k, v in (ev or {}).items() if k != "qa"}
            loading_api.register_solver_output(
                job_id, sol, ctx.container_spec, ctx.cargo_skus, plan_score=plan_public, plans=[], recommended_plan="main",
                plan_group_id=job_id, sequence_report=seq, algorithm_provenance=prov, palletization=pal_meta, delivery_gate=gate)
            loading_api.finish_progress(job_id)
            return {"job_id": job_id, "result_url": f"/api/v1/loading/{job_id}"}
        except Exception as exc:
            loading_api.finish_progress(job_id, str(exc))
            raise

    try:
        if progressive:
            rec, dedup = solve_queue.submit(
                _progressive_worker, job_id=job_id, idempotency_key=idempotency_key,
                on_accepted=lambda jid: loading_api.begin_progress(jid, total_req))
        else:
            rec, dedup = solve_queue.submit(
                _run_async_pack_solve_task, ctx, job_id=job_id, idempotency_key=idempotency_key,
                on_result=lambda jid, res: _register_async_pack_result(ctx, loading_api, prov_extra, jid, res))
    except QueueFullError as exc:
        raise PackPipelineError(429, "SOLVER_BUSY" if progressive else "QUEUE_FULL", str(exc),
                                extra_headers={"Retry-After": "5"}, extra_body={"category": "CAPACITY", "retryable": True}) from exc
    if progressive:
        return {"success": True, "job_id": rec.job_id, "status": "running", "deduplicated": dedup, "status_url": f"/api/v1/jobs/{rec.job_id}",
                "result_url": f"/api/v1/loading/{rec.job_id}", "progress_url": f"/api/v1/loading/{rec.job_id}/progress"}
    snap = solve_queue.get_job(rec.job_id) or {}
    return {"success": True, "job_id": rec.job_id, "status": rec.status if dedup else STATUS_QUEUED, "deduplicated": dedup,
            "queue_position": snap.get("queue_position", 0), "status_url": f"/api/v1/jobs/{rec.job_id}", "result_url": f"/api/v1/loading/{rec.job_id}"}

def _evaluate_candidate(ctx: PackRequestContext, solution: Any, *, policy: Optional[str] = None) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """单次计算装载顺序、交付门禁与方案评分，避免同一方案重复评估。"""
    seq = compute_loading_order(solution.placements, ctx.container_spec)
    gate = evaluate_delivery(solution, ctx.cargo_skus, ctx.container_spec, sequence_report=seq)
    ev = evaluate_plan(solution, ctx.cargo_skus, ctx.container_spec, scenario=ctx.scenario, policy=policy or ctx.policy, gate=gate, sequence_report=seq)
    return seq, gate, ev


def run_sync_pack(
    ctx: PackRequestContext, *, is_job_endpoint: bool, solve_queue: Any, solve_gate: Any,
    loading_api: Any, idempotency_key: Optional[str], shadow_ranker_fn: Callable[[List[Dict[str, Any]]], Optional[Dict[str, Any]]],
) -> Dict[str, Any]:
    """统一同步装柜管线（/api/v2/pack 与 /api/v1/loading/jobs）。"""
    t_start, solution_id = time.perf_counter(), f"sol_{int(time.time() * 1000)}_{os.urandom(4).hex()}"
    if is_job_endpoint:
        try: sync_rec = solve_queue.submit_and_wait(solve_single_plan, ctx, job_id=solution_id, idempotency_key=idempotency_key)
        except QueueFullError as exc:
            raise PackPipelineError(429, "SOLVER_BUSY", str(exc), extra_headers={"Retry-After": "5"}, extra_body={"category": "CAPACITY", "retryable": True}) from exc
        solution_id, (solution, pal_meta) = sync_rec.job_id, sync_rec.result
    else:
        if not solve_gate.try_acquire():
            raise PackPipelineError(429, "SOLVER_BUSY", "求解器正在处理其他任务，请稍后重试", extra_headers={"Retry-After": "5"}, extra_body={"category": "CAPACITY", "retryable": True})
        try: solution, pal_meta = solve_single_plan(ctx)
        finally: solve_gate.release()

    main_seq, main_gate, main_eval = _evaluate_candidate(ctx, solution)
    entries: List[Dict[str, Any]] = [{
        "key": "main", "label": "安全优先" if (ctx.solve_options["door_step_depth"] > 0 or ctx.solve_options["door_seal_confine"]) else "主方案",
        "profile": "SAFETY_FIRST" if ctx.solve_options["door_step_depth"] > 0 else "BALANCED",
        "solution": solution, "evaluation": main_eval, "sequence_report": main_seq, "gate": main_gate,
    }]
    alt_count = 0 if ctx.pallet_mode in VALID_PALLET_MODES else validate_alternatives(ctx.payload.get("alternatives", 0) or 0)
    alt_budget = validate_alternative_budget(ctx.payload.get("alternativeBudgetSec", max(1.0, min(60.0, ctx.time_budget))), ctx.time_budget)
    req_profiles, alt_notes = validate_alternative_profiles(ctx.payload.get("alternativeProfiles")), []
    while alt_count > 0 and ctx.time_budget + alt_count * alt_budget > 240.0:
        alt_count -= 1
        alt_notes.append("备选数量因单请求总预算上限被缩减")
    seen_sigs = {(solution.placed_count, round(solution.volume_utilization_pct, 1), main_eval.get("score"))}
    for idx in range(alt_count):
        prof = req_profiles[idx] if idx < len(req_profiles) else _ALT_PROFILES[idx % len(_ALT_PROFILES)]
        if not solve_gate.try_acquire():
            alt_notes.append(f"备选 {prof} 因求解器忙被跳过"); continue
        try:
            alt_opts = build_product_options(ctx.cargo_skus, policy=prof)
            if ctx.dispatch.is_proto:
                alt_opts["algorithm_mode"] = ctx.dispatch.algorithm_mode
            alt_sol, _ = solve_single_plan(ctx, options=alt_opts, budget_s=alt_budget, seed=ctx.seed + idx + 1, allow_pallet=False)
            alt_seq, alt_gate, alt_eval = _evaluate_candidate(ctx, alt_sol, policy=prof)
        except Exception as alt_exc:
            print(f"[PACK-V2] alternative {prof} skipped: {alt_exc}"); continue
        finally:
            solve_gate.release()
        sig = (alt_sol.placed_count, round(alt_sol.volume_utilization_pct, 1), alt_eval.get("score"))
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            entries.append({"key": f"alt-{idx}", "label": _ALT_LABELS.get(prof, prof), "profile": prof,
                            "solution": alt_sol, "evaluation": alt_eval, "sequence_report": alt_seq, "gate": alt_gate})

    rank = rank_plans([{"key": e["key"], "label": e["label"], "evaluation": e["evaluation"]} for e in entries])
    chosen = {e["key"]: e for e in entries}.get(rank.get("recommended_key")) or entries[0]
    solution, chosen_eval = chosen["solution"], chosen["evaluation"]
    plan_public = lambda ev: {k: v for k, v in (ev or {}).items() if k != "qa"}
    def _meta(e: Dict[str, Any]) -> Dict[str, Any]:
        ev, m = e["evaluation"], e["evaluation"].get("metrics") or {}
        return {"key": e["key"], "label": e["label"], "profile": e["profile"], "recommended": e["key"] == chosen["key"],
                "score": ev.get("score"), "grade": ev.get("grade"), "utilization": m.get("utilization_pct"),
                "placedCount": m.get("placed_count"), "rigidRatioPct": round(float(m.get("rigid_ratio", 0.0)) * 100.0, 2),
                "doorMinSf": m.get("door_min_sf"), "unstableVolumeM3": m.get("transport_unstable_volume_m3"),
                "planQualityScore": m.get("plan_quality_score"), "gateVerdict": (ev.get("gate") or {}).get("verdict"),
                "deductions": ev.get("deductions") or [], "tradeoffs": [] if e["key"] == chosen["key"] else compare_plans(chosen_eval, ev)}
    plans_meta = [_meta(e) for e in entries]
    result = OutputAdapter.to_legacy_response(solution=solution, container=ctx.container_spec, cargo_list=ctx.cargo_skus,
                                              version=ctx.version_num, elapsed_ms=(time.perf_counter() - t_start) * 1000.0)
    ranker_shadow = shadow_ranker_fn(plans_meta)
    provenance = build_algorithm_provenance(dispatch=ctx.dispatch, solution=solution, extra={
        **_base_prov_extra(ctx), "doorOpenStabilityInput": bool(ctx.payload.get("doorOpenStability", False)),
        "doorSealConfine": ctx.solve_options.get("door_seal_confine"), "planRanker": bool(ranker_shadow), "editRanker": False})
    loading_res = loading_api.register_solver_output(
        solution_id, solution, ctx.container_spec, ctx.cargo_skus, plan_score=plan_public(chosen_eval), plans=plans_meta,
        recommended_plan=chosen["key"], plan_group_id=solution_id, learning_suggestion=ctx.learning_suggestion,
        sequence_report=chosen.get("sequence_report"), algorithm_provenance=provenance, palletization=pal_meta, delivery_gate=chosen.get("gate"))
    loading_api.register_alternatives(solution_id, [{
        "key": e["key"], "label": e["label"], "solution": e["solution"], "evaluation": e["evaluation"],
        "sequence_report": e.get("sequence_report"), "recommended": e["key"] == chosen["key"]} for e in entries], ctx.container_spec, ctx.cargo_skus)
    if is_job_endpoint:
        return {"job_id": solution_id, "status": "complete", "result_url": f"/api/v1/loading/{solution_id}",
                "version": "BLK007C", "metrics": {"entitlements": ctx.entitlements}}
    result.update({"solutionId": solution_id, "planScore": plan_public(chosen_eval), "plans": plans_meta, "recommendedPlanKey": chosen["key"],
                   "scenario": ctx.scenario, "selectionNotes": (rank.get("notes") or []) + alt_notes, "learningSuggestion": ctx.learning_suggestion,
                   "solverProfile": "STRICT_A", "loadingJobId": solution_id, "loadingApiBase": f"/api/v1/loading/{solution_id}",
                   "sequenceFeasible": loading_res["sequence"]["feasible"]})
    if ranker_shadow is not None:
        result["planRanker"] = ranker_shadow
    metrics = result.setdefault("metrics", {})
    metrics["solver_profile"], metrics["algorithm_provenance"], metrics["entitlements"] = "STRICT_A", provenance, ctx.entitlements
    if pal_meta is not None:
        metrics["palletization"] = pal_meta
    return result
