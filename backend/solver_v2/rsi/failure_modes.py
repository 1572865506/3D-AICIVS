"""
W6.3 错题失败模式归档：把硬性失败归到可立项的固定类别。

用途：
- 对每次求解的放置结果与硬约束报告归类，写入 `hard_cases` 的 `failure_mode`；
- 后续引擎改进以「消灭某类失败模式」立项，用北极星对应子集验收。

输入/输出：
- 输入：container / skus / placements / HardConstraintReport / gap 与同场景 P90 gap
- 输出：FAILURE_MODES 中的一个字符串

被谁调用：
- backend/solver_v2/rsi/facade.py、curriculum.capture_online_hard_case()
"""
import os
from typing import Any, Optional, Sequence

FAILURE_MODES = (
    "RIGID_STARVED", "ZERO_PLACE", "WEIGHT_BOUND",
    "DOOR_SEAL_FAIL", "LONG_ITEM", "LOW_UTIL", "OTHER",
)


def classify_failure(
    container: Any,
    skus: Sequence[Any],
    placements: Sequence[Any],
    report: Optional[Any] = None,
    *,
    gap_pct: Optional[float] = None,
    p90_gap: Optional[float] = None,
) -> str:
    """按固定优先级归类失败模式（先硬失败，后低利用）。"""
    if not placements:
        return "ZERO_PLACE"
    if report is not None and int(getattr(report, "total_hard_violations", 0) or 0) > 0:
        text = " ".join(str(r) for r in (getattr(report, "reasons", ()) or ())).lower()
        if "door" in text or "封门" in text or "门区" in text:
            return "DOOR_SEAL_FAIL"
    placed: dict = {}
    for p in placements:
        placed[p.sku_id] = placed.get(p.sku_id, 0) + 1
    rigid_req = sum(int(s.quantity.required) for s in skus if not s.quantity.is_elastic)
    rigid_got = sum(min(placed.get(s.sku_id, 0), int(s.quantity.required))
                    for s in skus if not s.quantity.is_elastic)
    if rigid_req > 0 and rigid_got < rigid_req:
        return "RIGID_STARVED"
    inner_max = max(float(getattr(container, "Lx", 0.0)), float(getattr(container, "Ly", 0.0)),
                    float(getattr(container, "Lz", 0.0)))
    long_ratio = float(os.environ.get("RSI_LONG_ITEM_RATIO") or 0.6)
    for s in skus:
        box = getattr(s, "box", None)
        if box is None:
            continue
        longest = max(float(box.x), float(box.y), float(box.z))
        if longest >= inner_max * long_ratio and placed.get(s.sku_id, 0) < int(s.quantity.required):
            return "LONG_ITEM"
    volume = max(float(getattr(container, "volume", 0.0)), 1e-9)
    weight = sum(float(getattr(p, "weight_kg", 0.0)) for p in placements)
    payload = float(getattr(container, "max_payload_kg", 0.0) or 0.0)
    util = sum(float(getattr(p, "volume", 0.0)) for p in placements) / volume * 100.0
    if payload > 0 and weight >= 0.95 * payload and util < 80.0:
        return "WEIGHT_BOUND"
    if gap_pct is not None and p90_gap is not None and float(gap_pct) > float(p90_gap):
        return "LOW_UTIL"
    if gap_pct is not None and float(gap_pct) >= 12.0:
        return "LOW_UTIL"
    return "OTHER"
