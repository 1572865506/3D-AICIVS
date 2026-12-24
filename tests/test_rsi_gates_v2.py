"""W3 统计显著性门禁：噪声/确认/真实增益/泛化退化等场景。"""
import itertools

from backend.solver_v2.rsi.gates import SuiteStats, gate_decision_v2


def _stats(case_ids, utils, gaps, rigids, suite):
    return SuiteStats(
        suite=suite, case_ids=tuple(case_ids), utils=tuple(utils), gaps=tuple(gaps),
        rigids=tuple(rigids), valid_cases=len(case_ids), case_count=len(case_ids),
        hard_violations=0, starved_cases=0, inversion_cases=0,
    )


def _paired(n, *, base=(70.0, 20.0, 99.0), d=(0.0, 0.0, 0.0), noise=(0.0, 0.0, 0.0), prefix="c"):
    """生成 n 题配对：base() + delta + 均值 0 的交替噪声。"""
    def wobble(i, amp):
        if amp <= 0:
            return 0.0
        return amp if i % 2 == 0 else -amp
    ids = [f"{prefix}{i}" for i in range(n)]
    bu = [base[0]] * n
    bg = [base[1]] * n
    br = [base[2]] * n
    cu = [base[0] + d[0] + wobble(i, noise[0]) for i in range(n)]
    cg = [base[1] + d[1] + wobble(i, noise[1]) for i in range(n)]
    cr = [base[2] + d[2] + wobble(i, noise[2]) for i in range(n)]
    return ids, bu, bg, br, cu, cg, cr


def _suite(name, n, **kw):
    ids, bu, bg, br, cu, cg, cr = _paired(n, **kw)
    return _stats(ids, bu, bg, br, name), _stats(ids, cu, cg, cr, name)


def _full(cand_d, *, noise=(0.0, 0.0, 0.0), n=48, base=(70.0, 20.0, 99.0)):
    out = {}
    for name in ("dev_select", "dev_confirm", "val_v3", "frozen_v3"):
        out[name] = _suite(name, n, base=base, d=cand_d, noise=noise)
    return out


def test_noise_level_gain_is_not_promoted():
    """逐题 +0.05pp 但噪声 ±3pp → 不得晋升。"""
    suites = _full((0.05, -0.05, 0.0), noise=(3.0, 3.0, 3.0), n=40)
    result = gate_decision_v2({k: v[1] for k, v in suites.items()},
                              {k: v[0] for k, v in suites.items()})
    assert result.promoted is False
    assert result.reason == "NO_SIGNIFICANT_GAIN"
    assert result.stage_failed == "dev_select"
    assert result.ci["dev_select"]["gap"]["lo"] <= 0


def test_confirm_failure_blocks_promotion():
    """dev_select 显著、dev_confirm 不显著 → CONFIRM_FAIL。"""
    cand, base = {}, {}
    for name in ("dev_select", "val_v3", "frozen_v3"):
        b, c = _suite(name, 48, d=(0.0, -3.0, 0.0), noise=(0.2, 0.5, 0.2))
        base[name], cand[name] = b, c
    b, c = _suite("dev_confirm", 48, d=(0.0, 0.0, 0.0), noise=(0.2, 3.0, 0.2))
    base["dev_confirm"], cand["dev_confirm"] = b, c
    result = gate_decision_v2(cand, base)
    assert result.promoted is False
    assert result.reason == "CONFIRM_FAIL"
    assert result.stage_failed == "dev_confirm"


def test_real_gap_improvement_promotes():
    """真实 +1.5pp gap（噪声 ±2pp，48 题）→ 晋升。"""
    suites = _full((0.0, -1.5, 0.0), noise=(0.2, 2.0, 0.2), n=48)
    result = gate_decision_v2({k: v[1] for k, v in suites.items()},
                              {k: v[0] for k, v in suites.items()})
    assert result.promoted is True
    assert result.reason == "PROMOTED"
    assert result.dev_gain == "GAP_CI"
    assert result.ci["dev_select"]["gap"]["lo"] > 0


def test_second_finalist_promotes_after_first_confirm_fail():
    """第一名 confirm 失败、第二名 confirm 通过 → 第二名晋升。"""
    def build(confirm_gap_delta):
        cand, base = {}, {}
        for name in ("dev_select", "val_v3", "frozen_v3"):
            b, c = _suite(name, 48, d=(0.0, -3.0, 0.0), noise=(0.2, 0.5, 0.2))
            base[name], cand[name] = b, c
        b, c = _suite("dev_confirm", 48, d=(0.0, confirm_gap_delta, 0.0), noise=(0.2, 2.0, 0.2))
        base["dev_confirm"], cand["dev_confirm"] = b, c
        return cand, base

    first = gate_decision_v2(*build(0.0))
    second = gate_decision_v2(*build(-3.0))
    assert first.reason == "CONFIRM_FAIL" and first.promoted is False
    assert second.reason == "PROMOTED" and second.promoted is True


