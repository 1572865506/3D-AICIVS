"""
RSI 第三层轻量价值剪枝模型库（LinearValuePruner 与 双层残差 MLPValuePruner）。

用途：
- 提供零重依赖、纯 Python `< 0.1ms` 单步 CPU 推理的束搜索前瞻价值剪枝器：
  1. `LinearValuePruner`：标准化岭回归基线模型；
  2. `MLPValuePruner`：基于 `tanh` 隐层 + 线性残差跳跃连接的双层非线性模型，
     捕捉“薄件+高异构+顶空利用率”等非线性耦合价值信号；
- 提供统一模型反序列化与目录钩子加载 `load_pruner_hook_from_dir`。

输入/输出：
- 输入：trajectories 样本列表（10 维状态特征与最终利用率目标）、模型 JSON 字典
- 输出：ValuePruner 实例、有界剪枝打分奖励 `[-4.0, +4.0]` 及 `as_hook()` 回调

被谁调用：
- backend/solver_v2/rsi/distiller.py、curriculum.py、facade.py、tests/
"""
import json
import math
from pathlib import Path
import random
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.rsi.trajectory import FEATURE_NAMES, extract_state_vector


class LinearValuePruner:
    """轻量纯 Python 岭回归残局价值打分器（JSON < 5KB，单步推理 < 0.05ms）。"""

    def __init__(
        self,
        weights: Sequence[float],
        bias: float,
        means: Sequence[float],
        stds: Sequence[float],
        *,
        scale: float = 0.35,
    ) -> None:
        self.weights = [float(w) for w in weights]
        self.bias = float(bias)
        self.means = [float(m) for m in means]
        self.stds = [max(float(s), 1e-4) for s in stds]
        self.scale = float(scale)

    def predict_raw(self, features: Sequence[float]) -> float:
        z = [(float(x) - m) / s for x, m, s in zip(features, self.means, self.stds)]
        return self.bias + sum(w * x for w, x in zip(self.weights, z))

    def predict_bonus(self, features: Sequence[float]) -> float:
        """输出用于辅助束搜索排序的截断价值修正项 [-3.5, +3.5]。"""
        centered = (self.predict_raw(features) - 75.0) * 0.05 * self.scale
        return max(-3.5, min(3.5, centered))

    def as_hook(self) -> Callable[[PlacementState, ContainerSpec, Dict[str, CargoSKU]], float]:
        def _hook(state: PlacementState, container: ContainerSpec, sku_map: Dict[str, CargoSKU]) -> float:
            return self.predict_bonus(extract_state_vector(state, container, sku_map))
        return _hook

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_type": "linear_v1",
            "feature_names": list(FEATURE_NAMES),
            "weights": [round(w, 6) for w in self.weights],
            "bias": round(self.bias, 6),
            "means": [round(m, 6) for m in self.means],
            "stds": [round(s, 6) for s in self.stds],
            "scale": self.scale,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LinearValuePruner":
        return cls(
            weights=data["weights"],
            bias=data["bias"],
            means=data["means"],
            stds=data["stds"],
            scale=float(data.get("scale", 0.35)),
        )


