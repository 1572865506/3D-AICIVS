"""RSI 不可变宪法锁、AST 安全沙盒、确定性步数预算与快照回滚测试。"""
from pathlib import Path
import json
import time

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.objective import ObjectiveWeights
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import (
    FitnessScore,
    compute_suite_fitness,
    verify_constitution_integrity,
    verify_operator_ast,
)
from backend.solver_v2.rsi.evolver import CodeEvolver
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from bench.generators.standard_gen import generate_case


def test_constitution_integrity_passes_on_clean_repo():
    res = verify_constitution_integrity()
    assert res["intact"] is True
    assert "frozen_v2_suite.json" in res["fingerprints"]


def test_ast_safety_gate_blocks_malicious_code_and_allows_clean_code():
    bad_os = "import os\ndef evolved_score_state(c, p, r, s, e, w):\n    return 1.0\n"
    ok, reasons = verify_operator_ast(bad_os, "evolved_score_state")
    assert not ok
    assert any("FORBIDDEN_IMPORT" in r for r in reasons)

    bad_open = "def evolved_score_state(c, p, r, s, e, w):\n    open('x', 'w')\n    return 1.0\n"
    ok2, reasons2 = verify_operator_ast(bad_open, "evolved_score_state")
    assert not ok2
    assert any("FORBIDDEN_BUILTIN:open" in r for r in reasons2)

    bad_val = "from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator\ndef evolved_score_state():\n    return 0.0\n"
    ok3, _ = verify_operator_ast(bad_val, "evolved_score_state")
    assert not ok3

    too_long = "def evolved_score_state():\n" + ("    x = 1\n" * 305) + "    return float(x)\n"
    ok4, reasons4 = verify_operator_ast(too_long, "evolved_score_state", max_lines=300)
    assert not ok4
    assert any("TOO_MANY_LINES" in r for r in reasons4)

    clean = (
        "from backend.solver_v2.engine.objective import score_state\n"
        "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
        "    return score_state(container, placements, remaining_counts, sku_map, ems_set, weights)\n"
    )
    ok5, reasons5 = verify_operator_ast(clean, "evolved_score_state")
    assert ok5, reasons5


def test_execution_budget_determinism():
    case = generate_case("br_low", 101, container_type="20GP")
    c_spec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    b1 = ExecutionBudget(max_steps=4000, wall_timeout_s=10.0)
    b2 = ExecutionBudget(max_steps=4000, wall_timeout_s=10.0)
    p1 = solve_v2_construct(c_spec, skus, budget_s=3.0, seed=42, options={"exec_budget": b1})
    p2 = solve_v2_construct(c_spec, skus, budget_s=3.0, seed=42, options={"exec_budget": b2})

    assert b1.steps_used == b2.steps_used
    assert [(p.sku_id, p.position.x, p.position.y, p.position.z) for p in p1] == [
        (p.sku_id, p.position.x, p.position.y, p.position.z) for p in p2
    ]


def test_sandbox_worker_happy_path_returns_records(tmp_path: Path, monkeypatch):
    """回归：沙盒正常路径必须返回 ok + 逐题 records（曾因 suite_records 未定义导致 GP 候选 100% 无效）。"""
    from backend.solver_v2.rsi import sandbox_worker as sw

    case = generate_case("br_low", 101, container_type="20GP")
    monkeypatch.setattr(sw, "load_cases_for_niche", lambda *a, **k: [case])
    ledger = RSILedger(tmp_path / "ledger.db")
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    genome = arch.get_genome_for_niche("general_standard")
    ledger.close()
    src = (
        "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
        "    return 0.0\n"
    )
    res = sw.run_sandbox_payload({
        "niche": "general_standard", "op_type": "scorer", "source_code": src,
        "genome": genome.to_dict(), "suites": ["dev"], "max_steps": 800, "data_dir": str(tmp_path),
    })
    assert res["ok"] is True
    assert "dev" in res["suites"] and len(res["records"]["dev"]) == 1
    # 必须能跨进程回传：沙盒结果要 json.dumps 落盘，Placement 等对象会让整条 GP 链路静默失效
    json.dumps(res, ensure_ascii=False)
    assert "placements" not in res["records"]["dev"][0]


