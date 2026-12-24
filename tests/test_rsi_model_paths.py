"""W1.1 数据卫生：模型相对路径解析、加载失败可见化、元数据迁移与 facede 诊断。"""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.rsi import nn_infer
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.facade import solve_rsi_plan
from backend.solver_v2.rsi.features_v2 import ACTION_DIM, STATE_DIM_V4
from backend.solver_v2.rsi.genome import OperatorBindings, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.case_synth import synthesize_niche_case


def _write_model(data_dir: Path, model_id: str = "m1", *, npz_file=True,
                 abs_broken: bool = False) -> str:
    models = data_dir / "models"
    models.mkdir(parents=True, exist_ok=True)
    npz = nn_infer.dump_weights(
        models / f"{model_id}.npz",
        nn_infer.random_weights(3, state_dim=STATE_DIM_V4, hidden=64, value_hidden=32),
    )
    meta = {
        "model_type": "pv_net_v4", "model_id": model_id, "feature_version": 3,
        "state_dim": STATE_DIM_V4, "action_dim": ACTION_DIM, "hidden": 64, "value_hidden": 32,
        "conv_out": 8, "conv_kernel": 3, "grid_x": 12, "grid_y": 4,
        "npz_path": ("/nonexistent/lab/path/" if abs_broken else str(models) + "/") + f"{model_id}.npz",
        "npz_sha256": nn_infer.sha256_file(npz),
        "created_at": "2026-12-12T00:00:00Z",
    }
    if npz_file:
        meta["npz_file"] = f"{model_id}.npz"
    (models / f"{model_id}.json").write_text(json.dumps(meta), encoding="utf-8")
    return model_id


def _archive_with_policy(tmp_path: Path, policy_id: str) -> MAPElitesArchive:
    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    state = json.loads(json.dumps(archive.get_active_state()))
    for niche, elite in state["elites"].items():
        genome = SolverGenome.from_dict(elite["genome"])
        ops = OperatorBindings(**{**genome.operators.__dict__, "policy_id": policy_id})
        elite["genome"] = replace(genome, operators=ops).to_dict()
    archive.write_state_snapshot(state, "snap_test", "policy path test")
    return archive


def test_resolve_npz_relative_to_models_and_missing(tmp_path: Path):
    model_id = _write_model(tmp_path, abs_broken=True)
    meta = json.loads((tmp_path / "models" / f"{model_id}.json").read_text(encoding="utf-8"))
    net = nn_infer.load_pv_net_from_meta(meta, data_dir=tmp_path)
    assert net.state_dim == STATE_DIM_V4
    # npz 缺失 + 绝对路径不存在 → 明确报错
    (tmp_path / "models" / f"{model_id}.npz").unlink()
    with pytest.raises(FileNotFoundError):
        nn_infer.load_pv_net_from_meta(meta, data_dir=tmp_path)


def test_facade_reports_policy_load_failure_and_succeeds(tmp_path: Path):
    case = synthesize_niche_case("general_standard", 7000)
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    archive = _archive_with_policy(tmp_path, "missing_model")
    plan = solve_rsi_plan(container, skus, budget_s=0.6, seed=42,
                          options={"record_hard_cases": False}, archive=archive,
                          registry=OperatorRegistry(data_dir=tmp_path))
    meta = plan.metadata
    assert meta["policy_loaded"] is False
    assert meta["policy_error"] and "MODEL_NOT_FOUND" in meta["policy_error"]
    assert plan.score.is_valid

    model_id = _write_model(tmp_path)
    archive2 = _archive_with_policy(tmp_path, model_id)
    plan2 = solve_rsi_plan(container, skus, budget_s=0.6, seed=42,
                           options={"record_hard_cases": False}, archive=archive2,
                           registry=OperatorRegistry(data_dir=tmp_path))
    assert plan2.metadata["policy_loaded"] is True
    assert plan2.metadata["policy_error"] is None
    assert plan2.score.is_valid


def test_fix_model_paths_migration_is_idempotent(tmp_path: Path):
    from scripts.rsi_fix_model_paths import migrate

    model_id = _write_model(tmp_path, npz_file=False)
    stats = migrate(tmp_path)
    assert stats["patched"] == 1
    meta = json.loads((tmp_path / "models" / f"{model_id}.json").read_text(encoding="utf-8"))
    assert meta["npz_file"] == f"{model_id}.npz"
    stats2 = migrate(tmp_path)
    assert stats2["patched"] == 0 and stats2["already"] == 1
