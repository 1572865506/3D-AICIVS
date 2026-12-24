"""W6.3 失败模式分类。"""
from types import SimpleNamespace

from backend.solver_v2.rsi.failure_modes import classify_failure

CONTAINER = SimpleNamespace(Lx=5.9, Ly=2.35, Lz=2.39, volume=33.0,
                            max_payload_kg=28000.0)


def _sku(sku_id, qty=2, rigid=True, dims=(0.6, 0.4, 0.4), weight=10.0):
    return SimpleNamespace(sku_id=sku_id,
                           quantity=SimpleNamespace(required=qty, is_elastic=not rigid),
                           box=SimpleNamespace(x=dims[0], y=dims[1], z=dims[2]),
                           weight_kg=weight)


def _place(sku_id, volume=0.096, weight=10.0):
    return SimpleNamespace(sku_id=sku_id, volume=volume, weight_kg=weight)


def test_zero_place_wins():
    assert classify_failure(CONTAINER, [_sku("A")], []) == "ZERO_PLACE"


def test_rigid_starved():
    skus = [_sku("A", qty=3)]
    assert classify_failure(CONTAINER, skus, [_place("A")]) == "RIGID_STARVED"


def test_door_seal_failure():
    report = SimpleNamespace(total_hard_violations=1, reasons=("封门区未封闭",))
    assert classify_failure(CONTAINER, [_sku("A", qty=2)], [_place("A"), _place("A")],
                            report) == "DOOR_SEAL_FAIL"


def test_long_item():
    skus = [_sku("L", qty=2, rigid=False, dims=(9.0, 0.4, 0.4))]
    assert classify_failure(CONTAINER, skus, []) == "ZERO_PLACE"
    assert classify_failure(CONTAINER, skus, [_place("L", volume=1.0)]) == "LONG_ITEM"
    # 合法但难装的超长型材（>= 0.6 * inner_max 且未装完）也应归类为 LONG_ITEM
    legal_long = [_sku("LL", qty=2, rigid=False, dims=(4.0, 0.4, 0.4))]
    assert classify_failure(CONTAINER, legal_long, [_place("LL", volume=0.64)]) == "LONG_ITEM"


def test_weight_bound():
    skus = [_sku("A", qty=2, weight=14000.0)]
    placements = [_place("A", volume=1.0, weight=14000.0),
                  _place("A", volume=1.0, weight=14000.0)]
    assert classify_failure(CONTAINER, skus, placements) == "WEIGHT_BOUND"


def test_low_util_by_p90():
    skus = [_sku("A", qty=1)]
    assert classify_failure(CONTAINER, skus, [_place("A")], gap_pct=15.0,
                            p90_gap=12.0) == "LOW_UTIL"


def test_ledger_failure_mode_counts(tmp_path):
    import json
    from backend.solver_v2.rsi.ledger import RSILedger

    ledger = RSILedger(tmp_path / "ledger.db")
    for i, mode in enumerate(("RIGID_STARVED", "RIGID_STARVED", "LOW_UTIL")):
        ledger.upsert_hard_case({
            "case_id": f"h{i}", "niche": "general_standard", "source": "test",
            "container_code": "20GP", "sku_count": 2, "ub_util_pct": 90.0,
            "achieved_util_pct": 60.0, "gap_to_ub_pct": 30.0, "rigid_pct": 50.0,
            "binding": "volume",
            "case_data": {"failure_mode": mode},
        })
    counts = ledger.count_failure_modes()
    assert counts == {"RIGID_STARVED": 2, "LOW_UTIL": 1}
    ledger.close()
