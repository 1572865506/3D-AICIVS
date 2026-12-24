"""
用途: 运营后台 HTTP 路由（/api/v1/admin/*）。负责鉴权、参数校验与响应封装，业务查询委托 AdminStore。
输入: AICIVSRequestHandler 实例、HTTP 方法、路径、查询参数与 AdminStore。
输出: 通过 handler 直接写出 JSON；返回 True 表示该路径已由后台路由消费。
被谁调用: backend/server.py 的 do_GET / do_POST / do_PATCH。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from backend.saas.admin_store import AdminStore
from backend.saas.auth import authenticate_admin, hash_password
from backend.saas.i18n import normalize_locale

_AUTH_CODES = frozenset({
    "AUTH_REQUIRED", "INVALID_TOKEN", "TOKEN_EXPIRED", "INVALID_API_KEY",
    "ACCOUNT_DISABLED", "ADMIN_REQUIRED",
})
_NOT_FOUND_CODES = frozenset({
    "USER_NOT_FOUND", "ORDER_NOT_FOUND", "API_KEY_NOT_FOUND", "SHARE_LINK_NOT_FOUND",
})
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_UNITS = ("metric", "imperial")


def _query(query: Dict[str, Any], key: str, default: str = "") -> str:
    value = (query or {}).get(key)
    if isinstance(value, list):
        value = value[0] if value else default
    return str(value if value is not None else default)


def _fail(handler, code: str, locale: str, status: Optional[int] = None) -> None:
    if status is None:
        if code in _AUTH_CODES:
            status = 403 if code in ("ADMIN_REQUIRED", "ACCOUNT_DISABLED") else 401
        elif code in _NOT_FOUND_CODES:
            status = 404
        elif code == "INTERNAL_ERROR":
            status = 500
        else:
            status = 400
    handler._saas_error(status, code, locale)


def _body(handler, locale: str) -> Optional[Dict[str, Any]]:
    """读取 JSON 请求体；失败时已写响应并返回 None。"""
    try:
        payload = handler._read_json_body()
    except ValueError as exc:
        if str(exc) == "PAYLOAD_TOO_LARGE":
            _fail(handler, "INVALID_INPUT", locale, 413)
        else:
            _fail(handler, "INVALID_INPUT", locale, 400)
        return None
    return payload if isinstance(payload, dict) else {}


def handle_admin_request(handler, method: str, path_only: str,
                         query: Dict[str, Any], store: AdminStore) -> bool:
    """
    用途: 处理后台命名空间下的全部请求；非 admin 路径返回 False 交由原路由继续处理。
    输入: handler、method、path_only、query、store。
    输出: True=已处理；False=不是后台路径。
    """
    if not path_only.startswith("/api/v1/admin/"):
        return False

    admin, err = authenticate_admin(handler.headers, store)
    locale = handler._req_locale(admin)
    if err is not None or admin is None:
        _fail(handler, err or "AUTH_REQUIRED", locale)
        return True

    parts = [p for p in path_only.split("/") if p]  # api / v1 / admin / ...
    tail = parts[3:]
    try:
        if tail and tail[0] == "rsi":
            from backend.api.rsi_admin_api import handle_rsi_admin
            if handle_rsi_admin(handler, method, tail[1:], query, store, admin, locale):
                return True
        if method == "GET":
            _handle_get(handler, tail, query, store, admin, locale)
        elif method == "PATCH":
            _handle_patch(handler, tail, store, admin, locale)
        elif method == "POST":
            _handle_post(handler, tail, store, admin, locale)
        else:
            _fail(handler, "NOT_FOUND", locale, 404)
    except ValueError as exc:
        code = str(exc)
        if not code.isidentifier() or not code.isupper():
            code = "INVALID_INPUT"
        _fail(handler, code, locale)
    except Exception:
        _fail(handler, "INTERNAL_ERROR", locale, 500)
    return True


def _handle_get(handler, tail, query, store: AdminStore, admin, locale: str) -> None:
    if tail == ["me"]:
        handler._send_json(200, {"success": True, "user": store._safe(admin)})
        return
    if tail == ["overview"]:
        handler._send_json(200, {"success": True, "overview": store.overview()})
        return
    if tail == ["users"]:
        result = store.list_users(
            q=_query(query, "q").strip(), plan_id=_query(query, "plan").strip(),
            status=_query(query, "status").strip(), role=_query(query, "role").strip(),
            page=_query(query, "page", "1"), page_size=_query(query, "pageSize", "20"))
        handler._send_json(200, {"success": True, **result})
        return
    if len(tail) == 2 and tail[0] == "users":
        detail = store.get_user_detail(tail[1])
        if detail is None:
            raise ValueError("USER_NOT_FOUND")
        handler._send_json(200, {"success": True, **detail})
        return
    if tail == ["orders"]:
        result = store.list_orders(
            status=_query(query, "status").strip(), q=_query(query, "q").strip(),
            page=_query(query, "page", "1"), page_size=_query(query, "pageSize", "20"))
        handler._send_json(200, {"success": True, **result})
        return
    if tail == ["usage"]:
        month = _query(query, "month").strip()
        if month and not _MONTH_RE.match(month):
            raise ValueError("INVALID_INPUT")
        result = store.list_usage(
            month_key=month, q=_query(query, "q").strip(),
            page=_query(query, "page", "1"), page_size=_query(query, "pageSize", "20"))
        handler._send_json(200, {"success": True, **result})
        return
    if tail == ["audit"]:
        result = store.list_audit(
            page=_query(query, "page", "1"), page_size=_query(query, "pageSize", "20"))
        handler._send_json(200, {"success": True, **result})
        return
    _fail(handler, "NOT_FOUND", locale, 404)


def _handle_patch(handler, tail, store: AdminStore, admin, locale: str) -> None:
    if not (len(tail) == 2 and tail[0] == "users"):
        _fail(handler, "NOT_FOUND", locale, 404)
        return
    user_id = tail[1]
    body = _body(handler, locale)
    if body is None:
        return

    updated: Optional[Dict[str, Any]] = None
    if body.get("plan_id"):
        updated = store.set_user_plan(admin["id"], user_id, str(body["plan_id"]))
    if body.get("status"):
        status = str(body["status"]).strip().lower()
        if status != "active" and user_id == admin["id"]:
            raise ValueError("ADMIN_SELF_ACTION_FORBIDDEN")
        updated = store.set_user_status(admin["id"], user_id, status)
    if body.get("credits_delta") is not None:
        updated = store.add_credits(
            admin["id"], user_id, body.get("credits_delta"), str(body.get("reason") or ""))
    if body.get("password"):
        password = str(body["password"])
        if len(password) < 8:
            raise ValueError("WEAK_PASSWORD")
        updated = store.set_password_hash(admin["id"], user_id, hash_password(password))

    prefs: Dict[str, Any] = {}
    if body.get("region"):
        prefs["region"] = str(body["region"]).strip().upper()[:8]
    if body.get("locale"):
        prefs["locale"] = normalize_locale(str(body["locale"]))
    if body.get("unit_system"):
        unit = str(body["unit_system"]).strip().lower()
        if unit not in _UNITS:
            raise ValueError("INVALID_INPUT")
        prefs["unit_system"] = unit
    if prefs:
        updated = store.update_user_prefs_admin(admin["id"], user_id, **prefs)

    if updated is None:
        detail = store.get_user_detail(user_id)
        if detail is None:
            raise ValueError("USER_NOT_FOUND")
        updated = detail["user"]
    handler._send_json(200, {
        "success": True, "user": updated, "quota": store.get_quota_summary(user_id),
    })


def _handle_post(handler, tail, store: AdminStore, admin, locale: str) -> None:
    if len(tail) == 3 and tail[0] == "users" and tail[2] == "credits":
        body = _body(handler, locale)
        if body is None:
            return
        updated = store.add_credits(
            admin["id"], tail[1], body.get("delta"), str(body.get("reason") or ""))
        handler._send_json(200, {
            "success": True, "user": updated, "quota": store.get_quota_summary(tail[1]),
        })
        return

    if len(tail) == 4 and tail[0] == "users" and tail[2] == "api-keys" and tail[3] == "revoke":
        body = _body(handler, locale)
        if body is None:
            return
        prefix = str(body.get("key_prefix") or "").strip()
        if not prefix:
            raise ValueError("INVALID_INPUT")
        deleted = store.revoke_api_key(admin["id"], tail[1], prefix)
        if deleted == 0:
            raise ValueError("API_KEY_NOT_FOUND")
        handler._send_json(200, {"success": True, "revoked": deleted})
        return

    if tail == ["shares", "revoke"]:
        body = _body(handler, locale)
        if body is None:
            return
        token = str(body.get("token") or "").strip()
        if not token:
            raise ValueError("INVALID_INPUT")
        deleted = store.revoke_share_link(admin["id"], token)
        if deleted == 0:
            raise ValueError("SHARE_LINK_NOT_FOUND")
        handler._send_json(200, {"success": True, "revoked": deleted})
        return

    if len(tail) == 3 and tail[0] == "orders" and tail[2] == "pay":
        body = _body(handler, locale) or {}
        ref = str(body.get("provider_ref") or "admin-manual")[:120]
        order = store.mark_order_paid_admin(admin["id"], tail[1], ref)
        if order is None:
            raise ValueError("ORDER_NOT_FOUND")
        handler._send_json(200, {"success": True, "order": order})
        return

    _fail(handler, "NOT_FOUND", locale, 404)
