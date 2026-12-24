"""
自博弈分片数据集与代际回放缓冲（PyTorch 训练端）。

用途：
- 流式读取 `data/rsi/selfplay/gen_*/<niche>/*.npz` 分片；
- 变长候选集已由采样器 padding + mask，此处直接拼 batch；
- 支持「最近 K 代混合回放」，避免策略只拟合最新教师而遗忘旧分布。

输入/输出：
- 输入：selfplay 根目录、代际窗口 K、batch_size
- 输出：`(state, actions, mask, labels, returns)` 张量批次与训练集归一化统计量

被谁调用：
- training/rsi_torch/train.py
"""
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np
import torch

STATE_DIM = 68
ACTION_DIM = 16


def list_shards(root: Path, replay_generations: int = 3,
                niches: Optional[Sequence[str]] = None) -> List[Path]:
    """列出最近 K 代的分片；`niches` 非空时只保留白名单场景（W6.1）。"""
    root = Path(root)
    if not root.exists():
        return []
    allowed = {str(n) for n in niches} if niches else None
    gens = sorted([p for p in root.iterdir() if p.is_dir() and p.name.startswith("gen_")])
    selected = gens[-max(1, int(replay_generations)):]
    shards = sorted(p for gen in selected for p in gen.rglob("*.npz"))
    if allowed is None:
        return shards
    return [p for p in shards if p.parent.name in allowed]


def load_shards(shards: Sequence[Path], *, state_dim: Optional[int] = None) -> Dict[str, np.ndarray]:
    """把多个分片拼成一个大数组字典（样本量级 1e5 以内足够）。

    状态维度按「最新分片」推断，或由调用方用 `state_dim` 显式指定；
    与目标维度不一致的历史分片（如 v3 时代 68 维）会被跳过并计数，
    避免 v3/v4 混训导致 `np.concatenate` 维度错误。
    同时依据 `ub_util_pct` 计算样本质量权重（利用率越贴近紧上界权重越高）。
    """
    target_dim = int(state_dim) if state_dim else None
    if target_dim is None:
        for path in reversed(list(shards)):
            with np.load(path) as data:
                if "states" in data.files and len(data["states"]):
                    target_dim = int(data["states"].shape[1])
                    break
    skipped = 0
    states, actions, masks, labels, returns, ubs = [], [], [], [], [], []
    for path in shards:
        with np.load(path) as data:
            if "states" not in data.files or len(data["states"]) == 0:
                continue
            if target_dim is not None and int(data["states"].shape[1]) != target_dim:
                skipped += 1
                continue
            states.append(data["states"])
            actions.append(data["actions"])
            masks.append(data["mask"])
            labels.append(data["labels"])
            returns.append(data["returns"])
            ubs.append(data["ub_util_pct"] if "ub_util_pct" in data.files
                       else np.full(len(data["returns"]), 100.0, dtype=np.float32))
    if not states:
        return {
            "states": np.zeros((0, target_dim or STATE_DIM), dtype=np.float32),
            "actions": np.zeros((0, 1, ACTION_DIM), dtype=np.float32),
            "mask": np.zeros((0, 1), dtype=np.float32),
            "labels": np.zeros((0,), dtype=np.int64),
            "returns": np.zeros((0,), dtype=np.float32),
            "ub_util_pct": np.zeros((0,), dtype=np.float32),
            "weights": np.zeros((0,), dtype=np.float32),
            "skipped_shards": int(skipped),
        }
    kmax = max(a.shape[1] for a in actions)
    padded = []
    for a, m in zip(actions, masks):
        if a.shape[1] == kmax:
            padded.append((a, m))
            continue
        pad_k = kmax - a.shape[1]
        padded.append((
            np.pad(a, ((0, 0), (0, pad_k), (0, 0))),
            np.pad(m, ((0, 0), (0, pad_k))),
        ))
    returns_arr = np.concatenate(returns).astype(np.float32)
    ubs_arr = np.concatenate(ubs).astype(np.float32)
    frac = np.clip(returns_arr / np.maximum(ubs_arr, 1e-6), 0.0, 1.0)
    mean_frac = float(frac.mean()) if len(frac) else 1.0
    weights = np.clip(frac / max(mean_frac, 1e-6), 0.25, 4.0).astype(np.float32)
    return {
        "states": np.concatenate(states).astype(np.float32),
        "actions": np.concatenate([p[0] for p in padded]).astype(np.float32),
        "mask": np.concatenate([p[1] for p in padded]).astype(np.float32),
        "labels": np.concatenate(labels).astype(np.int64),
        "returns": returns_arr,
        "ub_util_pct": ubs_arr,
        "weights": weights,
        "skipped_shards": int(skipped),
    }


def compute_normalization(batch: Dict[str, np.ndarray]) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """计算状态/动作的均值与标准差（clamp 到 >=1e-4，避免除零）。"""
    states, actions, mask = batch["states"], batch["actions"], batch["mask"]
    valid_actions = actions[mask > 0] if (mask > 0).any() else actions.reshape(-1, actions.shape[-1])
    means_s = states.mean(axis=0) if len(states) else np.zeros(STATE_DIM)
    stds_s = states.std(axis=0) if len(states) else np.ones(STATE_DIM)
    means_a = valid_actions.mean(axis=0) if len(valid_actions) else np.zeros(ACTION_DIM)
    stds_a = valid_actions.std(axis=0) if len(valid_actions) else np.ones(ACTION_DIM)
    return (
        np.asarray(means_s, dtype=np.float32), np.maximum(np.asarray(stds_s, dtype=np.float32), 1e-4),
        np.asarray(means_a, dtype=np.float32), np.maximum(np.asarray(stds_a, dtype=np.float32), 1e-4),
    )


def split_indices(n: int, val_ratio: float, seed: int = 42) -> Tuple[np.ndarray, np.ndarray]:
    """确定性切分训练/验证下标。"""
    rng = np.random.default_rng(int(seed))
    idx = rng.permutation(int(n))
    cut = int(round(n * max(0.0, min(0.5, float(val_ratio)))))
    return idx[cut:], idx[:cut]


def iterate_batches(
    batch: Dict[str, np.ndarray], indices: np.ndarray, batch_size: int,
    device: str, *, shuffle: bool = True, seed: int = 42,
) -> Iterator[Dict[str, torch.Tensor]]:
    """按索引产出张量批次（每 epoch 使用固定种子打乱，保证可复现）。"""
    rng = np.random.default_rng(int(seed))
    order = np.array(indices, copy=True)
    if shuffle:
        rng.shuffle(order)
    for start in range(0, len(order), max(1, int(batch_size))):
        chunk = order[start:start + int(batch_size)]
        if len(chunk) == 0:
            continue
        yield {
            "state": torch.as_tensor(batch["states"][chunk], dtype=torch.float32, device=device),
            "actions": torch.as_tensor(batch["actions"][chunk], dtype=torch.float32, device=device),
            "mask": torch.as_tensor(batch["mask"][chunk], dtype=torch.float32, device=device),
            "labels": torch.as_tensor(batch["labels"][chunk], dtype=torch.long, device=device),
            "returns": torch.as_tensor(batch["returns"][chunk], dtype=torch.float32, device=device),
            "weights": torch.as_tensor(
                batch.get("weights", np.ones(len(batch["labels"]), dtype=np.float32))[chunk],
                dtype=torch.float32, device=device),
        }
