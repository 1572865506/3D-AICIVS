"""
新通用装柜引擎统一入口适配器（P2：支持 legacy / v2 / auto 路由择优）。

用途：
- 提供统一函数 solve_with_engine，对调用方屏蔽底层求解引擎差异；
- 默认 engine="legacy" 透明调用生产 UnifiedSolver（保持原行为 100% 不变）；
- engine="v2" 调用通用构造 + 束搜索 + LNS 内核；
- engine="auto" 调用 router.py 按货单特征自适应路由择优，并经统一硬约束门禁复检。

输入/输出：
- 输入：ContainerSpec, List[CargoSKU], engine, budget_s, seed, options
- 输出：EnginePlan

被谁调用：
- bench/run_bench.py、tests/test_p0_engine_contract.py、tests/test_p2_lns_router.py
"""
from dataclasses import replace
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.constraints import HardConstraintReport, validate_plan_hard_constraints
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.model import (
    EngineContainer,
    EngineItem,
    EnginePlacement,
    EnginePlan,
    EngineScore,
)
from backend.solver_v2.engine.router import route_solver_config
from backend.solver_v2.solver.unified_solver import UnifiedSolver


class EngineNotImplementedError(NotImplementedError):
    """预留引擎尚未实现时抛出的清晰契约异常。"""


def _compute_theoretical_upper_bound_pct(
    container_spec: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
) -> float:
    """计算理论体积上界占比：min(sum_cargo_vol, container_vol) / container_vol * 100。"""
    c_vol = container_spec.volume
    if c_vol <= 1e-9:
        return 0.0
    total_cargo_vol = sum(s.box.volume * s.quantity.required for s in cargo_skus)
    return min(total_cargo_vol, c_vol) / c_vol * 100.0


def _run_legacy(
    container_spec: ContainerSpec,
    sku_list: List[CargoSKU],
    budget_s: float,
    seed: int,
    options: Optional[Dict[str, Any]],
) -> Tuple[List[Placement], float, str]:
    solver = UnifiedSolver(container_spec)
    solution = solver.solve(
        sku_list,
        options=dict(options) if options else None,
        seed=seed,
        time_budget=float(budget_s),
    )
    return list(solution.placements), float(solution.volume_utilization_pct), str(solution.status)


def _run_v2(
    container_spec: ContainerSpec,
    sku_list: List[CargoSKU],
    budget_s: float,
    seed: int,
    options: Optional[Dict[str, Any]],
) -> Tuple[List[Placement], float, str]:
    raw_placements = solve_v2_construct(
        container_spec,
        sku_list,
        budget_s=float(budget_s),
        seed=seed,
        options=dict(options) if options else None,
    )
    c_vol = max(container_spec.volume, 1e-9)
    util_pct = (sum(p.volume for p in raw_placements) / c_vol) * 100.0
    total_req = sum(int(s.quantity.required) for s in sku_list)
    status = "OPTIMAL" if len(raw_placements) >= total_req else "FEASIBLE"
    return raw_placements, util_pct, status


def _rank_candidate(
    placements: Sequence[Placement],
    report: HardConstraintReport,
    sku_map: Dict[str, CargoSKU],
    container_spec: ContainerSpec,
) -> Tuple[int, float, float]:
    """择优键：0 硬违规优先 → 刚性件装载体积优先 → 总体积利用率优先。"""
    c_vol = max(container_spec.volume, 1e-9)
    rigid_vol = sum(
        p.volume for p in placements
        if p.sku_id in sku_map and not sku_map[p.sku_id].quantity.is_elastic
    )
    total_vol = sum(p.volume for p in placements)
    return (1 if report.is_valid else 0, round(rigid_vol / c_vol, 5), round(total_vol / c_vol, 5))


