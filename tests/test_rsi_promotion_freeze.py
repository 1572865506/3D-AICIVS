"""W0 晋升冻结：RSI_PROMOTION_FREEZE=1 时 promote_elite 只记 PROMOTION_FROZEN 账本、不切冠军。"""
from pathlib import Path

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import FitnessScore
from backend.solver_v2.rsi.genome import build_seed_genomes
from backend.solver_v2.rsi.ledger import RSILedger


def test_promotion_freeze_keeps_champion_and_records(tmp_path: Path, monkeypatch):
    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    active_path = tmp_path / "active_champion.json"
    before = active_path.read_bytes()
    genome = build_seed_genomes()["general_standard"]
    fitness = FitnessScore(1, 1, 0, 0, 0, 100.0, 90.0, 88.0, 2.0, 2.0, 0.0)

    monkeypatch.setenv("RSI_PROMOTION_FREEZE", "1")
    out = archive.promote_elite("general_standard", genome, fitness,
                                mutation_type="tune_cmaes", diff_summary="freeze test")
    assert out is None
    assert active_path.read_bytes() == before, "冻结期不得改写 active_champion.json"
    rows = ledger.list_generations(limit=10)
    assert rows and rows[0]["reject_reason"] == "PROMOTION_FROZEN"
    assert int(rows[0]["promoted"] or 0) == 0
    assert rows[0]["dev_util"] == fitness.avg_utilization_pct

    monkeypatch.delenv("RSI_PROMOTION_FREEZE", raising=False)
    out2 = archive.promote_elite("general_standard", genome, fitness,
                                 mutation_type="tune_cmaes", diff_summary="unfreeze test")
    assert isinstance(out2, str) and out2
    assert active_path.read_bytes() != before, "解冻后应正常切换冠军"
    ledger.close()


def test_evolver_cleans_up_unpromoted_operator(tmp_path: Path, monkeypatch):
    from backend.solver_v2.rsi import evolver as ev_mod
    from backend.solver_v2.rsi.evolver import CodeEvolver
    from backend.solver_v2.rsi.gates import GateResult, SuiteStats
    from backend.solver_v2.rsi.registry import OperatorRegistry

    ledger = RSILedger(tmp_path / "ledger.db")
    registry = OperatorRegistry(data_dir=tmp_path)
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    ce = CodeEvolver(archive=archive, registry=registry, ledger=ledger)

    src = "def score_state(ctx):\n    return 1.0\n"
    base_fit = FitnessScore(1, 1, 0, 0, 0, 100.0, 80.0, 80.0, 5.0, 5.0, 0.0)
    cand_fit = FitnessScore(1, 1, 0, 0, 0, 100.0, 90.0, 90.0, 1.0, 1.0, 0.0)
    monkeypatch.setattr(
        ce, "_baseline_suites",
        lambda *a, **k: {"dev": SuiteStats("dev", ("c1",), (80.0,), (5.0,), (100.0,), 1, 1, 0, 0, 0)},
    )
    monkeypatch.setattr(
        ce, "_run_in_sandbox",
        lambda *a, **k: {"ok": True, "suites": {"dev": cand_fit.to_dict()}, "records": {}},
    )
    monkeypatch.setattr(ev_mod, "gate_cases_v3", lambda niche, ledger=None: {s: [] for s in ev_mod._V3_SUITES})

    class DummyEval:
        def __init__(self, *a, **k):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def evaluate_many(self, pairs, max_steps=0):
            return [([], base_fit) for _ in pairs]

    monkeypatch.setattr(ev_mod, "ParallelEvaluator", DummyEval)
    monkeypatch.setattr(ev_mod, "gate_decision_v2", lambda *a, **k: GateResult(False, "NO_SIGNIFICANT_GAIN", stage_failed="dev_select"))
    monkeypatch.setattr(
        SuiteStats, "from_records",
        staticmethod(lambda s, recs: SuiteStats(s, ("c1",), (80.0,), (5.0,), (100.0,), 1, 1, 0, 0, 0)),
    )

    out = ce.evaluate_and_submit("general_standard", "scorer", src)
    assert out["promoted"] is False
    assert not list((tmp_path / "operators" / "scorer").glob("*.py"))
    ledger.close()
