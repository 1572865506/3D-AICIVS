"""P3 小型编辑动作排序器（P3 baseline）。

输入：
    - 编辑事件：action / after pose / context / validation / accepted；
    - 建议候选：action / pose / context / validation。
输出：
    - 接受概率分数；用于对合法编辑建议排序（不生成放置、不绕过验证器）。

模型：标准化逻辑回归，JSON 存储；纯 Python。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

EDIT_FEATURE_NAMES = [
    "action_move_x", "action_move_y", "action_move_z", "action_rotate",
    "x_norm", "y_norm", "z_norm", "dx_norm", "dy_norm", "dz_norm",
    "manifest_sku_count", "manifest_total_cbm", "valid",
]

_EPS = 1e-9


def _action_flags(action: str, axis: str = "") -> Dict[str, float]:
    a = (action or "").lower()
    ax = (axis or "").lower()
    return {
        "action_move_x": 1.0 if (a == "move" and ax == "x") else 0.0,
        "action_move_y": 1.0 if (a == "move" and ax == "y") else 0.0,
        "action_move_z": 1.0 if (a == "move" and ax == "z") else 0.0,
        "action_rotate": 1.0 if "rotate" in a else 0.0,
    }


def extract_edit_features(action: str, pose: Dict[str, Any], context: Dict[str, Any],
                          container: Optional[Dict[str, Any]] = None,
                          valid: bool = True, axis: str = "") -> Dict[str, float]:
    ctx = context or {}
    cont = container or ctx.get("container") or {}
    usable = cont.get("usable") or {}
    L = float(usable.get("L") or 12.032)
    W = float(usable.get("W") or 2.352)
    H = float(usable.get("H") or 2.698)
    feats = _action_flags(action, axis)
    feats.update({
        "x_norm": float(pose.get("x", 0) or 0) / L,
        "y_norm": float(pose.get("y", 0) or 0) / W,
        "z_norm": float(pose.get("z", 0) or 0) / H,
        "dx_norm": float(pose.get("dx", 0) or 0) / L,
        "dy_norm": float(pose.get("dy", 0) or 0) / W,
        "dz_norm": float(pose.get("dz", 0) or 0) / H,
        "manifest_sku_count": float(ctx.get("manifestSkuCount") or 0),
        "manifest_total_cbm": float(ctx.get("manifestTotalCbm") or 0),
        "valid": 1.0 if valid else 0.0,
    })
    return feats


def _vector(features: Dict[str, float], names: Sequence[str]) -> List[float]:
    return [float(features.get(n, 0.0) or 0.0) for n in names]


class EditActionRanker:
    def __init__(self, payload: Dict[str, Any]):
        self.feature_names = list(payload.get("feature_names") or EDIT_FEATURE_NAMES)
        self.mean = [float(v) for v in payload.get("mean") or [0.0] * len(self.feature_names)]
        self.std = [float(v) or 1.0 for v in payload.get("std") or [1.0] * len(self.feature_names)]
        self.weights = [float(v) for v in payload.get("weights") or [0.0] * len(self.feature_names)]
        self.bias = float(payload.get("bias") or 0.0)
        self.metrics = payload.get("metrics") or {}

    def score(self, action: str, pose: Dict[str, Any], context: Dict[str, Any],
              container: Optional[Dict[str, Any]] = None, valid: bool = True,
              axis: str = "") -> float:
        feats = extract_edit_features(action, pose, context, container, valid, axis)
        z = self.bias
        for x, mu, sd, w in zip(_vector(feats, self.feature_names), self.mean, self.std, self.weights):
            z += w * ((x - mu) / (sd if abs(sd) > _EPS else 1.0))
        return z

    def rank_suggestions(self, suggestions: List[Dict[str, Any]], context: Dict[str, Any],
                         container: Dict[str, Any]) -> List[Dict[str, Any]]:
        scored = []
        for i, s in enumerate(suggestions):
            sc = self.score(
                str(s.get("action") or ""), s.get("pose") or {}, context, container,
                bool((s.get("validation") or {}).get("valid", True)),
                str(s.get("axis") or ""),
            )
            scored.append((sc, i, {**s, "rankerScore": round(sc, 4)}))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [item[2] for item in scored]


def load_edit_ranker(path: str | Path) -> Optional[EditActionRanker]:
    p = Path(path)
    if not p.exists():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return EditActionRanker(payload) if isinstance(payload, dict) else None


def train_edit_logistic(rows: Sequence[Dict[str, Any]], epochs: int = 400,
                        lr: float = 0.08, l2: float = 1e-3) -> Dict[str, Any]:
    """rows: [{action, pose, context, container, valid, axis, label}]"""
    if not rows:
        raise ValueError("EMPTY_DATASET")
    names = list(EDIT_FEATURE_NAMES)
    xs = [_vector(extract_edit_features(
        r.get("action") or "", r.get("pose") or {}, r.get("context") or {},
        r.get("container"), bool(r.get("valid", True)), r.get("axis") or "",
    ), names) for r in rows]
    ys = [1.0 if int(r.get("label") or 0) > 0 else 0.0 for r in rows]
    n, dim = len(xs), len(names)
    mean = [sum(x[j] for x in xs) / n for j in range(dim)]
    std = []
    for j in range(dim):
        var = sum((x[j] - mean[j]) ** 2 for x in xs) / n
        std.append(math.sqrt(var) if var > 1e-12 else 1.0)
    zs = [[(x[j] - mean[j]) / std[j] for j in range(dim)] for x in xs]
    pos = sum(ys); neg = n - pos
    w_pos = n / (2 * pos) if pos > 0 else 1.0
    w_neg = n / (2 * neg) if neg > 0 else 1.0
    weights, bias = [0.0] * dim, 0.0
    for _ in range(max(1, epochs)):
        gw, gb = [0.0] * dim, 0.0
        for z, y in zip(zs, ys):
            p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, bias + sum(w * v for w, v in zip(weights, z))))))
            sw = w_pos if y > 0.5 else w_neg
            err = (p - y) * sw
            gb += err
            for j in range(dim):
                gw[j] += err * z[j]
        bias -= lr * gb / n
        for j in range(dim):
            weights[j] -= lr * (gw[j] / n + l2 * weights[j])
    # 训练集接受/拒绝排序准确率
    correct = total = 0
    pos_scores = []
    neg_scores = []
    for z, y in zip(zs, ys):
        sc = bias + sum(w * v for w, v in zip(weights, z))
        (pos_scores if y > 0.5 else neg_scores).append(sc)
    for ps in pos_scores:
        for ns in neg_scores:
            total += 1; correct += 1 if ps > ns else 0
    return {
        "version": 1, "model_type": "linear_logistic_edit",
        "feature_names": names, "mean": mean, "std": std,
        "weights": weights, "bias": bias,
        "metrics": {"rows": n, "positives": int(pos), "negatives": int(neg),
                    "pairwise_accuracy": round(correct / total, 4) if total else None},
    }
