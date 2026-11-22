"""运营后台反馈看板契约。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_admin_feedback_nav_and_view():
    admin = (ROOT / "admin.html").read_text(encoding="utf-8")
    views = (ROOT / "frontend" / "src" / "admin" / "views.js").read_text(encoding="utf-8")
    app = (ROOT / "frontend" / "src" / "admin" / "app.js").read_text(encoding="utf-8")
    api = (ROOT / "frontend" / "src" / "admin" / "api.js").read_text(encoding="utf-8")
    assert 'data-nav="feedback"' in admin
    assert "function feedback(" in views
    assert "feedback: '反馈数据'" in app
    assert "feedbackSummary" in api
    assert "feedbackSessions" in api
