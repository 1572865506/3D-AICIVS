"""
新通用装柜引擎不可变数据模型（P0）。

用途：
- 定义引擎与评估器共享的纯不可变数据类，剥离求解器私有状态；
- 严格通用化，不含任何特定货单、特定商品编号或特定尺寸硬编码。

输入/输出：
- 提供 from_domain 类方法，从 ContainerSpec / CargoSKU / Placement 构造不可变对象。

被谁调用：
- backend/solver_v2/engine/adapter.py、constraints.py、bench/run_bench.py
"""
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, Placement


@dataclass(frozen=True)
class Box3D:
    """三维不可变尺寸（单位：米，canonical 坐标系 x=长, y=宽, z=高）。"""
    x: float
    y: float
    z: float

    def __post_init__(self) -> None:
        if self.x <= 0.0 or self.y <= 0.0 or self.z <= 0.0:
            raise ValueError(f"Box3D 尺寸必须严格为正: ({self.x}, {self.y}, {self.z})")

    @property
    def volume(self) -> float:
        return self.x * self.y * self.z


@dataclass(frozen=True)
class EngineContainer:
    """不可变集装箱规格描述。"""
    code: str
    dim: Box3D
    max_payload_kg: float
    door_zone_length_m: float = 1.2
    rear_zone_length_m: float = 1.0
    top_forklift_clearance_m: float = 0.0

    @property
    def volume(self) -> float:
        return self.dim.volume

    @classmethod
    def from_domain(cls, spec: ContainerSpec) -> "EngineContainer":
        return cls(
            code=spec.code,
            dim=Box3D(x=spec.Lx, y=spec.Ly, z=spec.Lz),
            max_payload_kg=float(spec.max_payload_kg),
            door_zone_length_m=float(spec.door_zone_length_m),
            rear_zone_length_m=float(spec.rear_zone_length_m),
            top_forklift_clearance_m=float(spec.top_forklift_clearance_m),
        )


@dataclass(frozen=True)
class EngineItem:
    """不可变货物条目描述（由 CargoSKU 投影而来，不含业务文本）。"""
    item_id: str
    dim: Box3D
    weight_kg: float
    required_qty: int
    min_qty: int = 0
    is_elastic: bool = False
    cargo_class: str = CargoClass.STANDARD.value
    allow_upright: bool = True
    allow_flat: bool = False
    allow_side: bool = False
    allow_stacking_on_top: bool = True
    must_be_on_floor: bool = False
    max_stack_layers: Optional[int] = None
    max_bearing_kg: Optional[float] = None
    unload_stop: Optional[int] = None

    @property
    def unit_volume(self) -> float:
        return self.dim.volume

    @property
    def total_volume(self) -> float:
        return self.dim.volume * self.required_qty

    @classmethod
    def from_domain(cls, cargo: CargoSKU) -> "EngineItem":
        ori, stk = cargo.orientation_policy, cargo.stacking_policy
        return cls(
            item_id=cargo.sku_id,
            dim=Box3D(x=cargo.box.x, y=cargo.box.y, z=cargo.box.z),
            weight_kg=float(cargo.weight_kg),
            required_qty=int(cargo.quantity.required),
            min_qty=int(cargo.quantity.min_quantity),
            is_elastic=bool(cargo.quantity.is_elastic),
            cargo_class=cargo.cargo_class.value,
            allow_upright=bool(ori.allow_upright),
            allow_flat=bool(ori.allow_flat),
            allow_side=bool(ori.allow_side),
            allow_stacking_on_top=bool(stk.allow_stacking_on_top),
            must_be_on_floor=bool(stk.must_be_on_floor),
            max_stack_layers=stk.max_stack_layers,
            max_bearing_kg=stk.max_bearing_kg,
            unload_stop=cargo.unload_stop,
        )


@dataclass(frozen=True)
class EnginePlacement:
    """不可变单箱放置结果。"""
    placement_id: str
    item_id: str
    x: float
    y: float
    z: float
    dx: float
    dy: float
    dz: float
    weight_kg: float
    orientation_name: str = "UPRIGHT_NORMAL"
    is_upright: bool = True
    context: str = "GENERAL"

    @property
    def volume(self) -> float:
        return self.dx * self.dy * self.dz

    @classmethod
    def from_domain(cls, p: Placement) -> "EnginePlacement":
        return cls(
            placement_id=p.placement_id,
            item_id=p.sku_id,
            x=float(p.position.x),
            y=float(p.position.y),
            z=float(p.position.z),
            dx=float(p.orientation.dx),
            dy=float(p.orientation.dy),
            dz=float(p.orientation.dz),
            weight_kg=float(p.weight_kg),
            orientation_name=p.orientation.name,
            is_upright=bool(p.orientation.is_upright),
            context=p.context.value,
        )


@dataclass(frozen=True)
class EngineScore:
    """不可变方案综合评分摘要。"""
    volume_utilization_pct: float
    theoretical_upper_bound_pct: float
    upper_bound_gap_pct: float
    placed_count: int
    unplaced_count: int
    total_weight_kg: float
    hard_violation_count: int
    is_valid: bool


@dataclass(frozen=True)
class EnginePlan:
    """不可变完整装柜求解方案。"""
    engine: str
    status: str
    container: EngineContainer
    items: Tuple[EngineItem, ...]
    placements: Tuple[EnginePlacement, ...]
    score: EngineScore
    runtime_s: float
    raw_placements: Tuple[Placement, ...] = field(default_factory=tuple, repr=False)
    metadata: Dict[str, Any] = field(default_factory=dict)
