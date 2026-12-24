"""W6.1 自博弈训练门槛：白名单控制、样本计数、均匀猜测基线。"""
import json
from pathlib import Path

import numpy as np

from backend.solver_v2.rsi.selfplay_loop import write_train_niches
from scripts import rsi_gpu_learner as learner


def _shard(path: Path, n: int = 5, k: int = 4, dim: int = 74) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    states = np.zeros((n, dim), dtype=np.float32)
    actions = np.zeros((n, k, 16), dtype=np.float32)
    mask = np.ones((n, k), dtype=np.float32)
    labels = np.zeros((n,), dtype=np.int64)
    returns = np.zeros((n,), dtype=np.float32)
    ub = np.full((n,), 90.0, dtype=np.float32)
    np.savez(path, states=states, actions=actions, mask=mask, labels=labels,
             returns=returns, ub_util_pct=ub)


def test_write_train_niches_and_reader(tmp_path: Path):
    write_train_niches(tmp_path, [])
    payload = json.loads((tmp_path / "selfplay_train_niches.json").read_text(encoding="utf-8"))
    assert payload["niches"] == []
    assert learner._read_train_niches(tmp_path) == []
    write_train_niches(tmp_path, ["fragile_top_cap", "multistop_lifo"])
    assert learner._read_train_niches(tmp_path) == ["fragile_top_cap", "multistop_lifo"]


def test_shard_and_sample_counts_respect_whitelist(tmp_path: Path):
    sp = tmp_path / "selfplay"
    _shard(sp / "gen_1" / "fragile_top_cap" / "a.npz", n=7)
    _shard(sp / "gen_1" / "general_standard" / "b.npz", n=3)
    assert learner._count_shards(sp) == 2
    assert learner._count_shards(sp, ["fragile_top_cap"]) == 1
    assert learner._count_samples(sp) == 10
    assert learner._count_samples(sp, ["fragile_top_cap"]) == 7


def test_uniform_baseline_gate():
    state = {"best": {"policy_acc": 0.30, "value_mae": 1.0}}
    uniform = 0.10  # 均匀猜测 0.10 → 门槛 0.20
    assert learner._improved(state, 0.19, 1.0, uniform_baseline=uniform) is False
    assert learner._improved(state, 0.25, 1.0, uniform_baseline=uniform) is False  # 未超过 best 0.30
    assert learner._improved(state, 0.31, 1.0, uniform_baseline=uniform) is True
    assert learner._improved(state, 0.35, 1.0, uniform_baseline=None) is True


def test_avg_candidates_from_mask(tmp_path: Path):
    sp = tmp_path / "selfplay"
    _shard(sp / "gen_1" / "general_standard" / "a.npz", n=4, k=6)
    avg = learner._avg_candidates(sp)
    assert abs(avg - 6.0) < 1e-9
