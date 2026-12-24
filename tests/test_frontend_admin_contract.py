"""运营后台前端静态契约：独立页面、后台 API 路径、关键操作与静态白名单。"""

import os

from backend.api.security import ALLOWED_EXACT, is_allowed_static_path

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN_HTML = os.path.join(PROJECT_ROOT, "admin.html")
ADMIN_SRC = os.path.join(PROJECT_ROOT, "frontend", "src", "admin")


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


class TestAdminFrontendContract:
    def test_admin_page_and_assets_exist(self):
        for name in ("admin.html",):
            assert os.path.isfile(os.path.join(PROJECT_ROOT, name))
        for name in ("admin.css", "api.js", "views.js", "app.js"):
            assert os.path.isfile(os.path.join(ADMIN_SRC, name))

    def test_admin_page_loads_modules(self):
        html = _read(ADMIN_HTML)
        for token in (
            "/frontend/src/admin/admin.css",
            "/frontend/src/admin/api.js",
            "/frontend/src/admin/views.js",
            "/frontend/src/admin/app.js",
            'id="admin-login"',
            'id="admin-app"',
            'id="view-root"',
            'id="modal-root"',
        ):
            assert token in html, f"缺少后台页面契约: {token}"

    def test_admin_api_client_contract(self):
        src = _read(os.path.join(ADMIN_SRC, "api.js"))
        for token in (
            "/api/v1/admin",
            "/api/v1/auth/login",
            "aicivs_admin_jwt",
            "Authorization",
            "revokeShare",
            "payOrder",
        ):
            assert token in src, f"缺少后台 API 契约: {token}"

    def test_admin_views_expose_management_actions(self):
        src = _read(os.path.join(ADMIN_SRC, "views.js"))
        for token in (
            'data-action="save-plan"',
            'data-action="toggle-status"',
            'data-action="adjust-credits"',
            'data-action="reset-password"',
            'data-action="pay-order"',
            'data-action="revoke-key"',
            'data-action="revoke-share"',
            "本月配额",
            "审计日志",
        ):
            assert token in src, f"缺少后台操作契约: {token}"

    def test_admin_reuses_frontend_design_tokens(self):
        css = _read(os.path.join(ADMIN_SRC, "admin.css"))
        for token in (
            "Plus Jakarta Sans",
            "JetBrains Mono",
            "--glass-bg",
            "backdrop-filter: blur(28px)",
            "--shadow-md",
        ):
            assert token in css, f"后台设计令牌漂移: {token}"
        # 画布底色与主色：允许字面量或 var(--ui-*) 间接引用
        # （设计系统 P3 起后台统一走前台令牌，不再复制字面量）
        assert "#dce5ef" in css or "var(--ui-bg-canvas)" in css, "后台设计令牌漂移: 画布底色"
        assert "--primary: #2563eb" in css or "--primary: var(--ui-accent)" in css, "后台设计令牌漂移: 主色"
        html = _read(ADMIN_HTML)
        assert "Plus+Jakarta+Sans" in html and "JetBrains+Mono" in html

    def test_admin_never_renders_password_hash(self):
        for name in ("api.js", "views.js", "app.js"):
            assert "password_hash" not in _read(os.path.join(ADMIN_SRC, name))

    def test_static_allowlist_serves_admin_page_only(self):
        assert "/admin.html" in ALLOWED_EXACT
        assert is_allowed_static_path("/admin.html", PROJECT_ROOT) is True
        assert is_allowed_static_path("/backend/server.py", PROJECT_ROOT) is False
        assert is_allowed_static_path("/tests/test_saas_admin.py", PROJECT_ROOT) is False
