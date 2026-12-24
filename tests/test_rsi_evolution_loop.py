"""RSI 6大场景分类、对抗出题、脱敏收集、内层调参、外层代码进化与 RSISolverFacade 单柜求解测试。"""
from pathlib import Path

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.router import ManifestFeatures
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.curriculum import capture_online_hard_case, mine_adversarial_cases
from backend.solver_v2.rsi.evolver import CodeEvolver
from backend.solver_v2.rsi.facade import RSISolverFacade, solve_rsi_plan
from backend.solver_v2.rsi.genome import NICHES, classify_manifest_niche
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.tuner import HyperParamTuner
from bench.generators.standard_gen import generate_case


def test_six_niche_classifier_routes_correctly():
    """场景判定用「主导占比」门槛：特征占主导才归入对应特种场景。

    门槛值见 genome.NICHE_THRESHOLDS；旧口径（top_cap 0.10 等）会让 47% 的
    真实货单都落进 fragile_top_cap，已废弃。
    """
    assert classify_manifest_niche(ManifestFeatures(3, 50, 0.8, 0.0, 0.0, True, False, False)) == "multistop_lifo"
    assert classify_manifest_niche(ManifestFeatures(4, 90, 0.8, 0.25, 0.0, False, True, False)) == "door_thin_seal"
    # 未达主导门槛 → 不算易碎压底
    assert classify_manifest_niche(ManifestFeatures(4, 90, 0.8, 0.0, 0.25, False, False, False)) == "general_standard"
    # A2 新门槛：top_cap / floor_only 需达到 0.50 才归入 fragile
    assert classify_manifest_niche(ManifestFeatures(4, 90, 0.8, 0.0, 0.50, False, False, False)) == "fragile_top_cap"
    assert classify_manifest_niche(
        ManifestFeatures(4, 90, 0.8, 0.0, 0.0, False, False, False, 0.50)) == "fragile_top_cap"
    assert classify_manifest_niche(ManifestFeatures(4, 90, 0.8, 0.45, 0.0, False, False, False)) == "dense_thin_panel"
    assert classify_manifest_niche(ManifestFeatures(20, 90, 0.8, 0.1, 0.0, False, False, False)) == "high_hetero_mixed"
    assert classify_manifest_niche(ManifestFeatures(3, 90, 0.8, 0.05, 0.0, False, False, False)) == "general_standard"
    for n in NICHES:
        assert isinstance(n, str)


def test_mine_anonymize_propose_tune_and_submit(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("RSI_DEV_SELECT_LIMIT", "4")
    monkeypatch.setenv("RSI_DEV_CONFIRM_LIMIT", "4")
    monkeypatch.setenv("RSI_VAL_LIMIT", "2")
    monkeypatch.setenv("RSI_FROZEN_LIMIT", "2")
    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)

    # 1. 对抗找茬出题
    mine_res = mine_adversarial_cases(arch, reg, ledger, count=3, seed=99, max_steps=6000)
    assert mine_res["evaluated"] == 3

    # 2. 实战难单脱敏收集（确保品名被剥离）
    case = generate_case("br_low", 77, container_type="20GP")
    c_spec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    cid = capture_online_hard_case(c_spec, skus, achieved_util_pct=60.0, rigid_pct=90.0, ledger=ledger)
    assert cid is not None
    hards = ledger.list_hard_cases(limit=5)
    online_items = [h for h in hards if h["case_id"] == cid]
    assert online_items
    names = [m["name"] for m in online_items[0]["case_data"]["manifest"]]
    assert all(n.startswith("ANON_ITEM_") for n in names)

    # 3. 内层超参数调优（1 轮验证流程与账本留痕）
    tuner = HyperParamTuner(arch, reg, ledger)
    tune_res = tuner.tune_niche("general_standard", iterations=1, seed=7, max_steps=6000)
    assert tune_res["trials"] == 1
    assert len(ledger.list_generations(limit=5)) >= 1

    # 4. 外层代码进化 propose + submit（验证无效代码被安全拦截而非破坏线上）
    evolver = CodeEvolver(arch, reg, ledger)
    bundle = evolver.propose("general_standard", "scorer")
    assert "evolved_score_state" in bundle["prompt"]
    # 故意提交一个与父代等价但不涨分的代码，确认不会错误晋升
    same_code = (
        "from backend.solver_v2.engine.objective import score_state\n"
        "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
        "    return score_state(container, placements, remaining_counts, sku_map, ems_set, weights)\n"
    )
    sub_res = evolver.evaluate_and_submit("general_standard", "scorer", same_code, max_steps=4000)
    # 这段代码调用的是引擎原生目标函数，是否优于父代**取决于当前题池**（dev 已从 4 题扩到 40 题），
    # 不能把裁决结果写死。这里只校验管道跑通且账本留痕；门禁判定正确性由 test_rsi_gates_unified 覆盖。
    assert isinstance(sub_res["promoted"], bool)
    if not sub_res["promoted"]:
        assert sub_res["reject_reason"], "未晋升必须给出原因"
    assert ledger.list_generations(limit=5), "本轮尝试必须写入账本"
    ledger.close()


