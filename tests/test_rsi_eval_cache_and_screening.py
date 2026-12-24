"""W3 缓存 + 统计门禁：基线缓存复用、防污染、confirm 复核与第二名晋升。"""
from dataclasses import replace
import json

import pytest

from backend.solver_v2.rsi import scheduler_stats
from backend.solver_v2.rsi import tuner_cmaes as tc
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import compute_suite_fitness
from backend.solver_v2.rsi.eval_cache import DeterministicEvalCache
from backend.solver_v2.rsi.genome import OperatorBindings, build_seed_genomes
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.tuner import HyperParamTuner

_BASE_ID = "seed_general_std_g0"


@pytest.fixture(autouse=True)
def _isolate_scheduler(monkeypatch):
    scheduler_stats._COOLDOWN_UNTIL.clear()
    monkeypatch.setenv("RSI_EVAL_CACHE", "1")
    monkeypatch.setenv("RSI_CMAES_FINALISTS", "2")
    yield
    scheduler_stats._COOLDOWN_UNTIL.clear()


def _case(case_id: str) -> dict:
    return {"case_id": case_id, "family": "general_standard",
            "container": {"code": "20GP"}, "manifest": []}


_CASES = {
    "dev_select": [_case(f"s{i}") for i in range(4)],
    "dev_confirm": [_case(f"d{i}") for i in range(4)],
    "val_v3": [_case("v0"), _case("v1")],
    "frozen_v3": [_case("f0"), _case("f1")],
}


def _rec(case_id: str, util: float = 60.0, gap: float = 15.0, rigid: float = 99.0) -> dict:
    return {"case_id": case_id, "utilization_pct": util, "gap_to_ub_pct": gap,
            "rigid_fulfillment_pct": rigid, "is_valid": True, "hard_violations": 0,
            "starved_rigid_count": 0, "priority_inversion": False,
            "runtime_s": 0.0, "placements": [1, 2]}


class _FakeCMAES:
    """固定返回 4 个候选向量（不跑真实采样）。"""

    def __init__(self, x0, *, sigma=0.2, bounds=None, popsize=None, seed=42):
        self.sigma = 0.18
        self.pop = [[float(i)] for i in range(4)]

    def ask(self):
        return [list(v) for v in self.pop]

    def tell(self, vectors, fitnesses):
        return None


class _FakeEvaluator:
    """按 (genome_id, case_id) 查表造记录，不真正求解。"""

    def __init__(self, data_dir, profiles):
        self.data_dir = data_dir
        self.profiles = profiles
        self.max_steps = 12000
        self.budget_s = 2.5
        self.seed = 42
        self.deterministic = True
        self.wall_factor = 10.0
        self.case_timeout_s = 180.0
        self.calls = []

    def _record(self, genome_id, case):
        util, gap, rigid = self.profiles.get(genome_id, {}).get(
            str(case["case_id"]), (50.0, 30.0, 99.0))
        return _rec(str(case["case_id"]), util, gap, rigid)

    def evaluate_many(self, pairs, *, max_steps=None, budget_s=None, seed=None):
        out = []
        for genome, cases in pairs:
            self.calls.append((genome.genome_id, len(cases)))
            records = [self._record(genome.genome_id, c) for c in cases]
            out.append((records, compute_suite_fitness(records)))
        return out

    def close(self):
        return None


def _profiles() -> dict:
    base = {c["case_id"]: (70.0, 20.0, 99.0)
            for suite in _CASES.values() for c in suite}
    profiles = {_BASE_ID: base}
    profiles["cand0"] = dict(base)
    profiles["cand0"].update({f"s{i}": (76.0, 10.0, 99.0) for i in range(4)})
    profiles["cand1"] = dict(base)
    profiles["cand1"].update({f"s{i}": (74.0, 12.0, 99.0) for i in range(4)})
    profiles["cand1"].update({f"d{i}": (74.0, 12.0, 99.0) for i in range(4)})
    profiles["cand1"].update({"v0": (75.0, 6.0, 99.0), "v1": (75.0, 6.0, 99.0),
                              "f0": (75.0, 6.0, 99.0), "f1": (75.0, 6.0, 99.0)})
    profiles["cand2"] = {c["case_id"]: (60.0, 35.0, 99.0) for s in _CASES.values() for c in s}
    profiles["cand3"] = {c["case_id"]: (55.0, 40.0, 99.0) for s in _CASES.values() for c in s}
    return profiles


def _wire(monkeypatch):
    def fake_decode(vec, parent):
        return replace(parent, genome_id=f"cand{int(vec[0])}", generation=parent.generation + 1)
    monkeypatch.setattr(tc, "CMAES", _FakeCMAES)
    monkeypatch.setattr(tc, "decode_vector", fake_decode)
    monkeypatch.setattr(tc, "gate_cases_v3", lambda niche, ledger=None: _CASES)
    return _CASES


