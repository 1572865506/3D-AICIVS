"""P2 编辑事件存储 + 布局校验回归。"""

from __future__ import annotations

from pathlib import Path

from backend.feedback import EditStore, validate_layout

CONTAINER = {
    "code": "40HQ",
    "usable": {"L": 12.032, "W": 2.352, "H": 2.698},
    "maxPayloadKg": 26500,
}
CARGO = [{
    "sku": "A", "name": "测试箱", "w": 0.5, "d": 0.4, "h": 0.3,
    "weight": 10, "quantity": 2, "requirement": "",
}]


def _placement(x=0.0, y=0.0, z=0.0, sku="A"):
    return {
        "placement_id": f"p_{x}_{y}_{z}", "sku_id": sku,
        "x": x, "y": y, "z": z, "dx": 0.5, "dy": 0.4, "dz": 0.3,
        "weight_kg": 10, "orientation": "UPRIGHT_NORMAL",
    }


def test_validate_layout_accepts_non_overlapping_boxes():
    result = validate_layout(CONTAINER, CARGO, [_placement(0, 0, 0), _placement(0.6, 0, 0)])
    assert result["valid"] is True
    assert result["violationCount"] == 0


def test_validate_layout_rejects_overlap():
    result = validate_layout(CONTAINER, CARGO, [_placement(0, 0, 0), _placement(0.1, 0, 0)])
    assert result["valid"] is False
    assert result["violationCount"] >= 1


def test_edit_store_roundtrip_and_acceptance(tmp_path: Path):
    store = EditStore(str(tmp_path / "feedback.db"))
    try:
        event = store.add_event({
            "planId": "plan_1", "action": "move", "skuId": "A", "boxId": "p_1",
            "before": {"x": 0}, "after": {"x": 0.01}, "reason": "对齐门面",
            "operator": "tester",
        }, {"valid": True, "violationCount": 0})
        assert event["accepted"] is True
        assert event["plan_id"] == "plan_1"
        assert event["before"] == {"x": 0}
        rows = store.list_events("plan_1")
        assert len(rows) == 1
        rejected = store.add_event({
            "planId": "plan_1", "action": "move", "skuId": "A", "boxId": "p_1",
            "before": {"x": 0.01}, "after": {"x": 9.0},
        }, {"valid": False, "violationCount": 1})
        assert rejected["accepted"] is False
        assert len(store.list_events("plan_1")) == 2
    finally:
        store.close()


def test_feedback_routes_are_registered():
    src = Path(__file__).resolve().parents[1] / "backend" / "server.py"
    text = src.read_text(encoding="utf-8")
    assert "/api/v1/feedback/edits" in text
    assert "/api/v1/feedback/validate" in text
    assert "EDIT_STORE" in text


def test_manual_editor_contract_and_feedback_endpoint():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "/api/v1/feedback/edits" in editor
    assert "rawX" in editor and "rawY" in editor and "rawZ" in editor
    assert 'id="manual-edit-panel"' in index
    assert "toggleManualEdit" in index
    assert "manualEditNudge" in index


def test_edit_store_persists_context(tmp_path: Path):
    store = EditStore(str(tmp_path / "feedback.db"))
    try:
        event = store.add_event({
            "planId": "p2", "action": "move", "skuId": "A",
            "before": {"x": 0.0}, "after": {"x": 0.05},
            "context": {"manifestSkuCount": 15, "selectedSku": "A"},
        }, {"valid": True})
        assert event["context"]["manifestSkuCount"] == 15
    finally:
        store.close()


def test_build_edit_dataset_rows_delta():
    from scripts.build_edit_dataset import build_rows
    rows = build_rows([{
        "id": "e1", "plan_id": "p1", "action": "move", "sku_id": "A",
        "before": {"x": 0.0, "y": 0.0, "z": 0.0},
        "after": {"x": 0.05, "y": 0.0, "z": 0.02},
        "accepted": True, "validation": {"valid": True},
    }])
    assert rows[0]["delta"]["x"] == 0.05
    assert rows[0]["delta"]["z"] == 0.02
    assert rows[0]["accepted"] is True


def test_manual_editor_sends_context():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    assert "manifestSkuCount" in editor
    assert "context:" in editor


def test_manual_editor_supports_rotation_event():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "function rotate()" in editor
    assert "UPRIGHT_ROTATED" in editor or "_ROTATED" in editor
    assert "manualEditRotate" in index
    assert "旋转 90°" in index


def test_suggest_edits_only_returns_valid_candidates():
    from backend.feedback import suggest_edits
    placements = [_placement(0, 0, 0), _placement(0.6, 0, 0)]
    result = suggest_edits(CONTAINER, CARGO, placements, "p_0_0_0", step=0.05)
    assert result["enabled"] is True
    assert result["suggestions"]
    for sug in result["suggestions"]:
        assert sug["validation"]["valid"] is True


