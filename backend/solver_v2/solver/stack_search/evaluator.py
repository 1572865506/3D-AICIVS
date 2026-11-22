"""模板评分：体积/刚性/稳定性代理。"""

from __future__ import annotations

from typing import Dict

from .models import StackTemplate


def score_template(t: StackTemplate, remaining: Dict[str, int]) -> float:
    """轻量评分，只用于模板排序，不替代门禁/验证器。"""
    # rigid 由模板显式计数，不在层上推断
    rigid = t.rigid_count * 120.0
    volume = t.total_volume_m3 * 40.0
    # 顶层 footprint 越小，越容易给后续留连续空间
    top_ratio = (t.top_footprint[0] * t.top_footprint[1]) / max(1e-9, t.base_footprint[0] * t.base_footprint[1])
    residual = (1.0 - min(1.0, top_ratio)) * 5.0
    # 层数过多增加不稳定风险
    layer_penalty = max(0, t.layer_count - 6) * 3.0
    return round(rigid + volume + t.stability_score + residual - layer_penalty, 4)
