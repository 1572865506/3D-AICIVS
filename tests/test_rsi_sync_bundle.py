"""P3b 双机签名 Bundle：导出/验签/篡改拒绝/指纹不一致降级/门禁复跑导入测试。"""
import json
from pathlib import Path

import pytest

from backend.solver_v2.rsi import bundle_import as bi
from backend.solver_v2.rsi import sync_bundle as sb
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.bundle_import import import_bundle
from backend.solver_v2.rsi.constitution import FitnessScore
from backend.solver_v2.rsi.genome import NICHES, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.sync_bundle import export_bundle, verify_bundle

KEY = "unit-test-hmac-key-0123456789abcdef"
TINY = {
    "case_id": "tiny_sync", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [
        {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
         "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
        {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
         "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
    ],
}


def _ctx(root: Path):
    ledger = RSILedger(root / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=root)
    archive = MAPElitesArchive(data_dir=root, ledger=ledger)
    return archive, registry, ledger


def _prepare_source(tmp_path: Path) -> Path:
    src = tmp_path / "pc"
    src.mkdir()
    archive, _, ledger = _ctx(src)
    genome = archive.get_genome_for_niche("general_standard")
    cand = SolverGenome(
        genome_id="pc_import_test_g1", niche="general_standard", generation=1,
        parent_id=genome.genome_id, weights=genome.weights, search=genome.search,
        operators=genome.operators, notes="跨机测试（行为与本地一致）",
    )
    archive.promote_elite(
        "general_standard", cand,
        FitnessScore(2, 2, 0, 0, 0, 100.0, 12.0, 12.0, 44.0, 44.0, 0.0),
        mutation_type="tune", diff_summary="跨机测试晋升",
    )
    ledger.record_generation({"gen_uid": "pc_gen_1", "niche": "general_standard",
                              "candidate_genome_id": "pc_import_test_g1", "promoted": False})
    out = src / "bundles"
    out.mkdir()
    return export_bundle(src, out, key=KEY, notes="unit-test", ledger=ledger)


def _patch_tiny_cases(monkeypatch, *, promoted: bool = True):
    from backend.solver_v2.rsi.gates import GateResult

    monkeypatch.setattr(
        bi, "gate_cases_v3",
        lambda niche, ledger=None: {
            "dev_select": [TINY], "dev_confirm": [TINY], "val_v3": [TINY], "frozen_v3": [TINY],
        },
    )
    if promoted:
        monkeypatch.setattr(
            bi, "gate_decision_v2",
            lambda cand, base: GateResult(True, "PROMOTED", dev_gain="GAP_CI"),
        )


def test_export_and_verify_roundtrip(tmp_path: Path):
    bundle = _prepare_source(tmp_path)
    assert (bundle / "manifest.json").exists() and (bundle / "snapshot.json").exists()
    report = verify_bundle(bundle, key=KEY)
    assert report["signature_ok"] and report["files_ok"]
    assert report["constitution_match"] and report["engine_match"]
    assert (bundle / "ledger" / "generations.jsonl").read_text(encoding="utf-8").strip()


def test_tampered_file_is_rejected(tmp_path: Path):
    bundle = _prepare_source(tmp_path)
    snapshot = bundle / "snapshot.json"
    snapshot.write_text(snapshot.read_text(encoding="utf-8") + " ", encoding="utf-8")
    report = verify_bundle(bundle, key=KEY)
    assert report["files_ok"] is False
    assert any(e.startswith("TAMPERED_FILE") for e in report["errors"])

    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY)
    assert res["imported"] is False and res["reason"] == "SIGNATURE_OR_FILES_INVALID"


def test_wrong_key_is_rejected(tmp_path: Path):
    bundle = _prepare_source(tmp_path)
    report = verify_bundle(bundle, key="another-wrong-key-0123456789")
    assert report["signature_ok"] is False
    assert "SIGNATURE_INVALID" in report["errors"]


def test_engine_mismatch_only_stages(tmp_path: Path, monkeypatch):
    bundle = _prepare_source(tmp_path)
    monkeypatch.setattr(sb, "engine_fingerprint", lambda: {"construct.py": "deadbeef"})
    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY)
    assert res["imported"] is False and res["reason"] == "ENGINE_FINGERPRINT_MISMATCH"
    assert Path(res["staged_path"]).exists()
    assert archive.get_genome_for_niche("general_standard").generation == 0


def test_constitution_mismatch_is_rejected(tmp_path: Path, monkeypatch):
    bundle = _prepare_source(tmp_path)
    original = sb.constitution_fingerprints
    monkeypatch.setattr(sb, "constitution_fingerprints", lambda: {**original(), "extra.py": "1"})
    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY)
    assert res["imported"] is False and res["reason"] == "CONSTITUTION_MISMATCH"