def test_suggest_edits_handles_missing_box():
    from backend.feedback import suggest_edits
    result = suggest_edits(CONTAINER, CARGO, [_placement(0, 0, 0)], "missing")
    assert result["enabled"] is False
    assert result["suggestions"] == []


def test_edit_suggestion_route_and_ui_contract():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    server = (root / "backend" / "server.py").read_text(encoding="utf-8")
    assert "/api/v1/feedback/suggest-edits" in editor
    assert "manualEditSuggest" in index
    assert "/api/v1/feedback/suggest-edits" in server


def test_manual_editor_supports_swap_event():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "markSwapSource" in editor
    assert "swapWithBoxId" in editor
    assert "manualEditSwapSource" in index
    assert "设为交换源" in index


def test_edit_store_summary_counts_actions_and_gates(tmp_path: Path):
    store = EditStore(str(tmp_path / "feedback.db"))
    try:
        store.add_event({"planId": "p", "action": "move"}, {"valid": True, "gateVerdict": "WARN"})
        store.add_event({"planId": "p", "action": "swap"}, {"valid": False, "gateVerdict": "REJECT"})
        summary = store.summary()
        assert summary["events"] == 2
        assert summary["accepted"] == 1
        assert summary["rejected"] == 1
        assert summary["actionCounts"] == {"move": 1, "swap": 1}
        assert summary["gateCounts"] == {"WARN": 1, "REJECT": 1}
    finally:
        store.close()


def test_feedback_summary_route_registered():
    root = Path(__file__).resolve().parents[1]
    text = (root / "backend" / "server.py").read_text(encoding="utf-8")
    assert "/api/v1/feedback/summary" in text


def test_plan_adoption_store_and_dataset_conversion(tmp_path: Path):
    store = EditStore(str(tmp_path / "feedback.db"))
    try:
        event = store.add_plan_feedback({
            "planId": "sol_x", "chosenPlanKey": "main",
            "recommendedPlanKey": "main",
            "plans": [{"key": "main", "utilization": 92.2, "recommended": True}],
            "manifestFeatures": {"skuCount": 15, "totalCbm": 72.6},
            "operator": "ui-adopt",
        })
        assert event["chosen_plan_key"] == "main"
        rows = store.list_plan_feedback()
        assert len(rows) == 1
        assert rows[0]["plans"][0]["key"] == "main"
    finally:
        store.close()


def test_adoption_records_feed_plan_ranker_dataset():
    from scripts.build_plan_ranking_dataset import adoption_to_records, build_rows
    records = adoption_to_records([{
        "id": "pf1", "plan_id": "sol", "chosen_plan_key": "main",
        "recommended_plan_key": "main",
        "plans": [
            {"key": "main", "utilization": 92.2, "recommended": True},
            {"key": "alt", "utilization": 90.0, "recommended": False},
        ],
        "manifestFeatures": {"skuCount": 15},
    }])
    rows = build_rows(records)
    assert len(rows) == 2
    assert next(r for r in rows if r["candidate_key"] == "main")["label"] == 1


def test_manual_editor_supports_delete_event():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "deleteSelected" in editor
    assert "deleteInfo" in editor
    assert "manualEditDelete" in index
    assert "删除" in index


def test_manual_editor_supports_add_event():
    root = Path(__file__).resolve().parents[1]
    editor = (root / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    index = (root / "index.html").read_text(encoding="utf-8")
    assert "addSelectedSku" in editor
    assert "addInfo" in editor
    assert "manualEditAdd" in index
    assert "manual-edit-add-sku" in index


def test_validate_layout_can_include_cavity_kpi():
    result = validate_layout(CONTAINER, CARGO, [_placement(0, 0, 0), _placement(0.6, 0, 0)],
                             include_cavity=True)
    assert isinstance(result.get("cavity"), dict)
    assert "totalM3" in result["cavity"]
    assert "abandonedM3" in result["cavity"]


def test_edit_session_stores_cavity_kpi(tmp_path: Path):
    store = EditStore(str(tmp_path / "feedback.db"))
    try:
        session = store.add_edit_session(
            {"planId": "p", "initialCavityTotal": 5.69, "initialCavityAbandoned": 1.7},
            {"valid": True, "utilizationPct": 93.0, "gateVerdict": "PASS",
             "cavity": {"totalM3": 2.0, "abandonedM3": 0.0}},
        )
        assert session["initial_cavity_total"] == 5.69
        assert session["final_cavity_total"] == 2.0
        assert session["final_cavity_abandoned"] == 0.0
    finally:
        store.close()
