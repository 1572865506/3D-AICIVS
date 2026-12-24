"""
Policy-Value 网络纯 NumPy 推理（生产端零 torch 依赖）。

用途：
- 加载 PC 上由 PyTorch 训练并导出的 `.npz` 权重 + `.json` 元数据（含 SHA-256），
  在生产 Mac / 纯 CPU 环境做 < 0.3ms 单步推理；
- 提供两个引擎钩子：
  `as_policy_hook()` → `block_policy_fn(state, ems, blocks)` 的候选块 logit 重排先验；
  `as_value_hook()`  → `value_pruner_fn(state, container, sku_map)` 的残局价值修正项；
- 权重结构必须与 `training/rsi_torch/model.py` 逐层一致（由数值对齐测试守护）。

输入/输出：
- 输入：`models/<id>.npz`（权重）+ `models/<id>.json`（结构/指纹/指标）
- 输出：logit 列表、价值分数、可直接注入引擎的可调用钩子

被谁调用：
- backend/solver_v2/rsi/pruner_models.py、curriculum.py、selfplay.py、tests/
"""
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

from backend.solver_v2.rsi.features_v2 import (
    ACTION_DIM,
    GRID_X,
    GRID_Y,
    NICHE_DIM,
    STATE_DIM,
    STATE_DIM_V4,
    extract_action_matrix,
    extract_state_features_v2,
    extract_state_features_v4,
)

HIDDEN = 32
CONV_OUT = 8
CONV_KERNEL = 3
CONV_FLAT = CONV_OUT * GRID_X
REST_DIM = STATE_DIM - GRID_X * GRID_Y
VALUE_HIDDEN = 16
MODEL_TYPE = "pv_net_v3"
MODEL_TYPES = ("pv_net_v3", "pv_net_v4")

