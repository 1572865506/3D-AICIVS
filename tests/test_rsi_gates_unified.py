"""
T1/T2 验收测试：统一门禁题集、5 种判定原因、中性题排除、最小涨幅门槛。

覆盖：
- gate_decision 的 5 种 reason；
- "基线已贴 UB"的中性题不会触发 GENERALIZATION_GUARD_FAIL；
- 各调用方（tuner_cmaes / distiller / evolver）拿到的题数完全一致。

全部使用 tmp_path 隔离，不触碰生产 data/rsi。
"""
from pathlib import Path

import pytest

from backend.solver_v2.rsi import gates
from backend.solver_v2.rsi.gates import (
    GATE_SUITE_LIMITS, NEUTRAL_GAP, SuiteStats, dev_gain_ok, gate_cases, gate_decision,
)


def _rec(cid: str, util: float, gap: float, rigid: float, valid: bool = True) -> dict:
    return {"case_id": cid, "utilization_pct": util, "gap_to_ub_pct": gap,
            "rigid_fulfillment_pct": rigid, "is_valid": valid, "hard_violations": 0,
            "starved_rigid_count": 0, "priority_inversion": False, "runtime_s": 0.0}


def _stats(suite: str, recs) -> SuiteStats:
    return SuiteStats.from_records(suite, recs)


def _suite(base_util=80.0, cand_util=82.0, base_gap=20.0, cand_gap=18.0,
           base_rigid=95.0, cand_rigid=95.0, n=4, valid=True):
    base = [_stats("s", [_rec(f"b{i}", base_util, base_gap, base_rigid) for i in range(n)])]
    cand = [_stats("s", [_rec(f"c{i}", cand_util, cand_gap, cand_rigid, valid) for i in range(n)])]
    return base[0], cand[0]


def _three(base, cand):
    return ({"dev": cand, "val": cand, "frozen_v2": cand},
            {"dev": base, "val": base, "frozen_v2": base})


def test_promoted_when_all_conditions_met():
    b, c = _suite(cand_rigid=97.0)
    cand, base = _three(b, c)
    res = gate_decision(cand, base)
    assert res.promoted is True and res.reason == "PROMOTED"


def test_invalid_hard_rule():
    b, c = _suite()
    bad = _stats("s", [_rec("x", 82.0, 18.0, 95.0, valid=False)] * 4)
    cand = {"dev": bad, "val": bad, "frozen_v2": bad}
    base = {"dev": b, "val": b, "frozen_v2": b}
    assert gate_decision(cand, base).reason == "INVALID_HARD_RULE"


def test_no_dev_improvement():
    b, c = _suite(cand_util=79.0, cand_gap=22.0)
    cand, base = _three(b, c)
    assert gate_decision(cand, base).reason == "NO_DEV_IMPROVEMENT"


def test_below_min_gain():
    """只涨 0.01pp gap 应被判 BELOW_MIN_GAIN（T2）。"""
    # util / rigid 都不变，仅 gap 涨 0.01pp：不满足最小涨幅
    b, c = _suite(base_gap=20.0, cand_gap=19.99, base_util=82.0, cand_util=82.0)
    cand, base = _three(b, c)
    res = gate_decision(cand, base)
    assert res.promoted is False and res.reason == "BELOW_MIN_GAIN"


def test_rigid_tier_up_accepted_even_if_util_drops():
    b, c = _suite(cand_util=78.0, base_rigid=84.0, cand_rigid=90.1)
    cand, base = _three(b, c)
    res = gate_decision(cand, base)
    assert res.promoted is True and res.dev_gain == "RIGID_TIER_UP"


def test_generalization_guard_fail():
    b, c = _suite(cand_rigid=99.0)
    bad_val = _stats("s", [_rec("v", 60.0, 40.0, 99.0)])
    base = {"dev": b, "val": b, "frozen_v2": b}
    cand = {"dev": c, "val": bad_val, "frozen_v2": c}
    assert gate_decision(cand, base).reason == "GENERALIZATION_GUARD_FAIL"


def test_neutral_cases_do_not_block_promotion():
    """基线已贴 UB 的题（gap≈0）不参与 val 判定，避免 P8 锁死门禁。"""
    b = _stats("s", [_rec("n1", 28.32, 0.0, 100.0)])
    c = _stats("s", [_rec("n1", 28.32, 0.0, 100.0)])
    dev_b, dev_c = _suite(cand_rigid=99.0)
    cand = {"dev": dev_c, "val": c, "frozen_v2": dev_c}
    base = {"dev": dev_b, "val": b, "frozen_v2": dev_b}
    res = gate_decision(cand, base)
    assert res.promoted is True
    assert res.informative["val"] == 0


def test_gate_cases_limits_are_unified(monkeypatch):
    """tuner_cmaes / distiller / evolver 取题必须走同一份 GATE_SUITE_LIMITS。"""
    seen = []

    def fake_loader(suite, niche, *, limit=4, ledger=None):
        seen.append((suite, int(limit)))
        return [_rec(f"{suite}_{limit}", 80.0, 20.0, 95.0)]

    import backend.solver_v2.rsi.curriculum as cur
    monkeypatch.setattr(cur, "load_cases_for_niche", fake_loader)
    out = gate_cases("general_standard", None)
    assert set(out) == {name for name, _ in GATE_SUITE_LIMITS}
    assert seen == [(name, lim) for name, lim in GATE_SUITE_LIMITS]
    # dev 已从 4 道扩到 40 道（客户视角虚拟货单池），val/frozen 保持冻结套件
    limits = dict(GATE_SUITE_LIMITS)
    assert limits["dev"] >= 40, "dev 题池必须 ≥40 道，否则过拟合无法抑制"
    assert limits["val"] == 3 and limits["frozen_v2"] == 6
    # 沙盒路径是单进程串行评测，必须显著小于 dev 池，否则单次评测被拖到十分钟级
    assert 0 < gates.SANDBOX_DEV_LIMIT < limits["dev"]


def test_dev_gain_ok_thresholds(monkeypatch):
    monkeypatch.setattr(gates, "MIN_GAP_GAIN", 0.10)
    b = _stats("s", [_rec("b", 80.0, 20.0, 95.0)])
    tiny = _stats("s", [_rec("c", 80.0, 19.95, 95.0)])
    assert dev_gain_ok(tiny, b) == (False, "BELOW_MIN_GAIN")
    enough = _stats("s", [_rec("c", 80.0, 19.80, 95.0)])
    assert dev_gain_ok(enough, b)[0] is True