def test_import_runs_local_gates_and_merges_snapshot(tmp_path: Path, monkeypatch):
    bundle = _prepare_source(tmp_path)
    _patch_tiny_cases(monkeypatch)
    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(
        bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY,
        activate=True, max_steps=2000, workers=2,
        gate_limits=(("dev_select", 1), ("dev_confirm", 1), ("val_v3", 1), ("frozen_v3", 1)),
    )
    assert res["imported"] is True, res
    assert res["gates"]["general_standard"]["passed"] is True
    assert res["activated"] is True and res["snapshot_id"]
    state = json.loads((target / "active_champion.json").read_text(encoding="utf-8"))
    assert state["active_snapshot_id"] == res["snapshot_id"]
    assert state["elites"]["general_standard"]["genome"]["notes"] == "跨机测试（行为与本地一致）"
    assert res["ledger_increments"]["generations"] >= 1
    # 快照不得覆盖本地历史
    assert (archive.snapshots_dir / f"{res['snapshot_id']}.json").exists()
    assert len(list(archive.snapshots_dir.glob("snap_gen0_seed.json"))) == 1


def test_import_without_gate_still_respects_signature(tmp_path: Path, monkeypatch):
    bundle = _prepare_source(tmp_path)
    _patch_tiny_cases(monkeypatch)
    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(
        bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger,
        key=KEY, activate=False, run_gates=False,
    )
    assert res["imported"] is True and res["activated"] is False
    state = json.loads((target / "active_champion.json").read_text(encoding="utf-8"))
    assert state["active_snapshot_id"] == "snap_gen0_seed"


def test_import_respects_promotion_freeze(tmp_path: Path, monkeypatch):
    bundle = _prepare_source(tmp_path)
    _patch_tiny_cases(monkeypatch)
    monkeypatch.setenv("RSI_PROMOTION_FREEZE", "1")
    target = tmp_path / "mac"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(
        bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY,
        activate=True, max_steps=2000, workers=2,
        gate_limits=(("dev_select", 1), ("dev_confirm", 1), ("val_v3", 1), ("frozen_v3", 1)),
    )
    assert res["imported"] is True
    assert res["activated"] is False
    assert res.get("freeze_blocked") is True
    state = json.loads((target / "active_champion.json").read_text(encoding="utf-8"))
    assert state["active_snapshot_id"] == "snap_gen0_seed"


def test_import_transfers_global_champion(tmp_path: Path, monkeypatch):
    src = tmp_path / "pc_gc"
    src.mkdir()
    s_arch, _, s_ledger = _ctx(src)
    gc = s_arch.get_genome_for_niche("high_hetero_mixed")
    s_state = json.loads((src / "active_champion.json").read_text(encoding="utf-8"))
    s_state["global_champion"] = gc.to_dict()
    s_arch.write_state_snapshot(s_state, "snap_gc_src", "set gc")
    out = src / "bundles"
    out.mkdir()
    bundle = export_bundle(src, out, key=KEY, notes="gc-test", ledger=s_ledger)

    _patch_tiny_cases(monkeypatch)
    target = tmp_path / "mac_gc"
    target.mkdir()
    archive, registry, ledger = _ctx(target)
    res = import_bundle(
        bundle, data_dir=target, registry=registry, archive=archive, ledger=ledger, key=KEY,
        activate=True, max_steps=2000, workers=2,
        gate_limits=(("dev_select", 1), ("dev_confirm", 1), ("val_v3", 1), ("frozen_v3", 1)),
    )
    assert res["imported"] is True and res.get("global_champion_imported") is True
    state = json.loads((target / "active_champion.json").read_text(encoding="utf-8"))
    assert state.get("global_champion") == gc.to_dict()


def _write_pv_model(data_dir: Path, model_id: str, *, abs_prefix: str = "/lab/pc/old_path/") -> None:
    from backend.solver_v2.rsi import nn_infer
    from backend.solver_v2.rsi.features_v2 import ACTION_DIM, STATE_DIM_V4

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
        "npz_path": f"{abs_prefix}{model_id}.npz",
        "npz_sha256": nn_infer.sha256_file(npz),
    }
    (models / f"{model_id}.json").write_text(json.dumps(meta), encoding="utf-8")