def test_val_v3_regression_fails_generalization():
    """val_v3 上 util 退化 1pp 且显著 → GENERALIZATION_GUARD_FAIL。"""
    cand, base = {}, {}
    for name in ("dev_select", "dev_confirm", "val_v3"):
        b, c = _suite(name, 48, d=(0.0, -3.0, 0.0), noise=(0.2, 0.5, 0.2))
        base[name], cand[name] = b, c
    b, c = _suite("val_v3", 48, d=(-1.0, -3.0, 0.0), noise=(0.1, 0.5, 0.2))
    base["val_v3"], cand["val_v3"] = b, c
    b, c = _suite("frozen_v3", 48, d=(0.0, -3.0, 0.0), noise=(0.2, 0.5, 0.2))
    base["frozen_v3"], cand["frozen_v3"] = b, c
    result = gate_decision_v2(cand, base)
    assert result.promoted is False
    assert result.reason == "GENERALIZATION_GUARD_FAIL"
    assert result.stage_failed == "val_v3"


def test_neutral_cases_are_excluded():
    """双方都贴 UB 的题不参与配对统计。"""
    n = 20
    ids = [f"n{i}" for i in range(n)]
    base = _stats(ids, [70.0] * n, [0.0] * n, [99.0] * n, "dev_select")
    cand = _stats(ids, [70.0] * n, [0.02] * n, [99.0] * n, "dev_select")
    from backend.solver_v2.rsi.gates import _paired_ci
    pair, count = _paired_ci(cand, base, "gap")
    assert count == 0 and pair == (0.0, 0.0, 0.0)


def test_gate_cases_v3_splits_dev_disjoint(monkeypatch):
    """dev 池按 crc32 奇偶确定性拆分：互不相交、总数不超过池。"""
    from backend.solver_v2.rsi import curriculum, gates

    dev_pool = [{"case_id": f"dev_{i}"} for i in range(96)]
    v3 = [{"case_id": f"v3_{i}"} for i in range(30)]

    def fake_loader(suite, niche, limit=4, ledger=None):
        if suite == "dev":
            return dev_pool[:limit]
        return v3[:limit]

    monkeypatch.setattr(curriculum, "load_cases_for_niche", fake_loader)
    out = gates.gate_cases_v3("general_standard")
    s = {c["case_id"] for c in out["dev_select"]}
    c = {c["case_id"] for c in out["dev_confirm"]}
    assert not (s & c)
    assert len(s) == 48 and len(c) == 48
    assert len(out["val_v3"]) == 30 and len(out["frozen_v3"]) == 30


def test_invalid_base_repaired_by_valid_candidate_promotes():
    """基线存在无效题而候选 100% 合法时，不得被 INVALID_HARD_RULE 永久锁死。"""
    cand, base = {}, {}
    for name in ("dev_select", "dev_confirm", "val_v3", "frozen_v3"):
        b, c = _suite(name, 48, d=(0.0, 0.0, 0.0), noise=(0.2, 0.2, 0.2))
        if name == "dev_select":
            b = SuiteStats(
                suite=name, case_ids=b.case_ids, utils=b.utils, gaps=b.gaps, rigids=b.rigids,
                valid_cases=47, case_count=48, hard_violations=1, starved_cases=0, inversion_cases=0,
            )
        base[name], cand[name] = b, c
    result = gate_decision_v2(cand, base)
    assert result.promoted is True
    assert result.dev_gain == "REPAIR_VALID"


def test_dual_select_gain_confirm_rigid_only_passes():
    """dev_select 同时满足 gap_ok 与 rigid_ok，dev_confirm 仅 rigid_ok 成立时应通过。"""
    cand, base = {}, {}
    for name in ("dev_select", "val_v3", "frozen_v3"):
        b, c = _suite(name, 48, d=(0.0, -2.0, 2.0), noise=(0.1, 0.3, 0.3))
        base[name], cand[name] = b, c
    b, c = _suite("dev_confirm", 48, d=(0.0, 0.0, 2.0), noise=(0.1, 1.5, 0.3))
    base["dev_confirm"], cand["dev_confirm"] = b, c
    result = gate_decision_v2(cand, base)
    assert result.promoted is True
    assert result.dev_gain == "RIGID_CI"