def _fresh(tmp_path):
    ledger = RSILedger(tmp_path / "ledger.db")
    reg = OperatorRegistry(data_dir=tmp_path)
    arch = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    return ledger, reg, arch


def test_cache_key_covers_all_determinants(tmp_path, monkeypatch):
    reg = OperatorRegistry(data_dir=tmp_path)
    cache = DeterministicEvalCache(tmp_path)
    genome = build_seed_genomes()["general_standard"]
    cases = [_case("s0"), _case("s1")]
    base = cache.make_key(genome, reg, "dev_select", cases, max_steps=12000, budget_s=2.5, seed=42)
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=42) == base
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=43) != base
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=6000, budget_s=2.5, seed=42) != base
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=42, wall_factor=20.0) != base
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=42, deterministic=False) != base
    monkeypatch.setenv("RSI_EVAL_STEP_FLOOR", "24000")
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=42) != base
    monkeypatch.delenv("RSI_EVAL_STEP_FLOOR")
    cache._code_fp = {"curriculum.py": "v1"}
    k1 = cache.make_key(genome, reg, "dev_select", cases, max_steps=12000, budget_s=2.5, seed=42)
    cache._code_fp = {"curriculum.py": "v2"}
    assert cache.make_key(genome, reg, "dev_select", cases,
                          max_steps=12000, budget_s=2.5, seed=42) != k1


def test_cache_rejects_candidates_and_tampered_payload(tmp_path):
    cache = DeterministicEvalCache(tmp_path)
    records = [_rec("s0"), _rec("s1")]
    cache.put("k" * 16, records)
    hit = cache.get("k" * 16, role="baseline")
    assert hit is not None and len(hit) == 2
    assert "placements" not in hit[0] and hit[0]["placements_count"] == 2
    assert cache.get("k" * 16, role="candidate") is None
    assert cache.get("k" * 16, role="baseline", deterministic=False) is None
    raw = json.loads((tmp_path / "cache" / "eval_cache.json").read_text(encoding="utf-8"))
    raw["entries"]["k" * 16]["records"][0]["utilization_pct"] = 99.0
    (tmp_path / "cache" / "eval_cache.json").write_text(json.dumps(raw), encoding="utf-8")
    assert DeterministicEvalCache(tmp_path).get("k" * 16, role="baseline") is None


def test_confirm_fail_then_second_finalist_promotes(tmp_path, monkeypatch):
    _wire(monkeypatch)
    ledger, reg, arch = _fresh(tmp_path)
    evaluator = _FakeEvaluator(tmp_path, _profiles())
    res = HyperParamTuner(arch, reg, ledger).tune_niche_cmaes(
        "general_standard", generations=1, population=4, max_steps=6000, evaluator=evaluator)
    assert res["promotions"] and res["best_genome_id"] == "cand1"
    assert arch.get_genome_for_niche("general_standard").genome_id == "cand1"
    rows = [r for r in ledger.list_generations(limit=20) if r.get("candidate_genome_id") == "cand0"]
    assert rows and rows[0]["reject_reason"] == "CONFIRM_FAIL"
    # cand0 只跑到 confirm 就停（不跑 val_v3/frozen_v3）；cand1 跑完整四套件
    assert ("cand0", 2) not in [(cid, n) for cid, n in evaluator.calls if cid == "cand0" and n == 2]
    assert any(cid == "cand1" and n == 2 for cid, n in evaluator.calls)
    ledger.close()


def test_baseline_cache_hits_across_runs(tmp_path, monkeypatch):
    _wire(monkeypatch)
    profiles = _profiles()
    for gid in ("cand0", "cand1", "cand2", "cand3"):
        profiles[gid] = {c["case_id"]: (50.0, 40.0, 99.0)
                         for suite in _CASES.values() for c in suite}
    ledger, reg, arch = _fresh(tmp_path)
    ev1 = _FakeEvaluator(tmp_path, profiles)
    r1 = HyperParamTuner(arch, reg, ledger).tune_niche_cmaes(
        "general_standard", generations=1, population=4, max_steps=6000, evaluator=ev1)
    assert r1["cache_hits"] == 0
    assert len([c for c in ev1.calls if c[0] == _BASE_ID]) == 4
    scheduler_stats._COOLDOWN_UNTIL.clear()
    ledger2 = RSILedger(tmp_path / "ledger2.db")
    arch2 = MAPElitesArchive(data_dir=tmp_path, ledger=ledger2)
    ev2 = _FakeEvaluator(tmp_path, profiles)
    r2 = HyperParamTuner(arch2, reg, ledger2).tune_niche_cmaes(
        "general_standard", generations=1, population=4, max_steps=6000, evaluator=ev2)
    assert r2["cache_hits"] == 4
    assert [c for c in ev2.calls if c[0] == _BASE_ID] == []
    ledger.close()
    ledger2.close()
