"""从 CargoSKU 生成模板层可选朝向（与 UniversalCargoTensor 的朝向语义一致）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from backend.solver_v2.domain.models import CargoSKU


@dataclass(frozen=True)
class LayerOrientation:
    name: str
    dx: float
    dy: float
    dz: float
    is_flat: bool = False
    is_side: bool = False


def permitted_orientations(sku: CargoSKU) -> List[LayerOrientation]:
    """返回该 SKU 允许的层朝向；不静默回退全部朝向。"""
    p = sku.orientation_policy
    l, w, h = sku.box.x, sku.box.y, sku.box.z
    out: List[LayerOrientation] = []
    if p.allow_upright:
        out.append(LayerOrientation("UPRIGHT_NORMAL", l, w, h))
        if abs(l - w) > 1e-4:
            out.append(LayerOrientation("UPRIGHT_ROTATED", w, l, h))
    if p.allow_flat:
        # 与 UniversalCargoTensor 一致：FLAT 把高度换成原 width
        out.append(LayerOrientation("FLAT_NORMAL", l, h, w, is_flat=True))
        if abs(l - h) > 1e-4:
            out.append(LayerOrientation("FLAT_ROTATED", h, l, w, is_flat=True))
    if p.allow_side:
        out.append(LayerOrientation("SIDE_NORMAL", h, w, l, is_side=True))
        if abs(h - w) > 1e-4:
            out.append(LayerOrientation("SIDE_ROTATED", w, h, l, is_side=True))
    # 去重（尺寸相同但名称不同）
    dedup: List[LayerOrientation] = []
    seen = set()
    for o in out:
        key = (round(o.dx, 4), round(o.dy, 4), round(o.dz, 4))
        if key in seen:
            continue
        seen.add(key)
        dedup.append(o)
    return dedup
