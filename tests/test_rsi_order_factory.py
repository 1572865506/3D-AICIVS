"""虚拟货单工厂测试：客户视角生成、可复现、物理合理、不向自家题库妥协。

方法论红线（本文件重点守护）：
- 工厂**不得**按 RSI 的 6 个场景阈值反向定制数据。若模型适应不了真实结构，
  那是模型与考题设计的问题，不能靠把数据改简单来掩盖。
"""
from backend.solver_v2.rsi import order_factory
from backend.solver_v2.rsi.order_factory import (
    BLIND_SEED_RANGE,
    TRAIN_SEED_RANGE,
    coverage_report,
    generate_batch,
    generate_order,
    score_case,
)
from backend.solver_v2.rsi.order_spec import SHIPPER_PROFILES


def test_same_seed_is_reproducible():
    assert generate_order(20001) == generate_order(20001), "同 seed 必须逐字节一致"


def test_no_niche_targeted_generation_api():
    """红线：不允许存在"指定生成某场景"的入口（那等于用考题定义客户）。"""
    assert not hasattr(order_factory, "generate_for_niche")
    assert not hasattr(order_factory, "NICHE_KNOBS")


def test_generated_cases_are_physically_usable():
    for seed in range(20000, 20040):
        case = generate_order(seed)
        scored = score_case(case)
        assert scored["sku_count"] >= 1
        assert 0.0 < scored["volume_ratio"] <= 2.1, f"货量比异常: {scored}"
        assert 0.0 < scored["ub_util_pct"] <= 100.0
        assert (case.get("meta") or {}).get("profile") in SHIPPER_PROFILES


def test_all_shipper_profiles_appear():
    covers = {c["meta"]["profile"] for c in generate_batch(200, seed_base=TRAIN_SEED_RANGE[0])}
    assert covers == set(SHIPPER_PROFILES), f"画像覆盖不全: {sorted(set(SHIPPER_PROFILES) - covers)}"


def test_niche_distribution_emerges_naturally():
    """场景分布应是生成的**结果**，且不能单一化（否则门槛判定就是失真的）。"""
    rep = coverage_report(generate_batch(200, seed_base=TRAIN_SEED_RANGE[0]))
    niches = rep["niches_natural"]
    assert len(niches) >= 4, f"自然场景过于单一: {niches}"
    assert max(niches.values()) / rep["cases"] < 0.75, f"单一场景占比过高: {niches}"


def test_coverage_beats_old_suite_blind_spots():
    """回归：旧题库载重瓶颈 0 题、UB<=60 难题 0 题，工厂必须自然补上这两类。"""
    rep = coverage_report(generate_batch(200, seed_base=TRAIN_SEED_RANGE[0]))
    assert rep["weight_bound_cases"] >= 5, f"载重瓶颈题太少: {rep['binding']}"
    assert rep["hard_cases_ub_le_60"] >= 10, "缺少真正难装的题"
    assert rep["volume_ratio"]["min"] < 0.6 and rep["volume_ratio"]["max"] > 1.4
    assert rep["density_kg_m3"]["min"] < 200 and rep["density_kg_m3"]["max"] > 800


def test_seed_ranges_are_disjoint_and_enforced():
    assert TRAIN_SEED_RANGE[1] < BLIND_SEED_RANGE[0]
    generate_batch(3, seed_base=TRAIN_SEED_RANGE[0])
    generate_batch(3, seed_base=BLIND_SEED_RANGE[0], span=BLIND_SEED_RANGE)
    try:
        generate_batch(5, seed_base=BLIND_SEED_RANGE[1], span=BLIND_SEED_RANGE)
    except ValueError:
        pass
    else:
        raise AssertionError("越界种子未被拦截")


def test_door_buffer_is_small_and_case_is_solvable():
    """回归：封门件曾复制主货（5m 型材），导致整张门区货单一箱都放不进去。"""
    from backend.solver_v2.api.adapter import InputAdapter
    from backend.solver_v2.engine.construct import solve_v2_construct

    case = None
    for seed in range(20000, 20200):
        cand = generate_order(seed)
        if any("DOOR" in str(m.get("sku")) for m in cand["manifest"]):
            case = cand
            break
    assert case is not None, "200 张里没有任何带封门件的货单，画像概率失真"

    door = [m for m in case["manifest"] if "DOOR" in str(m.get("sku"))][0]
    assert max(door["dimensions"].values()) <= 0.60, f"封门件过大: {door['dimensions']}"

    cspec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    placements = solve_v2_construct(cspec, skus, budget_s=2.5, seed=42)
    assert len(placements) > 0, "带封门件的虚拟货单必须能真正装进东西"


