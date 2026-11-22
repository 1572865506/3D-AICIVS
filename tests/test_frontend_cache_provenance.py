"""前端缓存契约：旧结果不得跨配置恢复，页面必须显示结果来源。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cache_requires_config_signature_and_new_schema():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "RESULT_SCHEMA_VERSION = 6" in html
    assert "RESULT_ENGINE_VERSION" in html
    assert "configSignature" in html
    assert "currentPackingConfigSignature" in html
    assert "丢弃配置不匹配的算柜缓存" in html


def test_frontend_displays_algorithm_provenance():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    assert 'id="ph-provenance"' in html
    assert "algorithm_provenance" in html
    assert "本次结果来源" in html
    assert "WSLS" in html
    assert "placementsByModel" in html
    assert "UnifiedSolver · 严格 A（生产）" in html
