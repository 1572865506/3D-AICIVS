"""回归测试：多层递归承重传递、生产步数动态缩放与空柜安全兜底。"""
import json
from pathlib import Path

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import PlacementContext
from backend.solver_v2.engine.blocks import BlockItemSpec, CandidateBlock
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.engine.ems import EMS
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.facade import solve_rsi_plan
from backend.solver_v2.rsi.ledger import RSILedger


def _single_block(sku):
    ori = sku.orientation_policy.get_legal_orientations(sku.box, PlacementContext.MAIN_WALL)[0]
    item = BlockItemSpec(sku.sku_id, ori, 0.0, 0.0, 0.0, PlacementContext.MAIN_WALL)
    return CandidateBlock(
        dx=ori.dx, dy=ori.dy, dz=ori.dz,
        items=(item,), sku_counts=((sku.sku_id, 1),),
        volume=ori.dx * ori.dy * ori.dz, fill_ratio=1.0,
        has_rigid=True, total_weight=sku.weight_kg,
        is_composite=False, tipping_safe=True, is_top_cap=False, stop_key=0,
    )


def test_multilayer_bearing_propagation_blocks_third_layer():
    """底层 max_bearing=30kg、单箱 20kg：第 2 层允许（压 20kg），第 3 层必须在落位前被拒（压 40kg）。"""
    container = InputAdapter.parse_container(
        {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "HEAVY_BOX", "name": "Heavy",
            "dimensions": {"length": 0.5, "width": 0.5, "height": 0.5},
            "weightKg": 20.0, "quantity": 4, "isElastic": False, "maxBearingKg": 30.0,
        }
    ])
    sku = skus[0]
    state = PlacementState(container, {sku.sku_id: sku}, {sku.sku_id: 4})
    blk = _single_block(sku)

    assert state.try_commit_block(EMS(0.0, 0.0, 0.0, 0.5, 0.5, 0.5), blk, exact_origin=True) is True
    assert state.try_commit_block(EMS(0.0, 0.0, 0.5, 0.5, 0.5, 1.0), blk, exact_origin=True) is True
    # 第 3 层压在第 2 层上，经第 2 层传递给第 1 层总计 40kg > 30kg，必须被拒
    assert state.try_commit_block(EMS(0.0, 0.0, 1.0, 0.5, 0.5, 1.5), blk, exact_origin=True) is False
    report = validate_plan_hard_constraints(container, state.placements, skus)
    assert report.is_valid and report.total_hard_violations == 0


def test_facade_scales_steps_for_large_manifest_and_budget(tmp_path: Path):
    """大批量货单与更长挂钟预算不得被小单 P25 标定步数死锁截断。"""
    (tmp_path / "budget_calibration.json").write_text(
        json.dumps({"prod_equiv_steps": 1200, "budget_s": 10.0}), encoding="utf-8"
    )
    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    container = InputAdapter.parse_container(
        {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "BULK", "name": "Bulk",
            "dimensions": {"length": 0.4, "width": 0.3, "height": 0.3},
            "weightKg": 5.0, "quantity": 200, "isElastic": False, "requirement": "",
        }
    ])
    plan = solve_rsi_plan(
        container, skus, budget_s=20.0, seed=42, archive=archive,
        options={"record_hard_cases": False},
    )
    ledger.close()
    assert plan.metadata["max_steps"] == 32000
    assert plan.score.is_valid
    assert plan.score.placed_count > 0


def test_facade_triggers_legacy_guard_on_empty_plan(tmp_path: Path, monkeypatch):
    """有货却返回空放置列表时，facade 必须触发 legacy_guard 兜底，不能吐出 0% 空柜。"""
    import backend.solver_v2.rsi.facade as facade_mod

    monkeypatch.setattr(facade_mod, "solve_v2_construct", lambda *a, **kw: [])
    ledger = RSILedger(tmp_path / "ledger.db")
    archive = MAPElitesArchive(data_dir=tmp_path, ledger=ledger)
    container = InputAdapter.parse_container(
        {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "A", "name": "A",
            "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
            "weightKg": 12.0, "quantity": 6, "isElastic": False, "requirement": "",
        }
    ])
    plan = solve_rsi_plan(
        container, skus, budget_s=2.0, seed=42, archive=archive,
        options={"record_hard_cases": False},
    )
    ledger.close()
    assert plan.metadata["selected_engine"] == "legacy_guard"
    assert plan.score.placed_count == 6
    assert plan.score.is_valid


