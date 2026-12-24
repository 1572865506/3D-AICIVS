"""P2 数值对齐：PyTorch 前向与生产端纯 NumPy 推理输出误差 < 1e-5（无 torch 自动跳过）。"""
import json
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from backend.solver_v2.rsi.features_v2 import (  # noqa: E402
    ACTION_DIM,
    STATE_DIM,
    STATE_DIM_V4,
)
from backend.solver_v2.rsi.nn_infer import PVNetPolicyValue  # noqa: E402
from training.rsi_torch.export import _extract, export_checkpoint  # noqa: E402
from training.rsi_torch.model import PolicyValueNet  # noqa: E402


def _run_parity(state_dim: int, hidden: int, value_hidden: int, model_type: str) -> float:
    torch.manual_seed(11)
    model = PolicyValueNet(hidden=hidden, value_hidden=value_hidden, state_dim=state_dim).double()
    rng = np.random.default_rng(3)
    model.set_normalization(
        rng.random(state_dim), 0.2 + rng.random(state_dim),
        rng.random(ACTION_DIM), 0.2 + rng.random(ACTION_DIM),
    )
    states = rng.random((4, state_dim))
    actions = rng.random((4, 5, ACTION_DIM))
    mask = np.ones((4, 5))
    with torch.no_grad():
        logits_t, value_t = model(
            torch.as_tensor(states), torch.as_tensor(actions), torch.as_tensor(mask)
        )
    meta = {"model_type": model_type, "state_dim": state_dim, "hidden": hidden,
            "value_hidden": value_hidden, "conv_out": 8, "conv_kernel": 3,
            "grid_x": 12, "grid_y": 4}
    net = PVNetPolicyValue(
        {k: np.asarray(v, dtype=np.float64) for k, v in _extract(model).items()}, meta)
    worst = 0.0
    for i in range(states.shape[0]):
        logits_n = np.asarray(net.logits(states[i], actions[i]))
        worst = max(worst, float(np.max(np.abs(logits_n - logits_t[i].numpy()))))
        worst = max(worst, abs(net.value(states[i]) - float(value_t[i])))
    return worst


def test_numpy_inference_matches_torch():
    """pv_net_v3（68 维 / hidden=32）向后兼容口径。"""
    assert _run_parity(STATE_DIM, 32, 16, "pv_net_v3") < 1e-5


def test_numpy_inference_matches_torch_v4():
    """pv_net_v4（74 维 = 68 + Niche One-Hot / hidden=64 / value_hidden=32）。"""
    assert _run_parity(STATE_DIM_V4, 64, 32, "pv_net_v4") < 1e-5


def test_export_roundtrip_v4(tmp_path: Path):
    """训练检查点 → 导出 npz/json → 生产端 NumPy 加载，数值一致且元数据完整。"""
    torch.manual_seed(5)
    model = PolicyValueNet(hidden=64, value_hidden=32, state_dim=STATE_DIM_V4).double()
    rng = np.random.default_rng(7)
    model.set_normalization(rng.random(STATE_DIM_V4), 0.2 + rng.random(STATE_DIM_V4),
                            rng.random(ACTION_DIM), 0.2 + rng.random(ACTION_DIM))
    ckpt = tmp_path / "pv_net_v4_last.pt"
    torch.save({
        "state_dict": model.state_dict(),
        "arch": {"state_dim": STATE_DIM_V4, "hidden": 64, "value_hidden": 32},
        "model_type": "pv_net_v4", "history": [], "shards": [],
    }, ckpt)
    report = export_checkpoint(ckpt, tmp_path / "models")
    meta = json.loads((tmp_path / "models" / f"{report['model_id']}.json").read_text(encoding="utf-8"))
    assert meta["model_type"] == "pv_net_v4"
    assert meta["state_dim"] == STATE_DIM_V4 and meta["hidden"] == 64
    net = PVNetPolicyValue.from_npz(
        tmp_path / "models" / f"{report['model_id']}.npz",
        meta=meta, expected_sha256=meta["npz_sha256"],
    )
    state = rng.random(STATE_DIM_V4)
    ref = PVNetPolicyValue(
        {k: np.asarray(v, dtype=np.float64) for k, v in _extract(model).items()}, meta)
    assert abs(net.value(state) - ref.value(state)) < 1e-5


def test_dataset_filters_mixed_state_dims(tmp_path):
    """v3(68) 历史分片与 v4(74) 新分片混存时必须按目标维度过滤，不可混训崩溃。"""
    from backend.solver_v2.rsi.features_v2 import STATE_DIM, STATE_DIM_V4
    from training.rsi_torch.dataset import load_shards

    rng = np.random.default_rng(0)

    def _write(name, dim, n):
        path = tmp_path / name
        np.savez_compressed(
            path,
            states=rng.random((n, dim), dtype=np.float32),
            actions=rng.random((n, 1, ACTION_DIM), dtype=np.float32),
            mask=np.ones((n, 1), dtype=np.float32),
            labels=np.zeros(n, dtype=np.int64),
            returns=np.full(n, 60.0, dtype=np.float32),
            ub_util_pct=np.full(n, 80.0, dtype=np.float32),
        )
        return path

    old = _write("old.npz", STATE_DIM, 3)
    new = _write("new.npz", STATE_DIM_V4, 5)
    batch = load_shards([old, new], state_dim=STATE_DIM_V4)
    assert batch["states"].shape[1] == STATE_DIM_V4
    assert len(batch["labels"]) == 5 and batch["skipped_shards"] == 1
    auto = load_shards([old, new])
    assert auto["states"].shape[1] == STATE_DIM_V4
    assert auto["skipped_shards"] == 1
