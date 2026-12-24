"""RSI 第三层慢搜索轨迹采集与轻量价值剪枝蒸馏闭环测试。"""
from pathlib import Path

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.distiller import LinearValuePruner, ValueDistiller, fit_linear_pruner
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from bench.generators.standard_gen import generate_case


def test_trajectory_collection_distill_and_pruned_search(tmp_path: Path):
    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    distiller = ValueDistiller(arch, reg, ledger, data_dir=tmp_path)

    res = distiller.run_distillation_cycle(cases_per_niche=1)
    assert res["sample_count"] >= 6
    assert Path(res["model_path"]).exists()

    hook = distiller.load_pruner_hook("value_pruner_v1")
    assert callable(hook)

    case = generate_case("br_low", 55, container_type="20GP")
    c_spec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    placements = solve_v2_construct(
        c_spec, skus, budget_s=2.0, seed=42, options={"value_pruner_fn": hook},
    )
    report = validate_plan_hard_constraints(c_spec, placements, skus)
    assert report.is_valid
    assert len(placements) > 0
    ledger.close()


def test_linear_pruner_bounds_and_serialization():
    rows = [
        {"features": [0.1 * i] * 10, "target": 60.0 + i * 3.0}
        for i in range(1, 8)
    ]
    pruner = fit_linear_pruner(rows, epochs=120)
    val = pruner.predict_bonus([0.9] * 10)
    assert -3.5 <= val <= 3.5
    restored = LinearValuePruner.from_dict(pruner.to_dict())
    assert abs(restored.predict_bonus([0.9] * 10) - val) < 1e-6
