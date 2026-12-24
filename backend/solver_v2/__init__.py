"""
Solver V2 Package Root
3D-AICIVS 装柜引擎统一入口（RSI 特种兵战队 + 冻结历史守门员兼容）。

用途：
- 默认通过 RSISolverFacade 调度 6 大场景特种兵战队并强制经独立硬约束复检；
- 支持环境变量 AICIVS_SOLVER_MODE=legacy 或 options["engine"]="legacy" 回退冻结的 UnifiedSolver。
"""
import os
from typing import Any, Dict, List, Optional

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.rsi.facade import RSISolverFacade
from backend.solver_v2.solver.baseline_solver import SolverSolution
from backend.solver_v2.solver.unified_solver import UnifiedSolver

__version__ = "3.0.0-rsi"


def solve(
    container: ContainerSpec,
    cargo_list: List[CargoSKU],
    options: Optional[Dict[str, Any]] = None,
    **kwargs,
) -> SolverSolution:
    """统一单柜求解入口（默认 RSI 特种兵战队，可通过 AICIVS_SOLVER_MODE=legacy 回退）。"""
    merged_options = dict(options or {})
    merged_options.update(kwargs)
    mode_env = os.environ.get("AICIVS_SOLVER_MODE", "rsi").strip().lower()
    req_engine = str(merged_options.get("engine", "")).strip().lower()
    if mode_env == "legacy" or req_engine == "legacy":
        solver = UnifiedSolver(container)
        return solver.solve(cargo_list, options=merged_options)
    return RSISolverFacade(container).solve(cargo_list, options=merged_options)


__all__ = ["solve", "RSISolverFacade", "UnifiedSolver", "SolverSolution"]
