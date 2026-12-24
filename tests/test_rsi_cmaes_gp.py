"""P1 CMA-ES 潜空间搜索 + GP 策略积木 DSL 的可运行性、AST 安全与晋升接线测试。"""
from pathlib import Path
import random

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.cmaes import CMAES, optimize
from backend.solver_v2.rsi.constitution import FitnessScore, verify_operator_ast
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome
from backend.solver_v2.rsi.genome import build_seed_genomes
from backend.solver_v2.rsi.genome_codec import BOUNDS, LATENT_DIM, decode_vector, encode_genome
from backend.solver_v2.rsi.gp_blocks import (
    MAX_DEPTH, build_lns_source, build_scorer_source, random_lns_program, random_tree,
    tree_depth, tree_size,
)
from backend.solver_v2.rsi.gp_evolver import GPEvolver
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.tuner import HyperParamTuner, gate_passed, scalarize_fitness

CASE = {
    "case_id": "tiny_gp", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [
        {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
         "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
        {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
         "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
    ],
}


def test_genome_codec_roundtrip_is_stable():
    genome = build_seed_genomes()["door_thin_seal"]
    vector = encode_genome(genome)
    assert len(vector) == LATENT_DIM and all(0.0 <= v <= 1.0 for v in vector)
    decoded = decode_vector(vector, genome)
    assert decoded.weights == genome.weights
    assert decoded.search.beam_widths == genome.search.beam_widths
    assert decoded.search.primary_ems_strategy == genome.search.primary_ems_strategy
    assert encode_genome(decoded) == vector


def test_cmaes_optimizes_and_serializes():
    def target(x):
        return -sum((xi - 0.2) ** 2 for xi in x)

    history = optimize(target, [0.9] * LATENT_DIM, bounds=BOUNDS, generations=30, seed=3)
    assert history[-1]["global_best"] > -1.0

    dim = 4
    es = CMAES([0.5] * dim, bounds=((0.0,) * dim, (1.0,) * dim), popsize=6, seed=9)
    xs = es.ask()
    es.tell(xs, [-sum((xi - 0.1) ** 2 for xi in x) for x in xs])
    clone = CMAES.from_dict(es.to_dict())
    assert clone.generation == es.generation
    assert (clone.ask() == es.ask()).all()


def test_scalarize_and_gate_ordering():
    weak = FitnessScore(2, 2, 0, 0, 0, 100.0, 80.0, 70.0, 5.0, 5.0, 0.0)
    strong = FitnessScore(2, 2, 0, 0, 0, 100.0, 90.0, 80.0, 1.0, 1.0, 0.0)
    assert strong.sort_key() > weak.sort_key()
    assert scalarize_fitness(strong) > scalarize_fitness(weak)
    assert gate_passed(strong, strong, strong, weak, weak, weak) is True
    assert gate_passed(weak, strong, strong, weak, weak, weak) is False


def test_gp_generated_operators_pass_ast_and_run(tmp_path: Path):
    rng = random.Random(21)
    scorer_src = build_scorer_source(random_tree(rng), alpha=2.0)
    lns_src = build_lns_source(random_lns_program(rng))
    assert verify_operator_ast(scorer_src, "evolved_score_state")[0]
    assert verify_operator_ast(lns_src, "evolved_lns_step")[0]

    registry = OperatorRegistry(data_dir=tmp_path)
    genome = build_seed_genomes()["general_standard"]
    scorer_fn = registry.compile_source("scorer", scorer_src)
    lns_fn = registry.compile_source("lns", lns_src)
    r_scorer = evaluate_case_with_genome(
        CASE, genome, registry, max_steps=2500, budget_s=1.0,
        extra_options={"state_scorer_fn": scorer_fn},
    )
    r_lns = evaluate_case_with_genome(
        CASE, genome, registry, max_steps=2500, budget_s=1.0,
        extra_options={"lns_extra_ops": (lns_fn,)},
    )
    assert r_scorer["is_valid"] and r_scorer["hard_violations"] == 0
    assert r_lns["is_valid"] and r_lns["hard_violations"] == 0


def test_gp_tree_growth_is_bounded():
    rng = random.Random(5)
    for _ in range(40):
        tree = random_tree(rng)
        assert tree_depth(tree) <= MAX_DEPTH
        assert tree_size(tree) <= 31


def test_gp_evolver_promotes_champion_via_official_gate(tmp_path: Path, monkeypatch):
    ledger = RSILedger(tmp_path / "ledger.db")
    registry = OperatorRegistry(data_dir=tmp_path)
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    gp = GPEvolver(archive, registry, ledger, data_dir=tmp_path, workers=2)

    calls = {"submit": 0}

    def fake_evaluate(kind, niche, genome, source, max_steps, timeout_s):
        # 构造一个确定性的“逐步涨分”沙盒结果，隔离真实算力开销
        gain = len(source) % 7
        fit = FitnessScore(2, 2, 0, 0, 0, 100.0, 60.0 + gain, 58.0, 1.0, 1.0, 0.0)
        return {"score": scalarize_fitness(fit), "dev": fit.to_dict(), "reject": ""}

    def fake_submit(niche, op_type, source_code, **kwargs):
        calls["submit"] += 1
        return {"promoted": True, "snapshot_id": "snap_fake", "reasons": []}

    monkeypatch.setattr(gp, "_evaluate", fake_evaluate)
    monkeypatch.setattr(gp.evolver, "evaluate_and_submit", fake_submit)
    archive.update_baseline_metrics(
        "general_standard", FitnessScore(2, 2, 0, 0, 0, 100.0, 50.0, 48.0, 5.0, 5.0, 0.0)
    )
    res = gp.evolve("general_standard", kind="scorer", generations=2, population=4, seed=7)
    assert res["generations"] == 2
    assert Path(res["artifact_path"]).exists()
    assert calls["submit"] == 1
    assert res["promotion"]["promoted"] is True


def test_tune_niche_cmaes_runs_real_pipeline(tmp_path: Path, monkeypatch):
    """回归：CMA-ES 调优必须真跑 evaluate_many + 门禁，而不是被解包错误挡住。"""
    from backend.solver_v2.rsi import curriculum as cur

    # 统一门禁后，题集由 gates.gate_cases 经 curriculum.load_cases_for_niche 取得
    monkeypatch.setattr(cur, "load_cases_for_niche", lambda *a, **k: [CASE])
    ledger = RSILedger(tmp_path / "ledger.db")
    registry = OperatorRegistry(data_dir=tmp_path)
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    tuner = HyperParamTuner(archive, registry, ledger)
    res = tuner.tune_niche_cmaes(
        "general_standard", generations=1, population=4, seed=7,
        max_steps=1500, workers=1,
    )
    assert res["strategy"] == "cmaes"
    assert res["generations"] == 1
    assert isinstance(res["promotions"], list)
    assert "best_dev_util_pct" in res and res["history"]
