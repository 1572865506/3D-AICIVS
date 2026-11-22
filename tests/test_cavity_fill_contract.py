"""空腔治理 UI 契约：诊断→填腔→人工编辑→门禁。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cavity_governance_ui_contract():
    index = (ROOT / "index.html").read_text(encoding="utf-8")
    editor = (ROOT / "frontend" / "src" / "manualEditor.js").read_text(encoding="utf-8")
    assert "空腔诊断" in index
    assert "目标 ≤" in index
    assert "fillCavity" in index
    assert "addSelectedSkuAt" in editor
    assert "填腔" in index