def test_rsi_facade_solves_valid_and_matches_solver_solution(tmp_path: Path):
    ledger = RSILedger(tmp_path / "ledger.db")
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    case = generate_case("industrial_mixed", 303, container_type="40HQ")
    c_spec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    plan = solve_rsi_plan(
        c_spec, skus, budget_s=2.0, seed=42,
        options={"record_hard_cases": False}, archive=arch,
    )
    assert plan.score.is_valid
    assert plan.score.hard_violation_count == 0

    facade = RSISolverFacade(c_spec, legacy_guard=False, archive=arch)
    sol = facade.solve(skus, time_budget=2.0, seed=42, options={"record_hard_cases": False})
    assert sol.validation_result.is_valid
    assert sol.placed_count > 0
    assert sol.volume_utilization_pct > 0.0
    ledger.close()


def test_gp_baseline_uses_same_case_subset_as_candidates(tmp_path: Path, monkeypatch):
    """回归 2026-12-13：GP 基线读存档 40 题 fitness、候选取沙盒 12 题，
    标量化里 rigid 权重比 gap 高 100 倍，两者不可比 → 每个种群都 degenerate、
    代码进化 8 小时零提交。基线必须在同一批 dev 题上现测。
    """
    from backend.solver_v2.rsi import gp_evolver as gp_mod
    from backend.solver_v2.rsi.gates import SANDBOX_DEV_LIMIT

    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    gp = gp_mod.GPEvolver(arch, reg, ledger, data_dir=tmp_path, workers=1)

    seen = {}

    def fake_gate_cases(niche, led=None):
        cases = [{"case_id": f"c{i}"} for i in range(40)]
        return {"dev": cases, "val": cases[:3], "frozen_v2": cases[:6]}

    monkeypatch.setattr(gp_mod, "gate_cases", fake_gate_cases, raising=False)

    import backend.solver_v2.rsi.gates as gates_mod
    monkeypatch.setattr(gates_mod, "gate_cases", fake_gate_cases)

    class _FakeEval:
        def __init__(self, **kw): pass
        def evaluate_suite(self, genome, cases, max_steps=None):
            from backend.solver_v2.rsi.constitution import FitnessScore
            seen["cases"] = len(cases)
            return [], FitnessScore(len(cases), len(cases), 0, 0, 0, 90.0, 60.0, 55.0, 10.0, 10.0, 0.0)
        def __enter__(self): return self
        def __exit__(self, *a): return False

    # _fresh_baseline 在函数内部 import ParallelEvaluator，必须打在源模块上
    import backend.solver_v2.rsi.parallel_eval as pe_mod
    monkeypatch.setattr(pe_mod, "ParallelEvaluator", _FakeEval)
    genome = arch.get_genome_for_niche("general_standard")
    import random
    baseline = gp._fresh_baseline("general_standard", genome, "scorer", random.Random(1), 1000, 60.0)
    assert seen["cases"] == SANDBOX_DEV_LIMIT, f"基线用了 {seen['cases']} 题，应与沙盒候选一致"
    assert baseline["case_count"] == SANDBOX_DEV_LIMIT
    ledger.close()
