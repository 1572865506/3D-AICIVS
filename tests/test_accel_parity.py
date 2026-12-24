"""P3a 加速核一致性：Rust `ems_place` / `CommitState.commit_block` 与纯 Python 逐位等价。"""
import hashlib
import json
import os
import random

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine import _accel
from backend.solver_v2.engine._accel import accel_info, get_backend, reset_backend
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import PlacementState, solve_v2_construct
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.rsi.case_synth import synthesize_niche_case
from backend.solver_v2.rsi.genome import NICHES, build_seed_genomes

CASE = {
    "case_id": "tiny_accel", "family": "tiny", "seed": 1,
    "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
    "manifest": [
        {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
         "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
        {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
         "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
    ],
}


def _random_scene(seed: int):
    rng = random.Random(seed)
    spaces = []
    for _ in range(6):
        x0, y0, z0 = rng.uniform(0, 3.0), rng.uniform(0, 1.2), rng.uniform(0, 1.2)
        spaces.append((x0, y0, z0, x0 + rng.uniform(0.2, 1.6), y0 + rng.uniform(0.1, 0.9), z0 + rng.uniform(0.1, 0.9)))
    boxes = []
    for _ in range(5):
        x0, y0, z0 = rng.uniform(0, 2.5), rng.uniform(0, 1.0), rng.uniform(0, 1.0)
        boxes.append((x0, y0, z0, x0 + rng.uniform(0.15, 1.0), y0 + rng.uniform(0.1, 0.7), z0 + rng.uniform(0.1, 0.7)))
    return spaces, boxes


def test_accel_env_switch():
    reset_backend()
    os.environ["AICIVS_ACCEL"] = "off"
    reset_backend()
    assert accel_info()["enabled"] is False
    assert "forced" in accel_info()["backend"]
    os.environ.pop("AICIVS_ACCEL", None)
    reset_backend()


def test_ems_place_bitwise_parity():
    backend = get_backend()
    if backend is None:
        pytest.skip("aicivs_core 未编译：跳过 Rust/Python 逐位对照")
    for seed in range(5):
        spaces, boxes = _random_scene(seed)
        py = EMSSet(5.9, 2.35, 2.39, spaces=[EMS(*s) for s in spaces], max_spaces=24)
        rust = EMSSet(5.9, 2.35, 2.39, spaces=[EMS(*s) for s in spaces], max_spaces=24)
        for box in boxes:
            py._place_py(EMS(*box), min_dim=0.25)
            new_spaces, pruned_delta = backend.ems_place(
                [tuple(s) for s in rust.spaces], tuple(box), 0.25, 0.0, 24)
            rust.spaces = [EMS(*t) for t in new_spaces]
            rust.pruned_dead_vol += float(pruned_delta)
        assert [tuple(s) for s in py.spaces] == [tuple(s) for s in rust.spaces]
        assert py.pruned_dead_vol == pytest.approx(rust.pruned_dead_vol, abs=1e-9)


def _solve_digest() -> str:
    container = InputAdapter.parse_container(CASE["container"])
    skus = InputAdapter.parse_cargo_list(CASE["manifest"])
    genome = build_seed_genomes()["general_standard"]
    route = genome.to_route_plan(budget_s=1.0)
    placements = solve_v2_construct(
        container, skus, budget_s=1.0, seed=42,
        options={"route_plan": route,
                 "exec_budget": ExecutionBudget(max_steps=6000, deterministic=True)},
    )
    payload = [
        [p.sku_id, round(p.min_x, 6), round(p.min_y, 6), round(p.min_z, 6), p.orientation.dx, p.orientation.dy, p.orientation.dz]
        for p in placements
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def test_full_solve_digest_identical_with_accel_toggle():
    os.environ["AICIVS_ACCEL"] = "off"
    reset_backend()
    digest_off = _solve_digest()
    os.environ.pop("AICIVS_ACCEL", None)
    reset_backend()
    digest_auto = _solve_digest()
    assert digest_off == digest_auto
    if get_backend() is None:
        pytest.skip("aicivs_core 未编译：已校验纯 Python 回退路径方案哈希一致")


def _make_state(case):
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    return PlacementState(container, {s.sku_id: s for s in skus},
                          {s.sku_id: int(s.quantity.required) for s in skus})


def _candidate_blocks(state, per_ems: int = 4):
    out = []
    for ems in state.ems.candidates(k=3, strategy="xzy"):
        blocks = gen_blocks(
            state.remaining, ems, state.container, state.placements, sku_map=state.sku_map,
            max_blocks=6, used_weight=state.weight, rank_mode="volume",
            enable_composite=True, allow_elastic=False,
            placed_counts=state.placed_counts, strict_tipping=True,
        )
        out.extend((ems, blk) for blk in list(blocks)[:per_ems])
    return out


def _meta_fingerprint(state):
    return [
        (round(m.x0, 6), round(m.y0, 6), round(m.z0, 6), round(m.x1, 6), round(m.y1, 6),
         round(m.z1, 6), round(m.weight, 6), int(m.layer_idx), round(m.top_load, 6), m.sku_id)
        for m in state.metas
    ]


def test_commit_block_accel_matches_python_bitwise():
    """CommitState.commit_block 与 _try_commit_block_py 在随机对局上逐位一致。"""
    backend = get_backend()
    if backend is None or not hasattr(backend, "CommitState"):
        pytest.skip("aicivs_core 未编译 commit 核：跳过")
    case = synthesize_niche_case("general_standard", 9001)
    st_acc = _make_state(case)
    st_py = st_acc.clone()
    st_py._accel_backend = False  # 强制纯 Python 参考实现
    steps = 0
    while steps < 40:
        pairs = _candidate_blocks(st_acc)
        if not pairs:
            break
        progressed = False
        for ems, block in pairs:
            got_acc = st_acc.try_commit_block(ems, block, strict_tipping=True)
            got_py = st_py.try_commit_block(ems, block, strict_tipping=True)
            assert got_acc == got_py, f"第 {steps} 步提交决策不一致"
            if got_acc:
                assert _meta_fingerprint(st_acc) == _meta_fingerprint(st_py)
                assert [round(p.min_x, 6) for p in st_acc.placements] == \
                       [round(p.min_x, 6) for p in st_py.placements]
                assert [p.sku_id for p in st_acc.placements] == [p.sku_id for p in st_py.placements]
                steps += 1
                progressed = True
                break
        if not progressed:
            break
    assert steps > 0, "随机对局未产生任何成功提交，测试无效"


@pytest.mark.parametrize("niche", NICHES)
def test_full_solve_digest_identical_for_each_niche(niche):
    """6 大场景整解 placements 哈希在加速开/关下完全一致。"""
    case = synthesize_niche_case(niche, 9000 + NICHES.index(niche))
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    genome = build_seed_genomes()[niche]
    route = genome.to_route_plan(budget_s=0.8)

    def _digest():
        placements = solve_v2_construct(
            container, skus, budget_s=0.8, seed=42,
            options={"route_plan": route,
                     "exec_budget": ExecutionBudget(max_steps=6000, deterministic=True)},
        )
        payload = [
            [p.sku_id, round(p.min_x, 6), round(p.min_y, 6), round(p.min_z, 6),
             p.orientation.dx, p.orientation.dy, p.orientation.dz]
            for p in placements
        ]
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    os.environ["AICIVS_ACCEL"] = "off"
    reset_backend()
    digest_off = _digest()
    os.environ.pop("AICIVS_ACCEL", None)
    reset_backend()
    digest_auto = _digest()
    assert digest_off == digest_auto, f"{niche} 加速开/关整解哈希不一致"


def test_ems_place_truncation_parity_with_python_rounding():
    """max_spaces 均衡截断（半最大体积+半靠内靠底）与 pruned_dead_vol 必须与 Python 逐位一致。"""
    backend = get_backend()
    if backend is None:
        pytest.skip("aicivs_core 未编译：跳过")
    rng = random.Random(2026)
    for _ in range(300):
        spaces = []
        for _ in range(rng.randint(3, 12)):
            x0 = round(rng.uniform(0, 4.0), 3)
            y0 = round(rng.uniform(0, 1.5), 3)
            z0 = round(rng.uniform(0, 1.5), 3)
            spaces.append(EMS(x0, y0, z0, x0 + round(rng.uniform(0.05, 1.2), 3),
                             y0 + round(rng.uniform(0.05, 0.8), 3),
                             z0 + round(rng.uniform(0.05, 0.8), 3)))
        box = EMS(round(rng.uniform(0, 3.0), 3), round(rng.uniform(0, 1.2), 3),
                  round(rng.uniform(0, 1.2), 3), round(rng.uniform(0, 3.0), 3),
                  round(rng.uniform(0, 1.2), 3), round(rng.uniform(0, 1.2), 3))
        px = EMSSet(6.0, 2.4, 2.4, spaces=list(spaces), max_spaces=6)
        pr = EMSSet(6.0, 2.4, 2.4, spaces=list(spaces), max_spaces=6)
        px._place_py(box, min_dim=0.2)
        new_spaces, pruned_delta = backend.ems_place(
            [tuple(s) for s in pr.spaces], tuple(box), 0.2, 0.0, 6)
        pr.spaces = [EMS(*t) for t in new_spaces]
        pr.pruned_dead_vol += float(pruned_delta)
        assert [tuple(s) for s in px.spaces] == [tuple(s) for s in pr.spaces]
        assert px.pruned_dead_vol == pytest.approx(pr.pruned_dead_vol, abs=1e-9)


def test_ems_place_accel_pruned_dead_vol_wiring(monkeypatch):
    """无 Rust 工具链时亦校验 EMSSet.place 正确累加加速核返回的 pruned_dead_vol 增量。"""
    class _FakeAccel:
        @staticmethod
        def ems_place(spaces, box6, min_dim=1e-3, min_vol=0.0, max_spaces=0):
            ref = EMSSet(6.0, 2.4, 2.4, spaces=[EMS(*s) for s in spaces], max_spaces=max_spaces or 360)
            ref._place_py(EMS(*box6), min_dim=min_dim, min_vol=min_vol)
            return [tuple(s) for s in ref.spaces], ref.pruned_dead_vol

    monkeypatch.setattr("backend.solver_v2.engine.ems.get_backend", lambda: _FakeAccel)
    es = EMSSet(5.9, 2.35, 2.39, max_spaces=24)
    es.place(EMS(0.25, 0.0, 0.0, 1.25, 1.0, 1.0), min_dim=0.5)
    ref = EMSSet(5.9, 2.35, 2.39, max_spaces=24)
    ref._place_py(EMS(0.25, 0.0, 0.0, 1.25, 1.0, 1.0), min_dim=0.5)
    assert es.spaces == ref.spaces
    assert es.pruned_dead_vol == pytest.approx(ref.pruned_dead_vol, abs=1e-12)
    assert es.pruned_dead_vol > 0.0
