"""P2 状态/动作特征、pv_net_v3 NumPy 推理钩子与无 torch 自博弈采样测试。"""
import json
from pathlib import Path

import numpy as np
import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.rsi import nn_infer, selfplay_loop
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome
from backend.solver_v2.rsi.features_v2 import (
    ACTION_DIM, GRID_X, GRID_Y, STATE_DIM, STATE_DIM_V4, extract_action_matrix,
    extract_state_features_v2,
)
from backend.solver_v2.rsi.genome import OperatorBindings, SolverGenome, build_seed_genomes
from backend.solver_v2.rsi.offline_config import OfflineConfig
from backend.solver_v2.rsi.pruner_models import load_pruner_hook_from_dir
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.selfplay import SelfPlaySampler

CASE = {
    "case_id": "tiny_pv", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [
        {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
         "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
        {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
         "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
    ],
}


def _tiny_state():
    container = InputAdapter.parse_container(CASE["container"])
    skus = InputAdapter.parse_cargo_list(CASE["manifest"])
    sku_map = {s.sku_id: s for s in skus}
    state = PlacementState(container, sku_map, {"A": 40, "B": 30})
    return state, sku_map


def _candidate_blocks(state):
    ems = state.ems.candidates(k=1)[0]
    blocks = gen_blocks(
        state.remaining, ems, state.container, state.placements, sku_map=state.sku_map,
        max_blocks=6, used_weight=0.0, rank_mode="volume", enable_composite=True,
        allow_elastic=False, placed_counts=state.placed_counts, strict_tipping=True,
    )
    return ems, list(blocks)


def _write_model(data_dir: Path, model_id: str = "pv_net_v3_test") -> str:
    models = data_dir / "models"
    models.mkdir(parents=True, exist_ok=True)
    npz = nn_infer.dump_weights(models / f"{model_id}.npz", nn_infer.random_weights(7))
    meta = {
        "model_type": "pv_net_v3", "model_id": model_id, "feature_version": 2,
        "state_dim": STATE_DIM, "action_dim": ACTION_DIM, "hidden": 32, "value_hidden": 16,
        "conv_out": 8, "conv_kernel": 3, "grid_x": GRID_X, "grid_y": GRID_Y,
        "npz_path": str(npz), "npz_sha256": nn_infer.sha256_file(npz), "created_at": "2026-01-01T00:00:00Z",
    }
    (models / f"{model_id}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return model_id


def _write_model_v4(data_dir: Path, model_id: str = "pv_net_v4_test") -> str:
    models = data_dir / "models"
    models.mkdir(parents=True, exist_ok=True)
    npz = nn_infer.dump_weights(
        models / f"{model_id}.npz",
        nn_infer.random_weights(9, state_dim=STATE_DIM_V4, hidden=64, value_hidden=32),
    )
    meta = {
        "model_type": "pv_net_v4", "model_id": model_id, "feature_version": 3,
        "state_dim": STATE_DIM_V4, "action_dim": ACTION_DIM, "hidden": 64, "value_hidden": 32,
        "conv_out": 8, "conv_kernel": 3, "grid_x": GRID_X, "grid_y": GRID_Y,
        "npz_path": str(npz), "npz_sha256": nn_infer.sha256_file(npz),
        "created_at": "2026-01-02T00:00:00Z",
    }
    (models / f"{model_id}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return model_id


def test_state_and_action_feature_shapes():
    state, sku_map = _tiny_state()
    features = extract_state_features_v2(state, state.container, sku_map)
    assert len(features) == STATE_DIM == 68
    assert all(0.0 <= v <= 1.0 for v in features)
    ems, blocks = _candidate_blocks(state)
    matrix = extract_action_matrix(state, ems, blocks)
    assert matrix and all(len(row) == ACTION_DIM == 16 for row in matrix)


def test_pv_net_hooks_reorder_blocks_and_bound_value(tmp_path: Path):
    model_id = _write_model(tmp_path)
    net = nn_infer.PVNetPolicyValue.from_npz(
        tmp_path / "models" / f"{model_id}.npz",
        expected_sha256=json.loads((tmp_path / "models" / f"{model_id}.json").read_text())["npz_sha256"],
    )
    state, sku_map = _tiny_state()
    ems, blocks = _candidate_blocks(state)
    policy = net.as_policy_hook(beta=1.0, heuristic_weight=1.0)
    scores = policy(state, ems, blocks)
    assert len(scores) == len(blocks) and all(isinstance(s, float) for s in scores)
    value_hook = net.as_value_hook()
    bonus = value_hook(state, state.container, sku_map)
    assert -4.0 <= bonus <= 4.0
    assert 0.0 <= net.value(extract_state_features_v2(state, state.container, sku_map)) <= 100.0
    assert load_pruner_hook_from_dir(tmp_path, model_id) is not None


def test_pv_net_rejects_tampered_weights(tmp_path: Path):
    model_id = _write_model(tmp_path)
    (tmp_path / "models" / f"{model_id}.npz").write_bytes(b"not-a-real-npz")
    with pytest.raises(Exception):
        nn_infer.PVNetPolicyValue.from_npz(
            tmp_path / "models" / f"{model_id}.npz", expected_sha256="0" * 64
        )


def test_policy_bound_genome_still_hard_valid(tmp_path: Path):
    model_id = _write_model(tmp_path)
    registry = OperatorRegistry(data_dir=tmp_path)
    base = build_seed_genomes()["general_standard"]
    genome = SolverGenome(
        genome_id="policy_bound_test", niche=base.niche, generation=1, parent_id=base.genome_id,
        weights=base.weights, search=base.search,
        operators=OperatorBindings(**{**base.operators.__dict__, "policy_id": model_id}),
        notes="策略先验绑定测试",
    )
    record = evaluate_case_with_genome(CASE, genome, registry, max_steps=2000, budget_s=1.0)
    assert record["is_valid"] is True and record["hard_violations"] == 0


def test_pv_net_v4_hooks_use_niche_one_hot(tmp_path: Path):
    from backend.solver_v2.rsi.features_v2 import extract_state_features_v4

    model_id = _write_model_v4(tmp_path)
    net = nn_infer.PVNetPolicyValue(
        nn_infer.random_weights(9, state_dim=STATE_DIM_V4, hidden=64, value_hidden=32),
        {"model_type": "pv_net_v4", "state_dim": STATE_DIM_V4, "hidden": 64,
         "value_hidden": 32, "conv_out": 8, "conv_kernel": 3, "grid_x": GRID_X,
         "grid_y": GRID_Y},
        niche="general_standard",
    )
    state, sku_map = _tiny_state()
    ems, blocks = _candidate_blocks(state)
    scores = net.as_policy_hook(beta=1.0)(state, ems, blocks)
    assert len(scores) == len(blocks)
    feat = extract_state_features_v4(state, state.container, sku_map, "general_standard")
    assert len(feat) == STATE_DIM_V4 and feat[-STATE_DIM_V4 + STATE_DIM:] == [0.0] * 5 + [1.0]
    assert 0.0 <= net.value(feat) <= 100.0
    assert -4.0 <= net.as_value_hook()(state, state.container, sku_map) <= 4.0
    # 目录加载器必须认识 v4，并可按 niche 绑定 one-hot
    assert nn_infer.load_policy_hook_from_dir(tmp_path, model_id, niche="multistop_lifo") is not None
    assert load_pruner_hook_from_dir(tmp_path, model_id) is not None


def test_selfplay_sampler_writes_shards(tmp_path: Path):
    config = OfflineConfig(workers=1, data_dir=tmp_path, max_steps=300, budget_s=1.0)
    sampler = SelfPlaySampler(config, workers=1)
    genome = build_seed_genomes()["general_standard"]
    res = sampler.sample("general_standard", [CASE], genome, max_steps=300, max_samples=8)
    assert res["cases"] == 1 and res["samples"] >= 1 and res["shards"]
    with np.load(res["shards"][0]) as data:
        assert data["states"].shape[1] == STATE_DIM_V4
        assert data["actions"].shape[2] == ACTION_DIM
        assert data["mask"].shape == data["labels"].shape[:1] + data["mask"].shape[1:]
        assert int(data["labels"][0]) < data["actions"].shape[1]
        assert float(data["ub_util_pct"][0]) > 0.0


def test_selfplay_loop_degrades_without_torch(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(selfplay_loop, "_torch_available", lambda: False)
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.ledger import RSILedger

    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=tmp_path)
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    archive.update_baseline_metrics(
        "general_standard",
        __import__("backend.solver_v2.rsi.constitution", fromlist=["FitnessScore"]).FitnessScore(
            1, 1, 0, 0, 0, 100.0, 16.0, 16.0, 0.0, 0.0, 0.0),
    )
    monkeypatch.setattr(selfplay_loop, "load_cases_for_niche", lambda *a, **k: [CASE])
    res = selfplay_loop.run_selfplay_cycle(
        archive, registry, ledger, niche="general_standard", max_steps=300,
        enable_training=True, workers=1,
    )
    assert res["sampling"]["samples"] >= 1
    assert res["training"]["skipped"] == "TORCH_NOT_INSTALLED"
    assert res["promotion"] is None
