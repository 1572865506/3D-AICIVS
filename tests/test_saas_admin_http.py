"""运营后台 HTTP 回归：管理员鉴权、普通用户拒绝、运营操作与静态页放行。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from backend.saas import AdminStore, hash_password


def _http(base: str, method: str, path: str, body: Optional[Dict[str, Any]] = None,
          token: str = "") -> Tuple[int, Dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"raw": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


@pytest.fixture()
def admin_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import backend.server as srv

    db_path = tmp_path / "admin_test.db"
    monkeypatch.setenv("AICIVS_SAAS_MODE", "1")
    monkeypatch.setenv("AICIVS_SAAS_DB", str(db_path))
    monkeypatch.setenv("AICIVS_JWT_SECRET", "admin-http-test-secret")
    monkeypatch.delenv("AICIVS_API_TOKEN", raising=False)

    store = AdminStore(db_path)
    admin, _ = store.ensure_admin("admin@example.com", hash_password("AdminPass123", iterations=1_000))
    user = store.create_user("member@example.com", hash_password("MemberPass123", iterations=1_000))
    monkeypatch.setattr(srv, "SAAS_STORE", store)

    httpd = srv.ThreadedHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}", store, admin, user
    finally:
        httpd.shutdown()
        httpd.server_close()
        store.close()


def _login(base: str, email: str, password: str) -> Tuple[int, str]:
    status, data = _http(base, "POST", "/api/v1/auth/login", {"email": email, "password": password})
    return status, data.get("token", "")


def test_admin_http_requires_admin(admin_server):
    base, _, admin, user = admin_server
    status, token = _login(base, admin["email"], "AdminPass123")
    assert status == 200 and token

    status, data = _http(base, "GET", "/api/v1/admin/overview", token=token)
    assert status == 200 and data["success"] is True
    assert data["overview"]["users"]["total"] == 2

    status, _ = _http(base, "GET", "/api/v1/admin/me", token=token)
    assert status == 200

    status, data = _http(base, "GET", "/api/v1/admin/overview")
    assert status == 401 and data["code"] == "AUTH_REQUIRED"

    member_status, member_token = _login(base, user["email"], "MemberPass123")
    assert member_status == 200 and member_token
    status, data = _http(base, "GET", "/api/v1/admin/overview", token=member_token)
    assert status == 403 and data["code"] == "ADMIN_REQUIRED"


def test_admin_http_user_and_order_actions(admin_server):
    base, store, admin, user = admin_server
    _, token = _login(base, admin["email"], "AdminPass123")

    status, data = _http(base, "GET", f"/api/v1/admin/users?q=member", token=token)
    assert status == 200 and data["total"] == 1
    assert "password_hash" not in data["items"][0]

    status, data = _http(
        base, "PATCH", f"/api/v1/admin/users/{user['id']}", {"plan_id": "pro"}, token=token)
    assert status == 200 and data["user"]["plan_id"] == "pro"
    assert data["quota"]["monthly_quota"] == 200

    status, data = _http(
        base, "PATCH", f"/api/v1/admin/users/{user['id']}",
        {"credits_delta": 7, "reason": "HTTP 测试"}, token=token)
    assert status == 200 and data["user"]["extra_credits"] == 7

    order = store.create_order(user["id"], "plan", "business", "CNY", "wechat")
    status, data = _http(
        base, "POST", f"/api/v1/admin/orders/{order['order_id']}/pay",
        {"provider_ref": "manual-1"}, token=token)
    assert status == 200 and data["order"]["status"] == "paid"
    assert store.get_user_by_id(user["id"])["plan_id"] == "business"

    status, data = _http(base, "GET", "/api/v1/admin/audit", token=token)
    assert status == 200 and data["total"] >= 3
    actions = {row["action"] for row in data["items"]}
    assert {"set_plan", "add_credits", "mark_order_paid"} <= actions

    status, data = _http(base, "GET", "/api/v1/admin/users/usr_missing", token=token)
    assert status == 404 and data["code"] == "USER_NOT_FOUND"

    status, data = _http(base, "GET", "/api/v1/admin/unknown", token=token)
    assert status == 404 and data["code"] == "NOT_FOUND"


def test_admin_self_disable_is_blocked(admin_server):
    base, _, admin, _ = admin_server
    _, token = _login(base, admin["email"], "AdminPass123")
    status, data = _http(
        base, "PATCH", f"/api/v1/admin/users/{admin['id']}", {"status": "disabled"}, token=token)
    assert status == 400 and data["code"] == "ADMIN_SELF_ACTION_FORBIDDEN"


def test_internal_tools_require_admin(admin_server):
    base, _, admin, user = admin_server
    _, admin_token = _login(base, admin["email"], "AdminPass123")
    _, user_token = _login(base, user["email"], "MemberPass123")

    status, _ = _http(base, "GET", "/api/v1/harness/status", token=admin_token)
    assert status == 200
    status, _ = _http(base, "GET", "/api/v1/annotations", token=admin_token)
    assert status == 200

    status, data = _http(base, "GET", "/api/v1/harness/status")
    assert status == 401 and data["code"] == "AUTH_REQUIRED"

    for path, method in (("/api/v1/harness/status", "GET"),
                         ("/api/v1/annotations", "GET"),
                         ("/api/v1/harness/run", "POST"),
                         ("/api/v1/annotations", "POST")):
        status, data = _http(base, method, path, {} if method == "POST" else None, token=user_token)
        assert status == 403 and data["code"] == "ADMIN_REQUIRED", (method, path, status, data)


def test_internal_tools_open_in_local_mode(admin_server, monkeypatch):
    base, _, _, _ = admin_server
    monkeypatch.setenv("AICIVS_SAAS_MODE", "0")
    status, _ = _http(base, "GET", "/api/v1/harness/status")
    assert status == 200


def test_saas_config_exposes_plan_capabilities(admin_server):
    base, _, _, _ = admin_server
    status, data = _http(base, "GET", "/api/v1/saas/config")
    assert status == 200 and data["saas_mode"] is True
    plans = {plan["id"]: plan for plan in data["plans"]}
    assert {"free", "pro", "business", "enterprise"} <= set(plans)
    assert plans["free"]["max_skus"] == 15
    assert plans["free"]["allow_dirty_import"] is False
    assert plans["pro"]["max_skus"] is None
    assert plans["pro"]["allow_dirty_import"] is True
    assert plans["business"]["allow_share_link"] is True
    assert plans["enterprise"]["allow_api_key"] is True


def test_admin_page_is_served(admin_server):
    base, _, _, _ = admin_server
    status, data = _http(base, "GET", "/admin.html")
    assert status == 200
    html = data.get("raw", "")
    assert "admin-app" in html and "/frontend/src/admin/app.js" in html
