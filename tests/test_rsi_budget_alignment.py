"""W4 预算口径：facade 标定步数、curriculum/env、eval_cache 键。"""
import json
from pathlib import Path

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi import eval_cache
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.curriculum import eval_step_floor
from backend.solver_v2.rsi.facade import solve_rsi_plan
from backend.solver_v2.rsi.ledger import RSILedger

CASE = {
    "case_id": "tiny_budget", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [
        {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
         "weightKg": 12.0, "quantity": 6, "isElastic": False, "requirement": ""},
    ],
}


def _write_calibration(data_dir: Path, steps: int) -> None:
    (data_dir / "budget_calibration.json").write_text(
        json.dumps({"prod_equiv_steps": steps}), encoding="utf-8")


def _solve(data_dir: Path, options=None):
    ledger = RSILedger(data_dir / "ledger.db")
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    container = InputAdapter.parse_container(CASE["container"])
    skus = InputAdapter.parse_cargo_list(CASE["manifest"])
    plan = solve_rsi_plan(container, skus, budget_s=1.0, seed=42, archive=archive,
                          options={"record_hard_cases": False, **(options or {})})
    ledger.close()
    return plan


def test_facade_uses_calibrated_steps(tmp_path: Path):
    _write_calibration(tmp_path, 1200)
    plan = _solve(tmp_path)
    assert plan.metadata["max_steps"] == 1200
    assert plan.metadata["budget_mode"] == "calibrated"
    assert 0 <= plan.metadata["steps_used"] <= 1200
    assert plan.score.is_valid


def test_facade_without_calibration_is_wall_only(tmp_path: Path):
    plan = _solve(tmp_path)
    assert plan.metadata["max_steps"] is None
    assert plan.metadata["budget_mode"] == "wall_only"


def test_facade_respects_explicit_exec_budget(tmp_path: Path):
    _write_calibration(tmp_path, 1200)
    plan = _solve(tmp_path, {"exec_budget": ExecutionBudget(max_steps=50, wall_timeout_s=1.0)})
    assert plan.metadata["max_steps"] == 50
    assert plan.metadata["budget_mode"] == "provided"


def test_curriculum_step_floor_reads_calibration(tmp_path: Path, monkeypatch):
    import backend.solver_v2.rsi.curriculum as cur
    (tmp_path / "data" / "rsi").mkdir(parents=True)
    _write_calibration(tmp_path / "data" / "rsi", 9000)
    monkeypatch.setattr(cur, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("RSI_EVAL_STEP_FLOOR", raising=False)
    assert cur.eval_step_floor() == 9000
    monkeypatch.setenv("RSI_EVAL_STEP_FLOOR", "15000")
    assert cur.eval_step_floor() == 15000


def test_eval_cache_step_floor_reads_calibration(tmp_path: Path, monkeypatch):
    (tmp_path / "data" / "rsi").mkdir(parents=True)
    _write_calibration(tmp_path / "data" / "rsi", 8000)
    monkeypatch.setattr(eval_cache, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("RSI_EVAL_STEP_FLOOR", raising=False)
    assert eval_cache._step_floor() == 8000
