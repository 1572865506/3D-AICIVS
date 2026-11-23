"""渐进式推演前端契约：受控开关、轮询、快照覆盖、最终回退。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_progressive_frontend_contract():
    client = (ROOT / "frontend" / "src" / "backendSwitch.js").read_text(encoding="utf-8")
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "calculateProgressive" in client
    assert "/loading/jobs/progressive" in client
    assert "/progress?cursor=" in client
    assert "hud-progressive-toggle" in html
    assert "renderProgressSnapshot" in html
    assert "progressGeneration" in html
    assert "PROGRESS_CARGO" in html
