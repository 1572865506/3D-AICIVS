"""W5.2 全局冠军路由：模式切换、≤3 覆盖项、facade 元数据。"""
import json
from pathlib import Path

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.facade import solve_rsi_plan
from backend.solver_v2.rsi.genome import build_seed_genomes
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.routing import resolve_genome

CASE = {
    "case_id": "tiny_route", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [{"sku": "A", "name": "A",
                  "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
                  "weightKg": 12.0, "quantity": 4, "isElastic": False, "requirement": ""}],
}


def _archive(tmp_path: Path) -> MAPElitesArchive:
    ledger = RSILedger(tmp_path / "ledger.db")
    return MAPElitesArchive(data_dir=tmp_path, ledger=ledger)


def test_global_routing_and_override_limit(tmp_path: Path, monkeypatch):
    archive = _archive(tmp_path)
    seed = build_seed_genomes()["general_standard"]
    state = json.loads(json.dumps(archive.get_active_state()))
    state["global_champion"] = seed.to_dict()
    archive.write_state_snapshot(state, "snap_global_test", "test")
    (tmp_path / "routing_overrides.json").write_text(json.dumps({
        "groups": {"standard_mixed": {"beam_widths": [1, 2, 3, 5],
                                       "rollout_max_steps": 250, "lns_iters": 12,
                                       "not_allowed": 1}}
    }), encoding="utf-8")
    routed = resolve_genome(archive, "high_hetero_mixed", data_dir=tmp_path)
    assert routed.genome_id == seed.genome_id
    assert routed.search.beam_widths == (1, 2, 3, 5)
    assert routed.search.rollout_max_steps == 250
    assert routed.search.lns_iters == 12
    assert routed.search.beam_depth == seed.search.beam_depth  # 非白名单键不覆盖
    experts = resolve_genome(archive, "door_thin_seal", mode="experts", data_dir=tmp_path)
    assert experts.genome_id != seed.genome_id


def test_facade_metadata_uses_global(tmp_path: Path):
    archive = _archive(tmp_path)
    seed = build_seed_genomes()["general_standard"]
    state = json.loads(json.dumps(archive.get_active_state()))
    state["global_champion"] = seed.to_dict()
    archive.write_state_snapshot(state, "snap_global_test", "test")
    container = InputAdapter.parse_container(CASE["container"])
    skus = InputAdapter.parse_cargo_list(CASE["manifest"])
    plan = solve_rsi_plan(container, skus, budget_s=0.8, seed=42, archive=archive,
                          options={"record_hard_cases": False})
    assert plan.metadata["routing_mode"] == "global"
    assert plan.metadata["genome_id"] == seed.genome_id
    assert plan.metadata["routed_group"] == "standard_mixed"
    assert plan.score.is_valid


def test_promote_elite_preserves_global_champion(tmp_path: Path):
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.constitution import FitnessScore
    from backend.solver_v2.rsi.ledger import RSILedger

    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    gc = archive.get_genome_for_niche("high_hetero_mixed")
    state = json.loads((tmp_path / "active_champion.json").read_text(encoding="utf-8"))
    state["global_champion"] = gc.to_dict()
    archive.write_state_snapshot(state, "snap_with_gc", "set global_champion")

    cand = archive.get_genome_for_niche("dense_thin_panel")
    archive.promote_elite(
        "dense_thin_panel", cand,
        FitnessScore(2, 2, 0, 0, 0, 100.0, 88.0, 85.0, 2.0, 2.0, 0.0),
        mutation_type="tune_cmaes", diff_summary="promote dense_thin_panel",
    )
    after = json.loads((tmp_path / "active_champion.json").read_text(encoding="utf-8"))
    assert after.get("global_champion") == gc.to_dict(), "promote_elite 不得抹掉 global_champion"
    ledger.close()


def test_best_elite_rejects_unhealthy_cross_suite_high_score(tmp_path: Path):
    """_best_elite 严禁跨不同考卷硬比分数，必须优先选健康通用候选。"""
    from dataclasses import replace
    from backend.solver_v2.rsi.constitution import FitnessScore
    from backend.solver_v2.rsi.genome import SearchHyperParams

    archive = _archive(tmp_path)
    seeds = build_seed_genomes()
    unhealthy = replace(
        seeds["high_hetero_mixed"],
        genome_id="biased_high_het",
        search=SearchHyperParams(enable_composite=False, enable_floor_first=False, lns_iters=2),
    )
    healthy = seeds["fragile_top_cap"]  # enable_composite=True, enable_floor_first=True, lns_iters=9, penalty=28
    state = json.loads(json.dumps(archive.get_active_state()))
    state.pop("global_champion", None)
    for k in list(state["elites"].keys()):
        state["elites"][k]["genome"] = unhealthy.to_dict()
        state["elites"][k]["fitness"] = FitnessScore(
            2, 2, 0, 0, 0, 100.0, 95.0, 95.0, 1.0, 1.0, 0.0
        ).to_dict()
    state["elites"]["fragile_top_cap"]["genome"] = healthy.to_dict()
    state["elites"]["fragile_top_cap"]["fitness"] = FitnessScore(
        2, 2, 0, 0, 0, 100.0, 52.0, 50.0, 5.0, 1.0, 0.0
    ).to_dict()
    archive.write_state_snapshot(state, "snap_no_global", "test fallback")

    resolved = resolve_genome(archive, "general_standard", data_dir=tmp_path)
    assert resolved.genome_id == healthy.genome_id
    assert resolved.search.enable_composite is True
    assert resolved.search.enable_floor_first is True
    assert resolved.search.lns_iters >= 8
    assert resolved.weights.top_cap_floor_penalty >= 16.0


def test_set_global_champion_unified_suite(tmp_path: Path):
    """验证 scripts/rsi_set_global_champion.py 基于统一考卷选拔健康全局冠军并生成快照。"""
    from scripts.rsi_set_global_champion import set_global

    suite_path = tmp_path / "mini_unified.json"
    suite_path.write_text(json.dumps({"cases": [CASE]}), encoding="utf-8")
    res = set_global(
        tmp_path,
        suite=str(suite_path),
        per_niche=0,
        max_steps=1200,
        budget_s=1.0,
        workers=1,
        dry_run=False,
    )
    assert res["snapshot_id"] and res["snapshot_id"].startswith("snap_global_")
    assert len(res["leaderboard"]) >= 1
    active = json.loads((tmp_path / "active_champion.json").read_text(encoding="utf-8"))
    gc = active["global_champion"]
    assert gc["search"]["enable_composite"] is True
    assert gc["search"]["enable_floor_first"] is True
    assert gc["search"]["lns_iters"] >= 8
    assert gc["weights"]["top_cap_floor_penalty"] >= 16.0
