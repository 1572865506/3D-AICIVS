"""WSLS 数据模型：柱位堆叠模板。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Tuple


@dataclass(frozen=True)
class LayerSpec:
    """模板中的一层货物。"""

    sku_id: str
    name: str
    orientation: str
    dx: float
    dy: float
    dz: float
    weight_kg: float
    is_flat: bool = False
    is_side: bool = False
    zone: str = "ANY"
    phase: str = "MAIN"

    @property
    def volume_m3(self) -> float:
        return round(self.dx * self.dy * self.dz, 6)


@dataclass(frozen=True)
class TemplateLimits:
    """枚举预算与合法性参数。"""

    max_layers: int = 8
    max_templates: int = 50
    max_branches: int = 5000
    min_support_ratio: float = 0.70
    footprint_tolerance_m: float = 1e-4


@dataclass(frozen=True)
class StackTemplate:
    """一个柱位/堆叠模板。

    layers[0] 是最底层；base_footprint 是底层 footprint；
    上层 footprint 不得大于其直接下层。
    """

    template_id: str
    base_sku_id: str
    base_footprint: Tuple[float, float]
    layers: Tuple[LayerSpec, ...]
    total_height: float
    total_volume_m3: float
    rigid_count: int
    elastic_count: int
    counts: Dict[str, int] = field(default_factory=dict)
    zone: str = "ANY"
    phase: str = "MAIN"
    stability_score: float = 0.0
    residual_shape: str = "FLAT"
    provenance: str = ""

    @property
    def layer_count(self) -> int:
        return len(self.layers)

    @property
    def top_footprint(self) -> Tuple[float, float]:
        if not self.layers:
            return self.base_footprint
        top = self.layers[-1]
        return (top.dx, top.dy)

    def signature(self) -> Tuple:
        return (
            self.base_footprint,
            tuple((l.sku_id, l.orientation, l.dx, l.dy, l.dz) for l in self.layers),
        )
