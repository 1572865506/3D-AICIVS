"""P0 离线确定性并行评测：并发度无关的逐字段一致性与异常不丢题测试。"""
from pathlib import Path

from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi.genome import build_seed_genomes
from backend.solver_v2.rsi.offline_config import OfflineConfig, load_config
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.registry import OperatorRegistry

TINY_CASES = [
    {
        "case_id": f"tiny_{i}", "family": "tiny", "seed": i,
        "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
        "manifest": [
            {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
             "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
            {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
             "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
        ],
    }
    for i in range(3)
]


def test_deterministic_budget_relaxes_wall_clock():
    strict = ExecutionBudget(max_steps=100, wall_timeout_s=2.0)
    soft = ExecutionBudget(max_steps=100, wall_timeout_s=2.0, deterministic=True, wall_factor=10.0)
    assert strict.wall_limit_s == 2.0
    assert soft.wall_limit_s == 20.0
    assert soft.steps_used == 0 and not soft.exhausted
    for _ in range(100):
        soft.consume(1)
    assert soft.exhausted


def test_offline_config_env_and_workers(monkeypatch):
    monkeypatch.setenv("RSI_OFFLINE_WORKERS", "4")
    monkeypatch.setenv("RSI_OFFLINE_DETERMINISTIC", "0")
    cfg = load_config()
    assert cfg.workers == 4 and cfg.deterministic is False
    assert cfg.resolved_workers() == 4
    import os

    auto = OfflineConfig(workers=0)
    assert 1 <= auto.resolved_workers() <= max(1, os.cpu_count() or 1)


def test_parallel_suite_identical_across_worker_counts(tmp_path: Path):
    registry = OperatorRegistry(data_dir=tmp_path)
    genome = build_seed_genomes()["general_standard"]
    fits = {}
    for workers in (1, 3):
        with ParallelEvaluator(
            registry=registry, workers=workers, max_steps=3000, budget_s=1.0, case_timeout_s=120
        ) as ev:
            records, fit = ev.evaluate_suite(genome, TINY_CASES)
        assert [r["case_id"] for r in records] == ["tiny_0", "tiny_1", "tiny_2"]
        assert fit.case_count == 3
        fits[workers] = fit.to_dict()
    assert fits[1] == fits[3]
    assert fits[1]["avg_runtime_s"] == 0.0


def test_parallel_evaluate_many_alignment(tmp_path: Path):
    registry = OperatorRegistry(data_dir=tmp_path)
    seeds = build_seed_genomes()
    pairs = [
        (seeds["general_standard"], TINY_CASES[:2]),
        (seeds["high_hetero_mixed"], TINY_CASES[1:]),
    ]
    with ParallelEvaluator(registry=registry, workers=2, max_steps=2500, budget_s=1.0) as ev:
        out = ev.evaluate_many(pairs)
        vec = ev.evaluate_vectors([seeds["general_standard"], seeds["high_hetero_mixed"]], TINY_CASES)
    assert [f.case_count for _, f in out] == [2, 2]
    assert len(vec) == 2 and all(f.case_count == 3 for f in vec)


def test_worker_exception_becomes_invalid_not_dropped(tmp_path: Path):
    registry = OperatorRegistry(data_dir=tmp_path)
    genome = build_seed_genomes()["general_standard"]
    broken = {"case_id": "broken_case"}
    with ParallelEvaluator(registry=registry, workers=2, max_steps=1500, budget_s=1.0) as ev:
        records, fit = ev.evaluate_suite(genome, TINY_CASES[:1] + [broken])
    assert len(records) == 2 and fit.case_count == 2
    bad = [r for r in records if r["case_id"] == "broken_case"][0]
    assert bad["is_valid"] is False and bad["reasons"]
    assert fit.is_valid is False
