"""小型候选方案排序器（P1）。

定位：
    模型只负责“候选方案排序/建议”，不生成放置、不改物理约束；
    最终放置仍由 UnifiedSolver + 统一门禁 + 独立验证器裁决。
    默认影子模式：服务端只记录模型推荐，不改变现有推荐结果。

输入：候选方案 meta（server.py 的 plans 列表项）。
输出：分数、排序、推荐 key；模型为 JSON（线性 ranker）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

FEATURE_NAMES = [
    "utilization",
    "placedCount",
    "rigidRatioPct",
    "score",
    "planQualityScore",
    "gate_pass",
    "gate_warn",
    "gate_reject",
    "system_recommended",
    "profile_volume",
    "profile_balanced",
    "profile_safety",
]

_EPS = 1e-9


def extract_features(plan: Dict[str, Any], manifest: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """从候选方案 meta 提取固定特征；缺失值用 0，不做猜测。"""
    gate = str(plan.get("gateVerdict") or "").upper()
    profile = str(plan.get("profile") or "").upper()
    features = {
        "utilization": float(plan.get("utilization") or 0.0),
        "placedCount": float(plan.get("placedCount") or 0.0),
        "rigidRatioPct": float(plan.get("rigidRatioPct") or 0.0),
        "score": float(plan.get("score") or 0.0),
        "planQualityScore": float(plan.get("planQualityScore") or 0.0),
        "gate_pass": 1.0 if gate == "PASS" else 0.0,
        "gate_warn": 1.0 if gate == "WARN" else 0.0,
        "gate_reject": 1.0 if gate == "REJECT" else 0.0,
        "system_recommended": 1.0 if plan.get("recommended") else 0.0,
        "profile_volume": 1.0 if profile == "VOLUME_FIRST" else 0.0,
        "profile_balanced": 1.0 if profile == "BALANCED" else 0.0,
        "profile_safety": 1.0 if profile == "SAFETY_FIRST" else 0.0,
    }
    if manifest:
        # 货单特征可作为上下文，但当前模型不强制使用；保留在 dict 供扩展。
        features["manifest_sku_count"] = float(manifest.get("skuCount") or 0.0)
        features["manifest_total_cbm"] = float(manifest.get("totalCbm") or 0.0)
        features["manifest_panel_ratio"] = float(manifest.get("panelRatio") or 0.0)
    return features


def _vector(features: Dict[str, float], names: Sequence[str]) -> List[float]:
    return [float(features.get(name, 0.0) or 0.0) for name in names]


def heuristic_score(plan: Dict[str, Any]) -> float:
    """无模型时的可解释冷启动分数；只用于排序，不用于交付。"""
    feats = extract_features(plan)
    gate_penalty = 40.0 * feats["gate_reject"] + 8.0 * feats["gate_warn"]
    return (
        feats["utilization"] * 1.0
        + feats["rigidRatioPct"] * 0.8
        + feats["score"] * 0.4
        + feats["planQualityScore"] * 0.2
        + 3.0 * feats["system_recommended"]
        - gate_penalty
    )


class LinearPlanRanker:
    """标准化线性模型：score = bias + Σ(w_i * (x_i - mean_i) / std_i)。"""

    def __init__(self, payload: Dict[str, Any]):
        self.feature_names = list(payload.get("feature_names") or FEATURE_NAMES)
        self.mean = [float(v) for v in payload.get("mean") or [0.0] * len(self.feature_names)]
        self.std = [float(v) or 1.0 for v in payload.get("std") or [1.0] * len(self.feature_names)]
        self.weights = [float(v) for v in payload.get("weights") or [0.0] * len(self.feature_names)]
        self.bias = float(payload.get("bias") or 0.0)
        self.metrics = payload.get("metrics") or {}
        self.trained_at = payload.get("trained_at")

    def score(self, plan: Dict[str, Any]) -> float:
        feats = extract_features(plan)
        xs = _vector(feats, self.feature_names)
        z = self.bias
        for x, mu, sd, w in zip(xs, self.mean, self.std, self.weights):
            z += w * ((x - mu) / (sd if abs(sd) > _EPS else 1.0))
        return z

    def rank(self, plans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        scored = [(self.score(p), i, p) for i, p in enumerate(plans)]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            {**plan, "rankerScore": round(score, 4)}
            for score, _i, plan in scored
        ]


def load_ranker(path: str | Path) -> Optional[LinearPlanRanker]:
    p = Path(path)
    if not p.exists():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return LinearPlanRanker(payload)


def shadow_rank(plans: List[Dict[str, Any]], model: Optional[LinearPlanRanker]) -> Dict[str, Any]:
    """影子排序：返回模型推荐与系统推荐对比，不修改输入/交付方案。"""
    if not plans:
        return {"enabled": False, "reason": "no_candidates"}
    if model is None:
        ordered = sorted(plans, key=heuristic_score, reverse=True)
        model_name = "heuristic"
    else:
        ordered = model.rank(plans)
        model_name = "linear"
    system_key = next((p.get("key") for p in plans if p.get("recommended")), None)
    model_key = ordered[0].get("key") if ordered else None
    return {
        "enabled": True,
        "model": model_name,
        "recommendedPlanKey": model_key,
        "systemRecommendedPlanKey": system_key,
        "agreesWithSystem": bool(model_key and model_key == system_key),
        "orderedKeys": [p.get("key") for p in ordered],
        "scores": {str(p.get("key")): p.get("rankerScore", heuristic_score(p)) for p in ordered},
    }


def train_logistic(rows: Sequence[Dict[str, Any]], epochs: int = 500, lr: float = 0.08,
                   l2: float = 1e-3) -> Dict[str, Any]:
    """用候选级数据训练线性 ranker；返回可序列化模型。

    rows: [{features: {...}, label: 0/1, group_id, candidate_key}, ...]
    标签是专家是否选中该候选；正负样本加权，避免候选数不均衡。
    """
    if not rows:
        raise ValueError("EMPTY_DATASET")
    names = list(FEATURE_NAMES)
    xs = [_vector(r.get("features") or {}, names) for r in rows]
    ys = [1.0 if int(r.get("label") or 0) > 0 else 0.0 for r in rows]
    n = len(xs)
    dim = len(names)
    mean = [sum(x[j] for x in xs) / n for j in range(dim)]
    std = []
    for j in range(dim):
        var = sum((x[j] - mean[j]) ** 2 for x in xs) / n
        std.append(math.sqrt(var) if var > 1e-12 else 1.0)
    zs = [[(x[j] - mean[j]) / std[j] for j in range(dim)] for x in xs]
    pos = sum(ys)
    neg = n - pos
    w_pos = (n / (2.0 * pos)) if pos > 0 else 1.0
    w_neg = (n / (2.0 * neg)) if neg > 0 else 1.0
    weights = [0.0] * dim
    bias = 0.0

    for _ in range(max(1, epochs)):
        grad_w = [0.0] * dim
        grad_b = 0.0
        for z, y in zip(zs, ys):
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, bias + sum(w * v for w, v in zip(weights, z))))))
            sample_w = w_pos if y > 0.5 else w_neg
            err = (p - y) * sample_w
            grad_b += err
            for j in range(dim):
                grad_w[j] += err * z[j]
        bias -= lr * grad_b / n
        for j in range(dim):
            weights[j] -= lr * (grad_w[j] / n + l2 * weights[j])

    # 训练集 pairwise accuracy：同组正样本分数 > 负样本分数
    groups: Dict[str, List[Tuple[float, float]]] = {}
    for z, y, r in zip(zs, ys, rows):
        gid = str(r.get("group_id") or "")
        groups.setdefault(gid, []).append((y, bias + sum(w * v for w, v in zip(weights, z))))
    pairs = correct = 0
    for vals in groups.values():
        positives = [s for y, s in vals if y > 0.5]
        negatives = [s for y, s in vals if y <= 0.5]
        for ps in positives:
            for ns in negatives:
                pairs += 1
                correct += 1 if ps > ns else 0
    return {
        "version": 1,
        "model_type": "linear_logistic",
        "feature_names": names,
        "mean": mean,
        "std": std,
        "weights": weights,
        "bias": bias,
        "metrics": {
            "rows": n,
            "positives": int(pos),
            "negatives": int(neg),
            "pairwise_accuracy": round(correct / pairs, 4) if pairs else None,
        },
    }