class MLPValuePruner:
    """纯 Python 双层残差非线性价值剪枝器（tanh 隐层 + 线性 skip 连接）。"""

    def __init__(
        self,
        w1: Sequence[Sequence[float]],
        b1: Sequence[float],
        w2: Sequence[float],
        w_skip: Sequence[float],
        bias: float,
        means: Sequence[float],
        stds: Sequence[float],
        *,
        scale: float = 0.45,
    ) -> None:
        self.w1 = [[float(v) for v in row] for row in w1]
        self.b1 = [float(v) for v in b1]
        self.w2 = [float(v) for v in w2]
        self.w_skip = [float(v) for v in w_skip]
        self.bias = float(bias)
        self.means = [float(m) for m in means]
        self.stds = [max(float(s), 1e-4) for s in stds]
        self.scale = float(scale)

    def predict_raw(self, features: Sequence[float]) -> float:
        z = [(float(x) - m) / s for x, m, s in zip(features, self.means, self.stds)]
        out = self.bias + sum(ws * x for ws, x in zip(self.w_skip, z))
        for row, b, w_out in zip(self.w1, self.b1, self.w2):
            act = b + sum(wij * x for wij, x in zip(row, z))
            out += w_out * math.tanh(max(-12.0, min(12.0, act)))
        return out

    def predict_bonus(self, features: Sequence[float]) -> float:
        """输出用于辅助 ID-Beam 排序的有界非线性价值修正项 [-4.0, +4.0]。"""
        centered = (self.predict_raw(features) - 75.0) * 0.05 * self.scale
        return max(-4.0, min(4.0, centered))

    def as_hook(self) -> Callable[[PlacementState, ContainerSpec, Dict[str, CargoSKU]], float]:
        def _hook(state: PlacementState, container: ContainerSpec, sku_map: Dict[str, CargoSKU]) -> float:
            return self.predict_bonus(extract_state_vector(state, container, sku_map))
        return _hook

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_type": "mlp_residual_v2",
            "feature_names": list(FEATURE_NAMES),
            "hidden_dim": len(self.b1),
            "w1": [[round(v, 6) for v in row] for row in self.w1],
            "b1": [round(v, 6) for v in self.b1],
            "w2": [round(v, 6) for v in self.w2],
            "w_skip": [round(v, 6) for v in self.w_skip],
            "bias": round(self.bias, 6),
            "means": [round(m, 6) for m in self.means],
            "stds": [round(s, 6) for s in self.stds],
            "scale": self.scale,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MLPValuePruner":
        return cls(
            w1=data["w1"],
            b1=data["b1"],
            w2=data["w2"],
            w_skip=data["w_skip"],
            bias=data["bias"],
            means=data["means"],
            stds=data["stds"],
            scale=float(data.get("scale", 0.45)),
        )


def _standardize_rows(rows: Sequence[Dict[str, Any]], dim: int):
    xs = [[float(v) for v in r["features"][:dim]] for r in rows]
    ys = [float(r["target"]) for r in rows]
    n = len(xs)
    means = [sum(row[j] for row in xs) / n for j in range(dim)]
    stds = [max((sum((row[j] - means[j]) ** 2 for row in xs) / n) ** 0.5, 1e-4) for j in range(dim)]
    z_xs = [[(row[j] - means[j]) / stds[j] for j in range(dim)] for row in xs]
    return z_xs, ys, means, stds


def fit_linear_pruner(
    rows: Sequence[Dict[str, Any]],
    *,
    l2_reg: float = 0.05,
    epochs: int = 240,
    lr: float = 0.05,
) -> LinearValuePruner:
    """纯 Python 梯度下降拟合标准化岭回归剪枝模型。"""
    dim = len(FEATURE_NAMES)
    if not rows:
        return LinearValuePruner([0.0] * dim, 75.0, [0.0] * dim, [1.0] * dim)
    z_xs, ys, means, stds = _standardize_rows(rows, dim)
    n, w, b = len(z_xs), [0.0] * dim, sum(ys) / len(ys)
    for _ in range(epochs):
        gw, gb = [0.0] * dim, 0.0
        for row, y in zip(z_xs, ys):
            err = (b + sum(wj * xj for wj, xj in zip(w, row))) - y
            gb += err
            for j in range(dim):
                gw[j] += err * row[j]
        b -= lr * (gb / n)
        for j in range(dim):
            w[j] -= lr * ((gw[j] / n) + l2_reg * w[j])
    return LinearValuePruner(w, b, means, stds)


