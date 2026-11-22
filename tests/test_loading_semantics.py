"""装载语义规则编译：门封、区域、顺序、可减少、朝向。"""

from __future__ import annotations

from backend.solver_v2.constraints.semantic import (
    CargoPriority, LoadingPhase, OrientationMode, Optionality, SemanticZone,
    StackMode, compile_rule, compile_semantics, door_closure_skus, explain,
    sequence_buckets,
)
from tests.benchmark_suite import get_benchmark_case_1_14sku


def test_14sku_door_seal_rules():
    _, raw, _, _, _ = get_benchmark_case_1_14sku()
    rules, diags = compile_semantics(raw)
    by = {r.sku_id: r for r in rules}
    for sku in ("SKU-02", "SKU-03", "SKU-04", "SKU-14"):
        rule = by[sku]
        assert rule.door_closure is True
        assert rule.phase == LoadingPhase.DOOR_LAST
        assert rule.zone == SemanticZone.DOOR
        assert rule.is_door_seal
    assert by["SKU-14"].optionality == Optionality.OPTIONAL
    assert not diags
    assert set(door_closure_skus(rules)) == {"SKU-02", "SKU-03", "SKU-04", "SKU-14"}


def test_semantic_zones_and_options():
    rear = compile_rule({"sku": "R", "requirement": "最里面"})
    middle = compile_rule({"sku": "M", "requirement": "放中间"})
    optional = compile_rule({"sku": "O", "requirement": "可以减少点"})
    upright = compile_rule({"sku": "U", "requirement": "不可倒置"})
    no_top = compile_rule({"sku": "N", "requirement": "不可上压"})
    assert rear.phase == LoadingPhase.FIRST and rear.zone == SemanticZone.REAR
    assert middle.phase == LoadingPhase.MAIN and middle.zone == SemanticZone.MIDDLE
    assert optional.optionality == Optionality.OPTIONAL
    assert upright.orientation == OrientationMode.UPRIGHT_ONLY
    assert no_top.stack == StackMode.NO_TOP


def test_bare_door_word_does_not_infer_door_seal():
    rule = compile_rule({"sku": "X", "requirement": "门锁配件"})
    assert rule.door_closure is False
    assert rule.phase == LoadingPhase.MAIN


def test_conflicting_zone_is_reported_not_silently_resolved():
    rule = compile_rule({"sku": "C", "requirement": "封柜门且放最里面"})
    assert rule.zone == SemanticZone.DOOR
    assert any(d.startswith("ZONE_CONFLICT") for d in rule.diagnostics)


def test_sequence_buckets_door_last():
    rules = [
        compile_rule({"sku": "D", "requirement": "封柜门"}),
        compile_rule({"sku": "R", "requirement": "最里面"}),
        compile_rule({"sku": "M", "requirement": "放中间"}),
    ]
    buckets = sequence_buckets(rules)
    assert [r.sku_id for r in buckets[LoadingPhase.FIRST]] == ["R"]
    assert [r.sku_id for r in buckets[LoadingPhase.MAIN]] == ["M"]
    assert [r.sku_id for r in buckets[LoadingPhase.DOOR_LAST]] == ["D"]
    payload = explain(rules[0])
    assert payload["doorClosure"] is True
    assert payload["phase"] == "DOOR_LAST"