def test_blocks_avoid_full_length_single_column_wall_in_wide_ems():
    """宽敞主空间内不得生成拉通整柜 X 轴的 ny=1 超长单面纵墙块。"""
    from backend.solver_v2.engine.blocks import gen_blocks

    container = InputAdapter.parse_container(
        {"code": "40HQ", "inner": {"x": 12.03, "y": 2.35, "z": 2.69}, "maxPayloadKg": 28600}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "BOX", "name": "Box",
            "dimensions": {"length": 0.5, "width": 0.4, "height": 0.4},
            "weightKg": 2.0, "quantity": 500, "isElastic": False, "requirement": "",
        }
    ])
    wide_ems = EMS(0.0, 0.0, 0.0, 10.0, 2.35, 2.69)
    blks = gen_blocks(
        {"BOX": 500}, wide_ems, container, [],
        sku_map={"BOX": skus[0]}, max_blocks=20, used_weight=0.0, rank_mode="volume",
    )
    # 任何单列(dy <= 0.55m)候选块不得在宽敞主空间里拉长超过 2 排(>1.1m)
    for b in blks:
        if b.dy <= 0.55:
            assert b.dx <= 1.1 + 1e-4


def test_gap_fill_uses_support_surface_anchors_on_overhanging_ems():
    """上层 EMS 角落悬空时，gap_fill_state 应自动对齐实体箱顶锚点完成补填。"""
    from backend.solver_v2.engine.lns import gap_fill_state

    container = InputAdapter.parse_container(
        {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "LOW", "name": "Low",
            "dimensions": {"length": 1.0, "width": 1.0, "height": 0.4},
            "weightKg": 20.0, "quantity": 1, "isElastic": False, "requirement": "",
        },
        {
            "sku": "TALL", "name": "Tall",
            "dimensions": {"length": 1.0, "width": 1.0, "height": 0.8},
            "weightKg": 20.0, "quantity": 1, "isElastic": False, "requirement": "",
        },
        {
            "sku": "TOP", "name": "Top",
            "dimensions": {"length": 0.5, "width": 0.5, "height": 0.4},
            "weightKg": 5.0, "quantity": 2, "isElastic": False, "requirement": "",
        },
    ])
    smap = {s.sku_id: s for s in skus}
    state = PlacementState(container, smap, {"LOW": 1, "TALL": 1, "TOP": 2})
    # LOW 放 (0,0,0) 高 0.4，TALL 放 (1,0,0) 高 0.8 -> z0=0.8 的 EMS 从 x0=0 起悬空在 LOW 上方
    assert state.try_commit_block(EMS(0.0, 0.0, 0.0, 1.0, 1.0, 0.4), _single_block(smap["LOW"]), exact_origin=True)
    assert state.try_commit_block(EMS(1.0, 0.0, 0.0, 2.0, 1.0, 0.8), _single_block(smap["TALL"]), exact_origin=True)
    # 强制把 z0=0.8 的 EMS 设为覆盖 x=[0, 2]（角落 x=0 悬空，实底在 x=[1, 2]）
    state.ems.spaces = [EMS(0.0, 0.0, 0.8, 2.0, 1.0, 2.39)]
    added = gap_fill_state(state, strict_tipping=True, max_steps=10)
    assert added == 2
    rep = validate_plan_hard_constraints(container, state.placements, skus)
    assert rep.is_valid and rep.total_hard_violations == 0


def test_transverse_wall_preferred_over_longitudinal_split():
    """宽敞主空间内，wall 排序应优先选择铺满 Y 宽的横向整墙，而非窄 Y 长 X 纵条。"""
    from backend.solver_v2.engine.blocks import gen_blocks

    container = InputAdapter.parse_container(
        {"code": "40HQ", "inner": {"x": 12.03, "y": 2.35, "z": 2.69}, "maxPayloadKg": 28600}
    )
    skus = InputAdapter.parse_cargo_list([
        {
            "sku": "STD", "name": "Std",
            "dimensions": {"length": 0.6, "width": 0.45, "height": 0.45},
            "weightKg": 8.0, "quantity": 40, "isElastic": False, "requirement": "",
        }
    ])
    ems = EMS(0.0, 0.0, 0.0, 8.0, 2.35, 2.69)
    blks = gen_blocks(
        {"STD": 40}, ems, container, [],
        sku_map={"STD": skus[0]}, max_blocks=10, used_weight=0.0, rank_mode="wall",
    )
    assert blks, "应生成候选块"
    top = blks[0]
    # 排第一的候选块应当铺满大部分 Y 宽（横向成墙），而不是窄宽拉长 X
    assert top.dy >= 2.0, f"期望横向整墙 dy>=2.0m，实际 dx={top.dx:.2f}, dy={top.dy:.2f}, dz={top.dz:.2f}"