def test_sandbox_worker_timeout_protects_main_process(tmp_path: Path):
    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    evolver = CodeEvolver(arch, reg, ledger)

    loop_code = (
        "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
        "    while True:\n"
        "        pass\n"
    )
    res = evolver.evaluate_and_submit(
        "general_standard", "scorer", loop_code, max_steps=1000, sandbox_timeout_s=2.0,
    )
    assert res["promoted"] is False
    assert "TIMEOUT" in res["reject_reason"]
    ledger.close()


def test_archive_promotion_and_fast_rollback(tmp_path: Path):
    ledger = RSILedger(tmp_path / "ledger.db")
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    init_snap = arch.get_active_state()["active_snapshot_id"]
    seed_genome = arch.get_genome_for_niche("general_standard")

    new_genome = SolverGenome(
        genome_id="std_test_g1",
        niche="general_standard",
        generation=1,
        parent_id=seed_genome.genome_id,
        weights=ObjectiveWeights(volume_weight=140.0),
    )
    fit = compute_suite_fitness([{
        "utilization_pct": 88.5, "gap_to_ub_pct": 8.2, "rigid_fulfillment_pct": 100.0,
        "is_valid": True, "hard_violations": 0, "starved_rigid_count": 0, "priority_inversion": False, "runtime_s": 0.4,
    }])
    snap1 = arch.promote_elite("general_standard", new_genome, fit, mutation_type="tune", diff_summary="test promo")
    assert arch.get_genome_for_niche("general_standard").genome_id == "std_test_g1"

    t0 = time.perf_counter()
    rb = arch.rollback(init_snap)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert rb["active_snapshot_id"] == init_snap
    assert arch.get_genome_for_niche("general_standard").genome_id == seed_genome.genome_id
    assert elapsed_ms < 200.0
    assert snap1 != init_snap
    ledger.close()


def test_sandbox_timeout_scales_with_case_count(tmp_path: Path, monkeypatch):
    """回归：晋升门禁要在一个沙盒里串行跑 13 道题，固定 120s 会被并发误判成超时。"""
    import subprocess as sp

    from backend.solver_v2.rsi import evolver as ev_mod
    from backend.solver_v2.rsi.gates import GATE_SUITE_LIMITS

    limits = dict(GATE_SUITE_LIMITS)
    dev_cases = int(limits["dev"])
    full_cases = sum(int(limits[s]) for s in ("dev", "val", "frozen_v2"))

    seen = {}

    def fake_run(cmd, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise sp.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(ev_mod.subprocess, "run", fake_run)
    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    ev = ev_mod.CodeEvolver(arch, reg, ledger)
    genome = arch.get_genome_for_niche("general_standard")
    src = "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n    return 0.0\n"

    ev._run_in_sandbox("general_standard", "scorer", src, genome, max_steps=1000,
                       timeout_s=90.0, suites=("dev",))
    assert seen["timeout"] >= dev_cases * ev_mod.PER_CASE_TIMEOUT_S

    ev._run_in_sandbox("general_standard", "scorer", src, genome, max_steps=1000,
                       timeout_s=90.0, suites=("dev", "val", "frozen_v2"))
    assert seen["timeout"] >= full_cases * ev_mod.PER_CASE_TIMEOUT_S
    ledger.close()


def test_constitution_registers_frozen_v3():
    """A1：frozen_v3 必须进入不可变指纹，frozen_v2 保持原样。"""
    from backend.solver_v2.rsi.constitution import verify_constitution_integrity
    fingerprints = verify_constitution_integrity()["fingerprints"]
    assert "frozen_v3_suite.json" in fingerprints
    assert "frozen_v2_suite.json" in fingerprints
