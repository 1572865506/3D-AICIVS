"""
新通用装柜引擎统一入口适配器（P0）。

用途：
- 提供统一函数 solve_with_engine，对调用方屏蔽底层求解引擎差异；
- 默认 engine="legacy" 透明调用生产 UnifiedSolver（保持原行为 100% 不变）；
- 预留 engine="v2" 接口边界供 P1 阶段接入；
- 每次求解输出均经 validate_plan_hard_constraints 统一硬约束门禁复检。

输入/输出：
- 输入：ContainerSpec, List[CargoSKU], engine, budget_s, seed, options
- 输出：EnginePlan

被谁调用：
- bench/run_bench.py、tests/test_p0_engine_contract.py、未来 P1/P2 评测与集成链路
"""
import time
from typing import Any, Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.model import (
    EngineContainer,
    EngineItem,
    EnginePlacement,
    EnginePlan,
    EngineScore,
)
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
    - engine: 引擎标识，"legacy"（默认，生产 UnifiedSolver）或 "v2"（P1 预留）
    - budget_s: 求解时间预算（秒）
    - seed: 随机种子
    - options: 透传给底层引擎的可选配置字典

    返回：
    - 不可变 EnginePlan，包含统一硬约束门禁复检报告。
    """
    engine_key = str(engine).strip().lower()
    if engine_key not in ("legacy", "v2"):
        raise ValueError(f"不支持的 engine 类型: {engine!r}，允许值为 'legacy' 或 'v2'。")

    sku_list: List[CargoSKU] = list(cargo_skus)
    t0 = time.perf_counter()
    if engine_key == "v2":
        raw_placements: List[Placement] = solve_v2_construct(
            container_spec,
            sku_list,
            budget_s=float(budget_s),
            seed=seed,
            options=dict(options) if options else None,
        )
        runtime_s = time.perf_counter() - t0
        c_vol = max(container_spec.volume, 1e-9)
        placed_vol = sum(p.volume for p in raw_placements)
        util_pct = (placed_vol / c_vol) * 100.0
        total_req = sum(int(s.quantity.required) for s in sku_list)
        placed_count = len(raw_placements)
        unplaced_count = max(0, total_req - placed_count)
        total_weight_kg = sum(float(p.weight_kg) for p in raw_placements)
        status = "OPTIMAL" if unplaced_count == 0 else "FEASIBLE"
    else:
        solver = UnifiedSolver(container_spec)
        solution = solver.solve(
            sku_list,
            options=dict(options) if options else None,
            seed=seed,
            time_budget=float(budget_s),
        )
        runtime_s = time.perf_counter() - t0
        raw_placements = list(solution.placements)
        util_pct = float(solution.volume_utilization_pct)
        placed_count = int(solution.placed_count)
        unplaced_count = int(solution.unplaced_count)
        total_weight_kg = float(solution.total_weight_kg)
        status = str(solution.status)

    hard_report = validate_plan_hard_constraints(
        container_spec,
        raw_placements,
        sku_list,
    )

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
            "hard_constraint_report": {
                "is_valid": hard_report.is_valid,
                "collision_count": hard_report.collision_count,
                "oob_count": hard_report.oob_count,
                "validator_fatal_count": hard_report.validator_fatal_count,
                "upright_display_violations": hard_report.upright_display_violations,
                "heavy_on_light_violations": hard_report.heavy_on_light_violations,
                "total_hard_violations": hard_report.total_hard_violations,
                "reasons": list(hard_report.reasons),
            },
        },
    )
