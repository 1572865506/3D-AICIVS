"""
两阶段托盘化引擎（Box -> Pallet -> Container）包入口。

对外暴露标准托盘库、组托引擎与端到端托盘化装柜求解入口，
全程零侵入调用唯一生产路径 UnifiedSolver 与 IndependentGlobalValidator。
"""
from backend.solver_v2.palletization.pallet_builder import (
    build_pallets,
    compute_effective_max_height,
)
from backend.solver_v2.palletization.pallet_models import (
    STANDARD_PALLETS,
    BuiltPallet,
    LocalPalletPlacement,
    PalletSpec,
    PalletizedPlanResult,
    get_pallet_spec,
)
from backend.solver_v2.palletization.pallet_unwrapper import (
    solve_palletized,
    unwrap_pallet_placement,
)

__all__ = [
    "PalletSpec",
    "STANDARD_PALLETS",
    "get_pallet_spec",
    "LocalPalletPlacement",
    "BuiltPallet",
    "PalletizedPlanResult",
    "compute_effective_max_height",
    "build_pallets",
    "unwrap_pallet_placement",
    "solve_palletized",
]
