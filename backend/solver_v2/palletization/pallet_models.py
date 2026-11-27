"""
两阶段托盘化引擎（Box -> Pallet -> Container）领域模型与国际标准托盘库。

定义标准托盘规格（EUR_EPAL / US_GMA / ISO_1100）、托盘局部装箱记录、
已组装整托对象（BuiltPallet）及端到端托盘化装柜结果（PalletizedPlanResult）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

from backend.solver_v2.domain.models import (
    CargoSKU,
    ContainerSpec,
    PackingRole,
    Placement,
    ZoneType,
)
from backend.solver_v2.solver.baseline_solver import SolverSolution
from backend.solver_v2.validation.types import ValidationResult


@dataclass(frozen=True)
class PalletSpec:
    """国际标准托盘物理与承载规格。"""

    code: str
    name: str
    length_m: float
    width_m: float
    base_height_m: float
    tare_weight_kg: float
    max_gross_height_m: float
    max_gross_weight_kg: float
    max_overhang_m: float = 0.0
    forklift_entry: str = "4_WAY"

    def __post_init__(self) -> None:
        if self.length_m <= 0 or self.width_m <= 0 or self.base_height_m <= 0:
            raise ValueError(f"托盘尺寸必须为正数: {self.code}")
        if self.max_gross_height_m <= self.base_height_m:
            raise ValueError(f"托盘最大毛高必须大于底座高度: {self.code}")
        if self.max_gross_weight_kg <= self.tare_weight_kg:
            raise ValueError(f"托盘最大毛重必须大于自重: {self.code}")
        if self.max_overhang_m < 0:
            raise ValueError(f"托盘允许悬出量不能为负: {self.code}")

    @property
    def effective_length_m(self) -> float:
        """含允许悬出量后的最大可排长度（m）。"""
        return round(self.length_m + 2.0 * self.max_overhang_m, 6)

    @property
    def effective_width_m(self) -> float:
        """含允许悬出量后的最大可排宽度（m）。"""
        return round(self.width_m + 2.0 * self.max_overhang_m, 6)

    @property
    def max_cargo_height_m(self) -> float:
        """托盘底座以上最大货物堆高（m）。"""
        return round(self.max_gross_height_m - self.base_height_m, 6)

    @property
    def max_cargo_weight_kg(self) -> float:
        """扣除托盘自重后的最大货物净重（kg）。"""
        return round(self.max_gross_weight_kg - self.tare_weight_kg, 4)


STANDARD_PALLETS: Dict[str, PalletSpec] = {
    "EUR_EPAL": PalletSpec(
        code="EUR_EPAL",
        name="欧标托盘 (EUR / EPAL 1)",
        length_m=1.20,
        width_m=0.80,
        base_height_m=0.144,
        tare_weight_kg=25.0,
        max_gross_height_m=1.80,
        max_gross_weight_kg=1500.0,
        max_overhang_m=0.0,
        forklift_entry="4_WAY",
    ),
    "US_GMA": PalletSpec(
        code="US_GMA",
        name="美标托盘 (US GMA 48x40in)",
        length_m=1.219,
        width_m=1.016,
        base_height_m=0.140,
        tare_weight_kg=22.0,
        max_gross_height_m=1.80,
        max_gross_weight_kg=1500.0,
        max_overhang_m=0.0,
        forklift_entry="4_WAY",
    ),
    "ISO_1100": PalletSpec(
        code="ISO_1100",
        name="亚太/海运标托盘 (ISO 1100x1100)",
        length_m=1.10,
        width_m=1.10,
        base_height_m=0.140,
        tare_weight_kg=20.0,
        max_gross_height_m=1.80,
        max_gross_weight_kg=1500.0,
        max_overhang_m=0.0,
        forklift_entry="4_WAY",
    ),
}


def get_pallet_spec(pallet: Union[str, PalletSpec]) -> PalletSpec:
    """根据托盘编码或对象解析标准 PalletSpec。"""
    if isinstance(pallet, PalletSpec):
        return pallet
    key = str(pallet).strip().upper()
    if key not in STANDARD_PALLETS:
        raise ValueError(f"未知托盘规格 '{pallet}'，可选: {sorted(STANDARD_PALLETS.keys())}")
    return STANDARD_PALLETS[key]


@dataclass(frozen=True)
class LocalPalletPlacement:
    """单箱在托盘局部坐标系中的放置记录（local_z 从托盘顶面起算 >= 0）。"""

    sku_id: str
    local_x: float
    local_y: float
    local_z: float
    dx: float
    dy: float
    dz: float
    weight_kg: float
    layer_index: int = 0
    orientation_name: str = "UPRIGHT_NORMAL"


@dataclass
class BuiltPallet:
    """Stage 1 组托输出的单个整托实体。"""

    pallet_id: str
    pallet_spec: PalletSpec
    local_placements: List[LocalPalletPlacement]
    gross_length_m: float
    gross_width_m: float
    gross_height_m: float
    gross_weight_kg: float
    is_homogeneous: bool
    stackable_on_top: bool
    top_coverage_ratio: float = 1.0
    target_zone: Optional[ZoneType] = None
    packing_roles: Tuple[PackingRole, ...] = (PackingRole.MAIN_WALL,)
    virtual_sku: Optional[CargoSKU] = None

    def sku_counts(self) -> Dict[str, int]:
        """统计该托盘内各原箱 SKU 的装载数量。"""
        counts: Dict[str, int] = {}
        for lp in self.local_placements:
            counts[lp.sku_id] = counts.get(lp.sku_id, 0) + 1
        return counts


@dataclass
class PalletizedPlanResult:
    """端到端两阶段托盘化装柜求解结果。"""

    status: str
    container: ContainerSpec
    pallet_spec: PalletSpec
    placements: List[Placement]
    pallet_bases: List[Dict[str, Any]]
    pallet_count: int
    utilization: float
    unplaced_skus: Dict[str, int]
    built_pallets: List[BuiltPallet] = field(default_factory=list)
    placed_pallet_ids: List[str] = field(default_factory=list)
    validation_result: Optional[ValidationResult] = None
    solver_solution: Optional[SolverSolution] = None
    unwrapped_issues: List[str] = field(default_factory=list)