def _prepare_release_source(tmp_path: Path) -> Path:
    from dataclasses import replace
    from backend.solver_v2.rsi.genome import OperatorBindings

    src = tmp_path / "release_src"
    src.mkdir()
    archive, registry, _ = _ctx(src)
    registry.register_operator_code(
        "lns", "lns_rel_op",
        "def evolved_lns_step(placements, container, sku_map, init_rem, rng, weights):\n"
        "    return None\n",
    )
    _write_pv_model(src, "pv_rel_v1", abs_prefix="/nonexistent/lab/pc/")
    _write_pv_model(src, "pv_unused_old", abs_prefix="/nonexistent/lab/pc/")

    base_gc = archive.get_genome_for_niche("general_standard")
    gc = replace(
        base_gc,
        genome_id="gc_release_v1",
        operators=OperatorBindings(**{**base_gc.operators.__dict__, "lns_op_id": "lns_rel_op", "policy_id": "pv_rel_v1"}),
    )
    state = json.loads((src / "active_champion.json").read_text(encoding="utf-8"))
    state["global_champion"] = gc.to_dict()
    archive.write_state_snapshot(state, "snap_rel_1", "release test")
    (src / "budget_calibration.json").write_text(json.dumps({"prod_equiv_steps": 8000}), encoding="utf-8")
    (src / "routing_overrides.json").write_text(json.dumps({"version": "w5.2", "groups": {}}), encoding="utf-8")
    return src


def test_release_bundle_export_import_and_load_global_champion(tmp_path: Path):
    from backend.solver_v2.api.adapter import InputAdapter
    from backend.solver_v2.rsi.case_synth import synthesize_niche_case
    from backend.solver_v2.rsi.facade import solve_rsi_plan
    from scripts.rsi_sync_bundle import export_release_bundle, import_release_bundle, verify_release_bundle

    src = _prepare_release_source(tmp_path)
    tar_path = export_release_bundle(src, tmp_path / "dist" / "rsi_release.tar.gz", archive=True, notes="p2-2")
    assert tar_path.exists()
    ver = verify_release_bundle(tar_path)
    assert ver["ok"] is True, ver

    dst = tmp_path / "new_machine"
    imp = import_release_bundle(tar_path, dst)
    assert imp["ok"] is True and imp["imported"] is True, imp
    assert imp["has_global_champion"] is True
    assert "policy:pv_rel_v1" in imp["loaded_models"]
    assert "lns:lns_rel_op" in imp["loaded_operators"]
    assert not (dst / "models" / "pv_unused_old.json").exists()
    assert (dst / "budget_calibration.json").exists() and (dst / "routing_overrides.json").exists()

    cleaned_meta = json.loads((dst / "models" / "pv_rel_v1.json").read_text(encoding="utf-8"))
    assert cleaned_meta["npz_path"] == "pv_rel_v1.npz" and cleaned_meta["npz_file"] == "pv_rel_v1.npz"

    case = synthesize_niche_case("general_standard", 7001)
    plan = solve_rsi_plan(
        InputAdapter.parse_container(case["container"]),
        InputAdapter.parse_cargo_list(case["manifest"]),
        budget_s=0.6, seed=42, options={"record_hard_cases": False},
        archive=MAPElitesArchive(data_dir=dst, ledger=RSILedger(dst / "rsi_ledger.db")),
        registry=OperatorRegistry(data_dir=dst),
    )
    assert plan.metadata["policy_loaded"] is True
    assert plan.metadata["policy_error"] is None
    assert plan.score.is_valid


def test_release_bundle_dir_mode_and_tamper_rejected(tmp_path: Path):
    from scripts.rsi_sync_bundle import export_release_bundle, import_release_bundle, verify_release_bundle

    src = _prepare_release_source(tmp_path)
    bundle_dir = export_release_bundle(src, tmp_path / "out_dir")
    assert verify_release_bundle(bundle_dir)["ok"] is True
    # verify 不得在 bundle 目录中留下多余文件（幂等可重复校验）
    assert verify_release_bundle(bundle_dir)["ok"] is True

    (bundle_dir / "active_champion.json").write_text("{}", encoding="utf-8")
    dst = tmp_path / "clean_dst"
    res = import_release_bundle(bundle_dir, dst)
    assert res["ok"] is False and res["imported"] is False
    assert any(e.startswith("TAMPERED_FILE") for e in res["errors"])
    assert not (dst / "active_champion.json").exists()


def test_release_bundle_missing_asset_aborts_export(tmp_path: Path):
    from scripts.rsi_sync_bundle import export_release_bundle

    src = _prepare_release_source(tmp_path)
    (src / "models" / "pv_rel_v1.npz").unlink()
    with pytest.raises(FileNotFoundError):
        export_release_bundle(src, tmp_path / "dist")
