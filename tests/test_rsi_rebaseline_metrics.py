"""W1.2 冠军统一重测：fitness 按当前 dev 题集重算，legacy_baseline_util 必须写入。"""
from pathlib import Path

from backend.solver_v2.rsi import champion_rebaseline as rb
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.genome import NICHES
from backend.solver_v2.rsi.ledger import RSILedger


def _rec(case_id: str, util: float, gap: float, rigid: float) -> dict:
    return {"case_id": case_id, "utilization_pct": util, "gap_to_ub_pct": gap,
            "rigid_fulfillment_pct": rigid, "is_valid": True, "hard_violations": 0,
            "starved_rigid_count": 0, "priority_inversion": False, "runtime_s": 0.0}


class _FakeEvaluator:
    deterministic = False
    seed = 42
    wall_factor = 10.0
    case_timeout_s = 180.0

    def __init__(self, *a, **k):
        self.data_dir = Path(k.get("data_dir") or ".")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def evaluate_suite(self, genome, cases, *, max_steps=None, budget_s=None, seed=None):
        return [_rec(c["case_id"], 60.0, 20.0, 99.0) for c in cases], None


class _FakePlan:
    class score:
        volume_utilization_pct = 70.0


def test_rebaseline_recomputes_fitness_and_legacy_util(tmp_path, monkeypatch):
    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    cases = {
        "dev_select": [{"case_id": f"d{i}", "container": {"code": "20GP"}, "manifest": []}
                       for i in range(2)],
        "dev_confirm": [{"case_id": f"d{i}", "container": {"code": "20GP"}, "manifest": []}
                        for i in range(2, 4)],
        "val_v3": [{"case_id": "v0", "container": {"code": "20GP"}, "manifest": []},
                   {"case_id": "v1", "container": {"code": "20GP"}, "manifest": []}],
        "frozen_v3": [{"case_id": "f0", "container": {"code": "20GP"}, "manifest": []},
                      {"case_id": "f1", "container": {"code": "20GP"}, "manifest": []}],
    }
    monkeypatch.setattr(rb, "ParallelEvaluator", _FakeEvaluator)
    monkeypatch.setattr(rb, "gate_cases_v3", lambda niche, ledger=None: cases)
    monkeypatch.setattr(rb, "solve_with_engine", lambda *a, **k: _FakePlan())

    rb.rebaseline_all(archive, object(), ledger, max_steps=100)
    state = archive.get_active_state()
    for niche in NICHES:
        entry = state["elites"][niche]
        assert entry["fitness"]["case_count"] == 4
        assert entry["legacy_baseline_util"] == 70.0
    ledger.close()
