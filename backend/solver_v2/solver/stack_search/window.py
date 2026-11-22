"""2–3 个 SKU 类型的前瞻窗口。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

from backend.solver_v2.domain.models import CargoSKU


@dataclass(frozen=True)
class Window:
    sku_ids: tuple
    phase: str
    zone: str
    reason: str


def _phase_of(sku: CargoSKU) -> str:
    if sku.target_zone is not None and sku.target_zone.name == "DOOR":
        return "DOOR_LAST"
    if sku.target_zone is not None and sku.target_zone.name == "REAR":
        return "FIRST"
    return "MAIN"


def select_window(
    cargo: Sequence[CargoSKU],
    remaining: Dict[str, int],
    k: int = 3,
    exclude: Sequence[str] = (),
) -> Window:
    """选择接下来 2–3 种 SKU；门封/刚性/大件优先，但不混阶段。"""
    excluded = set(exclude or ())
    active = [c for c in cargo if remaining.get(c.sku_id, 0) > 0 and c.sku_id not in excluded]
    if not active:
        return Window((), "MAIN", "ANY", "empty")
    # 以第一个门封/主区作为阶段锚点，避免把门封和主区混入同一模板
    door = [c for c in active if _phase_of(c) == "DOOR_LAST"]
    phase = "DOOR_LAST" if door else _phase_of(active[0])
    pool = door if door else [c for c in active if _phase_of(c) == phase]
    if not pool:
        pool = active
    pool.sort(key=lambda c: (
        c.quantity.is_elastic,          # 刚性优先
        -c.quantity.required,           # 数量大的优先
        -(c.box.x * c.box.y * c.box.z), # 大件优先
        c.sku_id,
    ))
    chosen = pool[:max(2, min(int(k), 3))]
    return Window(tuple(c.sku_id for c in chosen), phase,
                  chosen[0].target_zone.name if chosen[0].target_zone else "ANY",
                  "door_rigid_first" if door else "constraint_tightness")