def test_virtual_pool_has_40plus_per_niche(tmp_path):
    """训练入口要求：每个场景的 dev 题池必须 ≥40 道（旧口径只有 4 道）。"""
    from backend.solver_v2.rsi.virtual_pool import bin_by_niche, ensure_pool, read_pool

    manifest = ensure_pool(tmp_path, split="train", per_niche=12)
    cases = read_pool(tmp_path, "train")
    assert cases, "题库未落盘"
    assert manifest["seed_range"] == list(TRAIN_SEED_RANGE)
    bins = bin_by_niche(cases)
    assert len(bins) == 6, f"题库没有覆盖全部 6 个场景: {sorted(bins)}"
    assert all(len(v) >= 12 for v in bins.values())


def test_virtual_pool_reuses_existing_cases(tmp_path):
    """已有题库必须复用，不得每次重建——否则历史评测失去可比性。"""
    from backend.solver_v2.rsi.virtual_pool import ensure_pool, pool_path

    first = ensure_pool(tmp_path, split="train", per_niche=6)
    body = pool_path(tmp_path, "train").read_text(encoding="utf-8")
    second = ensure_pool(tmp_path, split="train", per_niche=6)
    assert pool_path(tmp_path, "train").read_text(encoding="utf-8") == body
    assert first["generated_at"] == second["generated_at"]


def test_pool_profile_mix_is_not_skewed(tmp_path):
    """回归：按 case_id 字母序截断会让 consumer_goods 挤掉电商小件，画像严重偏斜。"""
    from backend.solver_v2.rsi.virtual_pool import ensure_pool, read_pool
    from backend.solver_v2.rsi.order_factory import score_case
    from backend.solver_v2.rsi.order_spec import SHIPPER_PROFILES

    ensure_pool(tmp_path, split="train", per_niche=12)
    cases = read_pool(tmp_path, "train")
    profiles = {}
    for c in cases:
        p = str(score_case(c)["profile"])
        profiles[p] = profiles.get(p, 0) + 1
    assert len(profiles) >= 6, f"画像覆盖过窄: {profiles}"
    assert max(profiles.values()) / len(cases) < 0.45, f"单一画像占比过高: {profiles}"


def test_sandbox_baseline_uses_same_case_limit_as_candidate(monkeypatch):
    """回归：候选走沙盒 12 题、基线走 40 题时比较无效，导致误晋升/误淘汰。"""
    from backend.solver_v2.rsi import evolver as ev
    from backend.solver_v2.rsi import gates as g
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.ledger import RSILedger
    from backend.solver_v2.rsi.registry import OperatorRegistry
    import tempfile
    from pathlib import Path

    tmp = Path(tempfile.mkdtemp())
    ledger = RSILedger(tmp / "ledger.db")
    registry = OperatorRegistry(data_dir=tmp)
    archive = MAPElitesArchive(data_dir=tmp, ledger=ledger)
    evaluator = ev.CodeEvolver(archive, registry, ledger)
    parent = archive.get_genome_for_niche("general_standard")

    seen = {}

    def fake_gate_cases(niche, led):
        big = [{"case_id": f"c{i}"} for i in range(40)]
        seen["gate_cases_dev"] = len(big)
        return {"dev": big, "val": big[:3], "frozen_v2": big[:6]}

    import backend.solver_v2.rsi.evolver as evmod
    monkeypatch.setattr(evmod, "gate_cases", fake_gate_cases)

    class _FakeEval:
        def __init__(self, **kw): pass
        def evaluate_many(self, pairs, max_steps=None, budget_s=None):
            from backend.solver_v2.rsi.gates import SuiteStats
            out = []
            for _g, cases in pairs:
                seen.setdefault("baseline_cases", []).append(len(cases))
                recs = [{"case_id": c["case_id"], "utilization_pct": 80.0, "gap_to_ub_pct": 20.0,
                         "rigid_fulfillment_pct": 95.0, "is_valid": True, "hard_violations": 0,
                         "starved_rigid_count": 0, "priority_inversion": False} for c in cases]
                out.append((recs, SuiteStats.from_records("x", recs)))
            return out
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(evmod, "ParallelEvaluator", _FakeEval)
    evaluator._baseline_suites("general_standard", parent, max_steps=1000, limits={"dev": 12})
    assert seen["baseline_cases"][0] == 12, "基线 dev 必须与候选沙盒同为 12 题"
    ledger.close()
