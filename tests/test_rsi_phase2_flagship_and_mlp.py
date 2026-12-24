"""
Phase 2 RSI 专项验收测试：纯 RSI 旗舰基准超越老单体、MLP 非线性蒸馏与多柜纯 RSI 端到端排柜。

覆盖项：
1. 纯 RSI（legacy_guard=False）在 14-SKU-1845 上达到 >= 78% 且 0 硬违规，并在 5 大旗舰基准全面就绪（pure_rsi_ready_to_retire_legacy=True）；
2. MLPValuePruner 拟合、JSON 序列化往返、[-4.0, +4.0] 边界、evaluate_case_with_genome 自动加载与 3-Gate 蒸馏晋升闭环；
3. OrderPlanner 默认纯 RSI 工厂及多柜/多站真实装填端到端 0 硬违规验证。
"""
from pathlib import Path

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.planning import ContainerOption, OrderPlanRequest, OrderPlanner
from backend.solver_v2.planning.planner_fill import default_solver_factory
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome
from backend.solver_v2.rsi.distiller import ValueDistiller
from backend.solver_v2.rsi.facade import RSISolverFacade
from backend.solver_v2.rsi.flagship_audit import run_flagship_parity_audit
from backend.solver_v2.rsi.genome import OperatorBindings, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.pruner_models import MLPValuePruner, fit_mlp_pruner
from backend.solver_v2.rsi.registry import OperatorRegistry
from bench.generators.standard_gen import generate_case
from tests.benchmark_suite import get_benchmark_case_1_14sku


def test_pure_rsi_beats_or_matches_legacy_on_14sku_and_flagship(tmp_path: Path) -> None:
    """纯 RSI（关闭老单体兜底）在 14-SKU-1845 与 5 大旗舰基准全面超越或追平 UnifiedSolver。"""
    ledger = RSILedger(tmp_path / "ledger.db")
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)

    cspec, clist, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(cspec)
    skus = InputAdapter.parse_cargo_list(clist)

    facade = RSISolverFacade(container, legacy_guard=False, archive=arch)
    sol = facade.solve(skus, time_budget=4.0, seed=42, options={"record_hard_cases": False})
    rep = validate_plan_hard_constraints(container, sol.placements, skus)
    assert rep.is_valid is True
    assert rep.total_hard_violations == 0
    assert sol.volume_utilization_pct >= 78.0

    audit = run_flagship_parity_audit(archive=arch, budget_s=4.0, seed=42)
    assert audit["case_count"] == 5
    assert audit["all_valid"] is True
    assert audit["pure_rsi_ready_to_retire_legacy"] is True
    ledger.close()


def test_mlp_value_pruner_fit_serialize_and_3gate_distill(tmp_path: Path) -> None:
    """验证双层残差 MLPValuePruner 训练序列化、自动注入及三级门禁蒸馏晋升闭环。"""
    rows = [
        {"features": [0.1 * i, 0.2 * i, 0.05 * i] + [0.3] * 7, "target": 62.0 + i * 2.5}
        for i in range(1, 10)
    ]
    pruner = fit_mlp_pruner(rows, hidden_dim=8, epochs=120, seed=42)
    val = pruner.predict_bonus(rows[-1]["features"])
    assert -4.0 <= val <= 4.0
    raw_dict = pruner.to_dict()
    assert raw_dict["model_type"] == "mlp_residual_v2"
    restored = MLPValuePruner.from_dict(raw_dict)
    assert abs(restored.predict_bonus(rows[-1]["features"]) - val) < 1e-6

    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    distiller = ValueDistiller(arch, reg, ledger, data_dir=tmp_path)

    cycle = distiller.run_distillation_cycle(cases_per_niche=1, auto_promote=True, max_steps=6000)
    assert cycle["model_id"] == "value_pruner_mlp_v2"
    assert cycle["model_type"] == "mlp_residual_v2"
    assert (tmp_path / "models" / "value_pruner_mlp_v2.json").exists()
    assert (tmp_path / "models" / "value_pruner_v1.json").exists()
    assert set(cycle["promotion"]["details"].keys()) == {
        "multistop_lifo", "door_thin_seal", "fragile_top_cap",
        "dense_thin_panel", "high_hetero_mixed", "general_standard",
    }

    # 验证 evaluate_case_with_genome 能自动注入 value_pruner_id 并合法求解
    base_g = arch.get_genome_for_niche("general_standard")
    bound_g = SolverGenome(
        genome_id="gen_mlp_bind",
        niche=base_g.niche,
        generation=base_g.generation + 1,
        parent_id=base_g.genome_id,
        weights=base_g.weights,
        search=base_g.search,
        operators=OperatorBindings(value_pruner_id="value_pruner_mlp_v2"),
    )
    case = generate_case("br_low", 55, container_type="20GP")
    res = evaluate_case_with_genome(case, bound_g, reg, max_steps=6000, budget_s=2.0, seed=42)
    assert res["is_valid"] is True
    assert res["placed_count"] > 0
    ledger.close()


def test_order_planner_multi_container_pure_rsi_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OrderPlanner 默认采用纯 RSI（legacy_guard=False），多柜/多站均 0 硬约束违规。"""
    monkeypatch.delenv("AICIVS_SOLVER_MODE", raising=False)
    c_spec = InputAdapter.parse_container({
        "code": "40HQ",
        "usable": {"L": 12.032, "W": 2.352, "H": 2.698},
        "maxPayloadKg": 26500,
    })
    default_solver = default_solver_factory(c_spec)
    assert isinstance(default_solver, RSISolverFacade)
    assert default_solver.legacy_guard is False

    ledger = RSILedger(tmp_path / "ledger.db")
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    cargo = InputAdapter.parse_cargo_list([
        {"sku": "ORD-A", "name": "Stop1 Box", "w": 0.6, "d": 0.5, "h": 0.4, "weight": 8.0, "quantity": 400, "unloadStop": 1},
        {"sku": "ORD-B", "name": "Stop2 Box", "w": 0.5, "d": 0.5, "h": 0.5, "weight": 10.0, "quantity": 400, "unloadStop": 2},
    ])
    req = OrderPlanRequest(
        cargo_list=cargo,
        container_options=[ContainerOption("40HQ", c_spec, cost=3200.0)],
        objective="MIN_COST",
        multi_stop=True,
        max_containers=4,
        total_time_budget_s=45.0,
        per_container_time_budget_s=4.0,
        final_time_budget_s=0.0,
        random_seed=42,
    )
    planner = OrderPlanner(
        solver_factory=lambda spec: RSISolverFacade(spec, legacy_guard=False, archive=arch),
    )
    plan = planner.plan(req)
    assert plan.feasible is True
    assert plan.metrics["rigidCompletionPct"] == 100.0
    assert plan.metrics["containerCount"] >= 2
    assert plan.metrics["unplacedCartons"] == 0
    for cp in plan.containers:
        rep = validate_plan_hard_constraints(cp.option.spec, cp.solution.placements, cargo)
        assert rep.is_valid is True
        assert rep.total_hard_violations == 0
    ledger.close()