def fit_mlp_pruner(
    rows: Sequence[Dict[str, Any]],
    *,
    hidden_dim: int = 16,
    l2_reg: float = 0.02,
    epochs: int = 220,
    lr: float = 0.025,
    seed: int = 42,
) -> MLPValuePruner:
    """纯 Python 确定性梯度下降训练双层残差非线性剪枝器。"""
    dim = len(FEATURE_NAMES)
    if not rows:
        return MLPValuePruner([[0.0] * dim for _ in range(hidden_dim)], [0.0] * hidden_dim, [0.0] * hidden_dim, [0.0] * dim, 75.0, [0.0] * dim, [1.0] * dim)
    z_xs, ys, means, stds = _standardize_rows(rows, dim)
    rng, n = random.Random(int(seed)), len(z_xs)
    w1 = [[rng.uniform(-0.25, 0.25) for _ in range(dim)] for _ in range(hidden_dim)]
    b1 = [0.0] * hidden_dim
    w2 = [rng.uniform(-0.15, 0.15) for _ in range(hidden_dim)]
    w_skip = [0.0] * dim
    bias = sum(ys) / n

    for _ in range(epochs):
        gw1 = [[0.0] * dim for _ in range(hidden_dim)]
        gb1, gw2, gskip, gbias = [0.0] * hidden_dim, [0.0] * hidden_dim, [0.0] * dim, 0.0
        for row, y in zip(z_xs, ys):
            hs = [math.tanh(max(-12.0, min(12.0, b1[k] + sum(w1[k][j] * row[j] for j in range(dim))))) for k in range(hidden_dim)]
            pred = bias + sum(w_skip[j] * row[j] for j in range(dim)) + sum(w2[k] * hs[k] for k in range(hidden_dim))
            err = pred - y
            gbias += err
            for j in range(dim):
                gskip[j] += err * row[j]
            for k in range(hidden_dim):
                hk = hs[k]
                gw2[k] += err * hk
                dtanh = err * w2[k] * (1.0 - hk * hk)
                gb1[k] += dtanh
                for j in range(dim):
                    gw1[k][j] += dtanh * row[j]
        bias -= lr * (gbias / n)
        for j in range(dim):
            w_skip[j] -= lr * ((gskip[j] / n) + l2_reg * w_skip[j])
        for k in range(hidden_dim):
            w2[k] -= lr * ((gw2[k] / n) + l2_reg * w2[k])
            b1[k] -= lr * (gb1[k] / n)
            for j in range(dim):
                w1[k][j] -= lr * ((gw1[k][j] / n) + l2_reg * w1[k][j])
    return MLPValuePruner(w1, b1, w2, w_skip, bias, means, stds)


def compute_pruner_rmse(pruner: Any, rows: Sequence[Dict[str, Any]]) -> float:
    if not rows:
        return 0.0
    dim = len(FEATURE_NAMES)
    sq = sum((pruner.predict_raw(r["features"][:dim]) - float(r["target"])) ** 2 for r in rows)
    return round((sq / len(rows)) ** 0.5, 4)


def load_pruner_from_dict(data: Dict[str, Any]):
    """按 model_type 反序列化剪枝模型（linear_v1 / mlp_residual_v2 / pv_net_v3 / pv_net_v4）。"""
    model_type = str(data.get("model_type", ""))
    if model_type in ("pv_net_v3", "pv_net_v4"):
        from backend.solver_v2.rsi.nn_infer import load_pv_net_from_meta

        return load_pv_net_from_meta(data)
    if model_type == "mlp_residual_v2":
        return MLPValuePruner.from_dict(data)
    return LinearValuePruner.from_dict(data)


def load_pruner_hook_from_dir(data_dir: Optional[Path], model_id: Optional[str],
                              *, niche: Optional[str] = None):
    """加载剪枝钩子；pv_net_v3/v4 走 NumPy 推理，其余走纯 Python 模型。"""
    if data_dir is None or not model_id:
        return None
    path = Path(data_dir) / "models" / f"{model_id}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if str(data.get("model_type", "")) in ("pv_net_v3", "pv_net_v4"):
        from backend.solver_v2.rsi.nn_infer import load_pv_net_from_meta

        try:
            return load_pv_net_from_meta(data, data_dir=data_dir).as_hook(niche=niche)
        except Exception:
            return None
    return load_pruner_from_dict(data).as_hook()
