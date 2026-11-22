"""P3 编辑建议基线：规则候选 + 独立验证器过滤。

模型尚未训练前，先提供可解释的动作空间：
    对选中箱子生成 X/Y/Z ±step 平移与 90° 旋转候选，
    每个候选都调用 validate_layout，只有合法候选才返回。

后续 P3 模型只对这些候选做排序/打分，不直接生成放置。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.feedback.edit_store import validate_layout


def _find(placements: List[Dict[str, Any]], box_id: str) -> Optional[int]:
    for i, p in enumerate(placements):
        if str(p.get("placement_id") or p.get("objectId") or "") == box_id:
            return i
    return None


def _clone(placements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [dict(p) for p in placements]


def _pose(p: Dict[str, Any]) -> Dict[str, float]:
    return {
        "x": float(p.get("x", 0)), "y": float(p.get("y", 0)), "z": float(p.get("z", 0)),
        "dx": float(p.get("dx", 0)), "dy": float(p.get("dy", 0)), "dz": float(p.get("dz", 0)),
        "orientation": str(p.get("orientation") or "UPRIGHT_NORMAL"),
    }


def suggest_edits(container: Dict[str, Any], cargo: List[Dict[str, Any]],
                  placements: List[Dict[str, Any]], box_id: str,
                  step: float = 0.05, limit: int = 6,
                  ranker: Any = None, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    idx = _find(placements, box_id)
    if idx is None:
        return {"enabled": False, "reason": "BOX_NOT_FOUND", "suggestions": []}
    step = max(0.01, min(float(step or 0.05), 0.25))
    base = placements[idx]
    candidates: List[Dict[str, Any]] = []

    for axis in ("x", "y", "z"):
        for sign in (-1, 1):
            moved = _clone(placements)
            moved[idx][axis] = float(moved[idx].get(axis, 0)) + sign * step
            val = validate_layout(container, cargo, moved)
            if val.get("valid"):
                candidates.append({
                    "action": "move", "axis": axis, "delta": round(sign * step, 4),
                    "pose": _pose(moved[idx]), "validation": val,
                    "label": f"{axis.upper()}{'+' if sign > 0 else '−'}{int(step * 100)}cm",
                })

    rotated = _clone(placements)
    p = rotated[idx]
    dx, dy = float(p.get("dx", 0)), float(p.get("dy", 0))
    name = str(p.get("orientation") or "UPRIGHT_NORMAL")
    p["dx"], p["dy"] = dy, dx
    p["orientation"] = name.replace("_ROTATED", "_NORMAL") if "_ROTATED" in name else name.replace("_NORMAL", "_ROTATED")
    val = validate_layout(container, cargo, rotated)
    if val.get("valid"):
        candidates.append({
            "action": "rotate", "axis": "z", "delta": 90,
            "pose": _pose(rotated[idx]), "validation": val, "label": "旋转 90°",
        })

    # 规则排序：优先低重心/靠内紧凑的合法动作；模型接入后替换此排序。
    candidates.sort(key=lambda c: (c["pose"]["z"], c["pose"]["x"], c["pose"]["y"]))
    ctx = context or {"manifestSkuCount": len(cargo)}
    if ranker is not None:
        candidates = ranker.rank_suggestions(candidates, ctx, container)
    return {"enabled": True, "boxId": box_id, "base": _pose(base),
            "model": "linear_edit" if ranker is not None else "heuristic",
            "suggestions": candidates[:max(1, int(limit or 6))]}