WEIGHT_KEYS = (
    "conv_w", "conv_b", "w_h", "b_h", "w_r", "b_r", "w_a", "b_a",
    "w_j", "b_j", "w_l", "b_l", "w_v", "b_v", "w_out", "b_out",
    "means_s", "stds_s", "means_a", "stds_a",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relu(vec: np.ndarray) -> np.ndarray:
    return np.maximum(vec, 0.0)


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    exp_x = math.exp(x)
    return exp_x / (1.0 + exp_x)


class PVNetPolicyValue:
    """纯 NumPy Policy-Value 网络（状态编码 + 动作打分头 + 价值头）。

    同时兼容 `pv_net_v3`（68 维状态）与 `pv_net_v4`（74 维状态，含 Niche One-Hot）：
    网络维度以 `.json` 元数据中的 `state_dim / hidden / value_hidden / conv_*` 为准，
    旧快照回滚只需重新加载对应模型文件，无需改动代码。
    """

    def __init__(self, weights: Dict[str, np.ndarray], meta: Optional[Dict[str, Any]] = None,
                 *, niche: Optional[str] = None) -> None:
        self.meta = dict(meta or {})
        self.model_type = str(self.meta.get("model_type") or MODEL_TYPE)
        if self.model_type not in MODEL_TYPES:
            raise ValueError(f"不支持的模型类型: {self.model_type!r}")
        self.niche = niche
        self.state_dim = int(self.meta.get("state_dim")
                             or (STATE_DIM_V4 if self.model_type == "pv_net_v4" else STATE_DIM))
        self.action_dim = int(self.meta.get("action_dim") or ACTION_DIM)
        self.hidden = int(self.meta.get("hidden") or HIDDEN)
        self.value_hidden = int(self.meta.get("value_hidden") or VALUE_HIDDEN)
        self.conv_out = int(self.meta.get("conv_out") or CONV_OUT)
        self.conv_kernel = int(self.meta.get("conv_kernel") or CONV_KERNEL)
        self.grid_x = int(self.meta.get("grid_x") or GRID_X)
        self.grid_y = int(self.meta.get("grid_y") or GRID_Y)
        self.rest_dim = self.state_dim - self.grid_x * self.grid_y
        if self.rest_dim <= 0:
            raise ValueError(f"模型维度非法: state_dim={self.state_dim}")
        missing = [k for k in WEIGHT_KEYS if k not in weights]
        if missing:
            raise ValueError(f"{self.model_type} 权重缺少键: {missing}")
        self.w = {k: np.asarray(weights[k], dtype=np.float64) for k in WEIGHT_KEYS}
        if self.w["means_s"].shape[0] != self.state_dim:
            raise ValueError(
                f"{self.model_type} 权重与 state_dim 不匹配: "
                f"means_s={self.w['means_s'].shape[0]} state_dim={self.state_dim}")

    # ---------------- 构造/加载 ----------------
    @classmethod
    def from_npz(cls, npz_path: Path, meta: Optional[Dict[str, Any]] = None,
                 expected_sha256: Optional[str] = None, *,
                 niche: Optional[str] = None) -> "PVNetPolicyValue":
        """加载 npz 权重；如提供 expected_sha256 则先做完整性校验。"""
        npz_path = Path(npz_path)
        if expected_sha256:
            actual = sha256_file(npz_path)
            if actual != expected_sha256:
                raise ValueError(f"pv_net 权重指纹不匹配: expected={expected_sha256[:12]} actual={actual[:12]}")
        with np.load(npz_path) as data:
            weights = {k: data[k] for k in data.files if k in WEIGHT_KEYS}
        return cls(weights, meta, niche=niche)

    # ---------------- 前向 ----------------
    def _conv1d(self, height: np.ndarray, weight: np.ndarray, bias: np.ndarray) -> np.ndarray:
        """与 PyTorch `Conv1d(kernel=3, padding=1)` 等价的 float64 前向（维度实例化）。"""
        pad = self.conv_kernel // 2
        padded = np.pad(height, ((0, 0), (pad, pad)), mode="constant")
        out = np.zeros((self.conv_out, self.grid_x), dtype=np.float64)
        for channel in range(self.conv_out):
            acc = np.full(self.grid_x, float(bias[channel]), dtype=np.float64)
            for in_c in range(height.shape[0]):
                for k in range(self.conv_kernel):
                    acc += float(weight[channel, in_c, k]) * padded[in_c, k:k + self.grid_x]
            out[channel] = acc
        return out

    def _encode_state(self, state: Sequence[float]) -> np.ndarray:
        norm = (np.asarray(state, dtype=np.float64) - self.w["means_s"]) / self.w["stds_s"]
        height = norm[10:10 + self.grid_x * self.grid_y].reshape(self.grid_x, self.grid_y).T
        conv = _relu(self._conv1d(height, self.w["conv_w"], self.w["conv_b"]))
        emb_h = _relu(self.w["w_h"] @ conv.reshape(-1) + self.w["b_h"])
        rest = np.concatenate([norm[:10], norm[10 + self.grid_x * self.grid_y:]])
        emb_r = _relu(self.w["w_r"] @ rest + self.w["b_r"])
        return _relu(emb_h + emb_r)

    def logits(self, state: Sequence[float], actions: Sequence[Sequence[float]]) -> List[float]:
        """对一组候选块打分（返回 logit，越大越优先）。"""
        if len(actions) == 0:
            return []
        emb = self._encode_state(state)
        a = np.asarray(actions, dtype=np.float64)
        a_norm = (a - self.w["means_a"]) / self.w["stds_a"]
        hidden = _relu(a_norm @ self.w["w_a"].T + self.w["b_a"])
        joint_in = np.concatenate([np.repeat(emb[None, :], len(a_norm), axis=0), hidden], axis=1)
        joint = _relu(joint_in @ self.w["w_j"].T + self.w["b_j"])
        return [float(v) for v in (joint @ self.w["w_l"] + float(self.w["b_l"][0]))]

    def value(self, state: Sequence[float]) -> float:
        """预测本回合终局利用率（0~100）。"""
        emb = self._encode_state(state)
        hidden = _relu(self.w["w_v"] @ emb + self.w["b_v"])
        return 100.0 * _sigmoid(float(hidden @ self.w["w_out"] + float(self.w["b_out"][0])))

    # ---------------- 引擎钩子 ----------------
    def _state_vector(self, state: Any, niche: Optional[str] = None) -> List[float]:
        """按模型类型提取状态向量：v3 → 68 维；v4 → 68 维 + Niche One-Hot。"""
        label = niche if niche is not None else self.niche
        if self.model_type == "pv_net_v4":
            return extract_state_features_v4(state, state.container, state.sku_map, label)
        return extract_state_features_v2(state, state.container, state.sku_map)

    def as_policy_hook(self, *, beta: float = 1.5, heuristic_weight: float = 1.0,
                       niche: Optional[str] = None
                       ) -> Callable[[Any, Any, Sequence[Any]], List[float]]:
        """候选块重排钩子：`score = -heuristic_weight·rank + beta·z(logit)`。

        关键：logit 先做**批内标准化**（均值 0 / 标准差 1）再乘 beta。
        否则新训练的网络 logit 极差常只有 0.0x，而启发式序间距是 1.0，
        先验会被完全淹没（实测 spread=0.041 时重排恒为 no-op）。
        """
        def _hook(state: Any, ems: Any, blocks: Sequence[Any]) -> List[float]:
            n = len(blocks)
            if n == 0:
                return []
            features = extract_action_matrix(state, ems, blocks)
            state_vec = self._state_vector(state, niche)
            raw = self.logits(state_vec, features)
            if n == 1:
                return [0.0]
            mean = sum(raw) / n
            var = sum((v - mean) ** 2 for v in raw) / n
            std = max(var ** 0.5, 1e-6)
            return [
                -float(heuristic_weight) * idx + float(beta) * ((raw[idx] - mean) / std)
                for idx in range(n)
            ]
        return _hook

    def predict_raw(self, features: Sequence[float]) -> float:
        """兼容 MLPValuePruner 接口：直接给出预测终局利用率（需模型对应维度的状态特征）。"""
        if len(features) != self.state_dim:
            raise ValueError(f"{self.model_type} 需要 {self.state_dim} 维状态特征，收到 {len(features)} 维")
        return self.value(features)

    def predict_bonus(self, features: Sequence[float], *, scale: float = 0.45) -> float:
        """兼容 MLPValuePruner 接口：输出有界奖励 `[-4.0, +4.0]`。"""
        centered = (self.predict_raw(features) - 75.0) * 0.05 * float(scale)
        return max(-4.0, min(4.0, centered))

    def as_hook(self, *, scale: float = 0.45, niche: Optional[str] = None
                ) -> Callable[[Any, Any, Dict[str, Any]], float]:
        """兼容 `load_pruner_hook_from_dir` 的统一钩子入口。"""
        return self.as_value_hook(scale=scale, niche=niche)

    def as_value_hook(self, *, scale: float = 0.45, niche: Optional[str] = None
                      ) -> Callable[[Any, Any, Dict[str, Any]], float]:
        """残局价值修正钩子：输出有界奖励 `[-4.0, +4.0]`（与 MLPValuePruner 同口径）。"""
        def _hook(state: Any, container: Any, sku_map: Dict[str, Any]) -> float:
            features = self._state_vector(state, niche)
            centered = (self.value(features) - 75.0) * 0.05 * float(scale)
            return max(-4.0, min(4.0, centered))
        return _hook


def dump_weights(npz_path: Path, weights: Dict[str, Any]) -> Path:
    """把权重字典写成 npz（训练导出与测试夹具共用）。"""
    npz_path = Path(npz_path)
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(npz_path, **{k: np.asarray(weights[k], dtype=np.float32) for k in WEIGHT_KEYS})
    return npz_path


def random_weights(
    seed: int = 42,
    *,
    state_dim: int = STATE_DIM,
    hidden: int = HIDDEN,
    value_hidden: int = VALUE_HIDDEN,
) -> Dict[str, np.ndarray]:
    """生成一组结构正确的小随机权重（无 torch 环境下的夹具/冒烟测试用）。"""
    rng = np.random.default_rng(int(seed))
    scale = 0.08
    conv_flat = CONV_OUT * GRID_X
    rest_dim = state_dim - GRID_X * GRID_Y
    return {
        "conv_w": rng.normal(0, scale * 4, (CONV_OUT, GRID_Y, CONV_KERNEL)),
        "conv_b": np.zeros(CONV_OUT),
        "w_h": rng.normal(0, scale / math.sqrt(conv_flat), (hidden, conv_flat)),
        "b_h": np.zeros(hidden),
        "w_r": rng.normal(0, scale / math.sqrt(rest_dim), (hidden, rest_dim)),
        "b_r": np.zeros(hidden),
        "w_a": rng.normal(0, scale / math.sqrt(ACTION_DIM), (hidden, ACTION_DIM)),
        "b_a": np.zeros(hidden),
        "w_j": rng.normal(0, scale / math.sqrt(2 * hidden), (hidden, 2 * hidden)),
        "b_j": np.zeros(hidden),
        "w_l": rng.normal(0, 0.05, hidden),
        "b_l": np.zeros(1),
        "w_v": rng.normal(0, scale / math.sqrt(hidden), (value_hidden, hidden)),
        "b_v": np.zeros(value_hidden),
        "w_out": rng.normal(0, 0.05, value_hidden),
        "b_out": np.zeros(1),
        "means_s": np.zeros(state_dim),
        "stds_s": np.ones(state_dim),
        "means_a": np.zeros(ACTION_DIM),
        "stds_a": np.ones(ACTION_DIM),
    }


def _load_meta(data_dir: Optional[Path], model_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if data_dir is None or not model_id:
        return None
    path = Path(data_dir) / "models" / f"{model_id}.json"
    if not path.exists():
        return None
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if str(meta.get("model_type")) in MODEL_TYPES else None


def resolve_npz_path(meta: Dict[str, Any], data_dir: Optional[Path] = None) -> Path:
    """按「data_dir/models/npz_file → data_dir/models/npz_path 文件名 → 原 npz_path」解析权重路径。"""
    candidates: List[Path] = []
    models_dir = (Path(data_dir) / "models") if data_dir is not None else None
    if models_dir is not None:
        if meta.get("npz_file"):
            candidates.append(models_dir / Path(str(meta["npz_file"])).name)
        if meta.get("npz_path"):
            candidates.append(models_dir / Path(str(meta["npz_path"])).name)
    if meta.get("npz_path"):
        candidates.append(Path(str(meta["npz_path"])))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        f"pv_net 权重文件不存在（npz_file={meta.get('npz_file')!r} "
        f"npz_path={meta.get('npz_path')!r} data_dir={data_dir!r}")


def load_pv_net_from_meta(meta: Dict[str, Any], data_dir: Optional[Path] = None) -> PVNetPolicyValue:
    """按元数据加载网络：优先相对 models 目录解析，绝对路径仅作兜底（W1.1）。"""
    npz_path = resolve_npz_path(meta, data_dir)
    return PVNetPolicyValue.from_npz(npz_path, meta=meta, expected_sha256=meta.get("npz_sha256"))


def load_policy_hook_with_status(data_dir: Optional[Path], model_id: Optional[str], *,
                                 beta: float = 1.5, niche: Optional[str] = None):
    """加载策略钩子并返回 (hook, error)；模型不存在/权重损坏时给出可诊断错误（W1.1）。"""
    meta = _load_meta(data_dir, model_id)
    if meta is None:
        return None, f"MODEL_NOT_FOUND: {model_id}"
    try:
        return load_pv_net_from_meta(meta, data_dir=data_dir).as_policy_hook(beta=beta, niche=niche), None
    except Exception as exc:  # noqa: BLE001 - 诊断信息要透出给 facade
        return None, f"{type(exc).__name__}: {exc}"


def load_policy_hook_from_dir(data_dir: Optional[Path], model_id: Optional[str], *,
                              beta: float = 1.5, niche: Optional[str] = None):
    """从 `models/<id>.json` 加载策略先验钩子；模型不存在返回 None（默认关闭）。"""
    hook, _error = load_policy_hook_with_status(data_dir, model_id, beta=beta, niche=niche)
    return hook


def load_value_hook_from_dir(data_dir: Optional[Path], model_id: Optional[str], *,
                             niche: Optional[str] = None):
    """从 `models/<id>.json` 加载价值钩子；模型不存在返回 None。"""
    meta = _load_meta(data_dir, model_id)
    if meta is None:
        return None
    try:
        return load_pv_net_from_meta(meta, data_dir=data_dir).as_value_hook(niche=niche)
    except Exception:
        return None
