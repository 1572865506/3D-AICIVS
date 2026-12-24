"""
用途: 前台用户中心 /api/v1/account/* HTTP 契约回归测试。
输入: 临时 SQLite SaaSStore 与随机端口 ThreadingHTTPServer。
输出: pytest 断言：账户总览、订单/用量明细、自助改密与鉴权边界。
被谁调用: CI / 人工 `python3 -m pytest tests/test_saas_account_http.py`。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from backend.saas import SaaSStore, hash_password


def _http_json(
    base_url: str,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


@pytest.fixture()
def saas_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import backend.server as srv

    db_path = tmp_path / "account_test.db"
    monkeypatch.setenv("AICIVS_SAAS_MODE", "1")
    monkeypatch.setenv("AICIVS_SAAS_DB", str(db_path))
    monkeypatch.setenv("AICIVS_JWT_SECRET", "test-jwt-secret-account")
    monkeypatch.delenv("AICIVS_API_TOKEN", raising=False)

    test_store = SaaSStore(db_path)
    monkeypatch.setattr(srv, "SAAS_STORE", test_store)
    httpd = srv.ThreadedHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", test_store
    finally:
        httpd.shutdown()
        httpd.server_close()
        test_store.close()


def _register(base_url: str, email: str = "center@example.com") -> Tuple[str, Dict[str, Any]]:
    status, data = _http_json(
        base_url, "POST", "/api/v1/auth/register",
        {"email": email, "password": "Password123", "region": "CN"},
    )
    assert status == 201, data
    return data["token"], data["user"]


def test_account_overview_contains_order_usage_and_quota(saas_server):
    base_url, store = saas_server
    token, user = _register(base_url)
    uid = user["id"]
    headers = {"Authorization": f"Bearer {token}"}

    status, data = _http_json(base_url, "GET", "/api/v1/account/overview", headers=headers)
    assert status == 200, data
    assert data["user"]["email"] == "center@example.com"
    assert "password_hash" not in data["user"]
    assert data["quota"]["monthly_quota"] == 10
    assert data["plan"]["id"] == "free"
    assert len(data["plans"]) == 4 and len(data["credit_packs"]) == 2
    assert data["orders"] == [] and data["usage"] == []
    assert data["stats"]["member_since"]

    ok, err, _ = store.check_and_consume_solve(uid, sku_count=5)
    assert ok is True and err is None
    order = store.create_order(uid, "plan", "pro", "CNY", "wechat")
    store.mark_order_paid(order["order_id"], provider_ref="wx_account_1")

    status, data = _http_json(base_url, "GET", "/api/v1/account/overview", headers=headers)
    assert status == 200, data
    assert data["user"]["plan_id"] == "pro"
    assert data["quota"]["monthly_quota"] == 200
    assert len(data["orders"]) == 1
    assert data["orders"][0]["order_id"] == order["order_id"]
    assert data["orders"][0]["status"] == "paid"
    assert len(data["usage"]) == 1
    assert data["usage"][0]["source"] == "monthly_plan"
    assert data["usage"][0]["sku_count"] == 5
    assert data["stats"]["paid_orders"] == 1
    assert data["stats"]["total_solves"] == 1
    assert data["stats"]["total_skus"] == 5


def test_password_change_validates_and_updates_login(saas_server):
    base_url, _store = saas_server
    token, _user = _register(base_url, "password@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    status, data = _http_json(
        base_url, "POST", "/api/v1/account/password",
        {"old_password": "WrongPassword", "new_password": "NewPassword123"}, headers=headers,
    )
    assert status == 400 and data["code"] == "INVALID_OLD_PASSWORD"

    status, data = _http_json(
        base_url, "POST", "/api/v1/account/password",
        {"old_password": "Password123", "new_password": "short"}, headers=headers,
    )
    assert status == 400 and data["code"] == "WEAK_PASSWORD"

    status, data = _http_json(
        base_url, "POST", "/api/v1/account/password",
        {"old_password": "Password123", "new_password": "NewPassword123", "confirm_password": "Mismatch123"},
        headers=headers,
    )
    assert status == 400 and data["code"] == "PASSWORD_MISMATCH"

    status, data = _http_json(
        base_url, "POST", "/api/v1/account/password",
        {"old_password": "Password123", "new_password": "NewPassword123", "confirm_password": "NewPassword123"},
        headers=headers,
    )
    assert status == 200 and data["success"] is True
    assert "password_hash" not in data["user"]

    old_status, _ = _http_json(
        base_url, "POST", "/api/v1/auth/login",
        {"email": "password@example.com", "password": "Password123"},
    )
    new_status, login = _http_json(
        base_url, "POST", "/api/v1/auth/login",
        {"email": "password@example.com", "password": "NewPassword123"},
    )
    assert old_status == 401
    assert new_status == 200 and login["token"]


def test_account_endpoints_require_authentication(saas_server):
    base_url, _store = saas_server
    status, data = _http_json(base_url, "GET", "/api/v1/account/overview")
    assert status == 401 and data["code"] == "AUTH_REQUIRED"
    status, data = _http_json(
        base_url, "POST", "/api/v1/account/password",
        {"old_password": "x", "new_password": "12345678"},
    )
    assert status == 401 and data["code"] == "AUTH_REQUIRED"


def test_checkout_accepts_legacy_plan_id_payload(saas_server):
    base_url, _store = saas_server
    token, _user = _register(base_url, "checkout@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    status, data = _http_json(
        base_url, "POST", "/api/v1/billing/checkout",
        {"plan_id": "pro", "currency": "CNY", "provider": "wechat"}, headers=headers,
    )
    assert status == 200, data
    assert data["order"]["item_type"] == "plan"
    assert data["order"]["item_id"] == "pro"
    assert data["order"]["status"] == "pending"