def solve_with_engine(
    container_spec: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    *,
    engine: str = "legacy",
    budget_s: float = 30.0,
    seed: int = 42,
    options: Optional[Dict[str, Any]] = None,
) -> EnginePlan:
    """
    统一装柜求解入口。

    参数：
    - container_spec: 集装箱标准规格
    - cargo_skus: 货物 SKU 列表
    - engine: 引擎标识，"legacy"（冻结老单体）、"v2"、"rsi"（6大场景特种兵战队）或 "auto"（RSI 自适应路由择优）
    - budget_s: 求解时间预算（秒）
    - seed: 随机种子
    - options: 透传给底层引擎的可选配置字典

    返回：
    - 不可变 EnginePlan，包含统一硬约束门禁复检报告。
    """
    engine_key = str(engine).strip().lower()
    if engine_key not in ("legacy", "v2", "auto", "rsi"):
        raise ValueError(f"不支持的 engine 类型: {engine!r}，允许值为 'legacy'、'v2'、'auto' 或 'rsi'。")

    if engine_key == "rsi":
        from backend.solver_v2.rsi.facade import solve_rsi_plan
        return solve_rsi_plan(
            container_spec,
            cargo_skus,
            budget_s=float(budget_s),
            seed=int(seed),
            options=options,
        )

    sku_list: List[CargoSKU] = list(cargo_skus)
    sku_map = {s.sku_id: s for s in sku_list}
    route_meta: Dict[str, Any] = {}
    t0 = time.perf_counter()

    if engine_key == "v2":
        route = route_solver_config(container_spec, sku_list, budget_s=float(budget_s))
        v2_opts = dict(options) if options else {}
        v2_opts.setdefault("route_plan", route)
        raw_placements, util_pct, status = _run_v2(container_spec, sku_list, float(budget_s), seed, v2_opts)
        hard_report = validate_plan_hard_constraints(container_spec, raw_placements, sku_list)
        route_meta = {"route_profile": route.profile_name, "selected_engine": "v2"}
    elif engine_key == "auto":
        from backend.solver_v2.rsi.facade import solve_rsi_plan
        rsi_plan = solve_rsi_plan(
            container_spec,
            sku_list,
            budget_s=float(budget_s) * 0.65,
            seed=int(seed),
            options=options,
        )
        rsi_rep = validate_plan_hard_constraints(container_spec, rsi_plan.raw_placements, sku_list)
        if rsi_rep.is_valid and rsi_plan.score.upper_bound_gap_pct <= 6.0:
            return replace(rsi_plan, engine="auto")
        leg_pls, leg_util, leg_st = _run_legacy(container_spec, sku_list, max(0.8, float(budget_s) * 0.35), seed, options)
        leg_rep = validate_plan_hard_constraints(container_spec, leg_pls, sku_list)
        if _rank_candidate(rsi_plan.raw_placements, rsi_rep, sku_map, container_spec) >= _rank_candidate(leg_pls, leg_rep, sku_map, container_spec):
            return replace(rsi_plan, engine="auto")
        raw_placements, util_pct, status, hard_report, selected = leg_pls, leg_util, leg_st, leg_rep, "legacy"
        route_meta = {"route_profile": rsi_plan.metadata.get("niche", "auto"), "selected_engine": selected}
    else:
        raw_placements, util_pct, status = _run_legacy(container_spec, sku_list, float(budget_s), seed, options)
        hard_report = validate_plan_hard_constraints(container_spec, raw_placements, sku_list)

    runtime_s = time.perf_counter() - t0
    total_req = sum(int(s.quantity.required) for s in sku_list)
    placed_count = len(raw_placements)
    unplaced_count = max(0, total_req - placed_count)
    total_weight_kg = sum(float(p.weight_kg) for p in raw_placements)
    upper_pct = _compute_theoretical_upper_bound_pct(container_spec, sku_list)
    gap_pct = max(0.0, upper_pct - util_pct)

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
        engine=engine_key,
        status=status,
        container=EngineContainer.from_domain(container_spec),
        items=tuple(EngineItem.from_domain(s) for s in sku_list),
        placements=tuple(EnginePlacement.from_domain(p) for p in raw_placements),
        score=score,
        runtime_s=round(runtime_s, 4),
        raw_placements=tuple(raw_placements),
        metadata={
            "seed": seed,
            "budget_s": float(budget_s),
            **route_meta,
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
