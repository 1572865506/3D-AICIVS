"""
新通用装柜引擎契约层（P0）。

用途：
- 提供引擎无关的不可变数据模型（model.py）
- 提供复用生产 IndependentGlobalValidator 与工业硬规则的统一硬约束门禁（constraints.py）
- 提供统一求解入口 solve_with_engine（adapter.py），默认透明代理 UnifiedSolver

输入/输出：
- 输入：标准 ContainerSpec + List[CargoSKU]
- 输出：EnginePlan（含 EnginePlacement、EngineScore 与 HardConstraintReport）

被谁调用：
- bench/run_bench.py、测试套件、以及后续 P1/P2 新引擎接入层
"""
from backend.solver_v2.engine.model import (
    Box3D,
    EngineContainer,
    EngineItem,
    EnginePlacement,
    EnginePlan,
    EngineScore,
)
from backend.solver_v2.engine.constraints import (
    HardConstraintReport,
    validate_plan_hard_constraints,
)
from backend.solver_v2.engine.adapter import (
    EngineNotImplementedError,
    solve_with_engine,
)
from backend.solver_v2.engine.blocks import BlockItemSpec, CandidateBlock, gen_blocks
from backend.solver_v2.engine.bounds import Bounds, compute_bounds
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.engine.lns import gap_fill_state, improve_with_lns
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state
from backend.solver_v2.engine.router import (
    ManifestFeatures,
    RoutePlan,
    extract_manifest_features,
    route_solver_config,
)
from backend.solver_v2.engine.step_budget import ExecutionBudget

__all__ = [
    "Box3D",
    "EngineContainer",
    "EngineItem",
    "EnginePlacement",
    "EngineScore",
    "EnginePlan",
    "HardConstraintReport",
    "validate_plan_hard_constraints",
    "EngineNotImplementedError",
    "solve_with_engine",
    "EMS",
    "EMSSet",
    "BlockItemSpec",
    "CandidateBlock",
    "gen_blocks",
    "Bounds",
    "compute_bounds",
    "ObjectiveWeights",
    "score_state",
    "solve_v2_construct",
    "gap_fill_state",
    "improve_with_lns",
    "ManifestFeatures",
    "RoutePlan",
    "extract_manifest_features",
    "route_solver_config",
    "ExecutionBudget",
]
