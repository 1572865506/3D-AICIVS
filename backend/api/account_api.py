"""
用途: 前台用户中心 HTTP 路由（/api/v1/account/*），提供账户总览、订单/用量明细与自助改密。
输入: AICIVSRequestHandler 实例、HTTP 方法、路径、查询参数与 SaaSStore。
输出: 通过 handler 直接写出 JSON；返回 True 表示该路径已由用户中心路由消费。
被谁调用: backend/server.py 的 do_GET / do_POST。
"""

from __future__ import annotations

from typing import Any, Dict

from backend.saas.auth import authenticate_request, hash_password, verify_password
from backend.saas.i18n import t
from backend.saas.plans import get_plan, list_catalog
from backend.saas.store import SaaSStore

_ACCOUNT_PREFIX = "/api/v1/account"
_MIN_PASSWORD_LEN = 8
_ORDER_LIMIT = 50
_USAGE_LIMIT = 50
_VALID_ERROR_CODES = frozenset({
    "WEAK_PASSWORD", "INVALID_OLD_PASSWORD", "PASSWORD_MISMATCH", "INVALID_INPUT",
})


def _public_user(user: Dict[str, Any]) -> Dict[str, Any]:
    """剔除密码哈希，避免账户接口泄露敏感字段。"""
    return {key: value for key, value in user.items() if key != "password_hash"}


def _account_payload(store: SaaSStore, user: Dict[str, Any]) -> Dict[str, Any]:
    """组装用户中心首屏所需的账户、配额、套餐、订单与用量数据。"""
    catalog = list_catalog()
    plan = get_plan(str(user.get("plan_id") or "free")) or {}
    return {
        "user": _public_user(user),
        "quota": store.get_quota_summary(user["id"]) or {},
        "plan": plan,
        "plans": catalog.get("plans", []),
        "credit_packs": catalog.get("credit_packs", []),
        "orders": store.list_user_orders(user["id"], _ORDER_LIMIT),
        "usage": store.list_user_usage(user["id"], _USAGE_LIMIT),
        "stats": store.get_account_stats(user["id"]),
    }


def _change_password(handler, user: Dict[str, Any], store: SaaSStore, locale: str) -> None:
    """校验当前密码与新密码强度后更新哈希，并返回最新安全用户信息。"""
    body = handler._read_json_body()
    if not isinstance(body, dict):
        raise ValueError("INVALID_INPUT")
    old_password = str(body.get("old_password") or "")
    new_password = str(body.get("new_password") or "")
    confirm_password = body.get("confirm_password")
    if confirm_password is not None and str(confirm_password) != new_password:
        raise ValueError("PASSWORD_MISMATCH")
    if len(new_password) < _MIN_PASSWORD_LEN:
        raise ValueError("WEAK_PASSWORD")
    if not old_password or not verify_password(old_password, str(user.get("password_hash") or "")):
        raise ValueError("INVALID_OLD_PASSWORD")
    if old_password == new_password:
        raise ValueError("INVALID_INPUT")
    updated = store.update_password(user["id"], hash_password(new_password))
    if updated is None:
        raise ValueError("USER_NOT_FOUND")
    handler._send_json(200, {
        "success": True,
        "code": "PASSWORD_CHANGED",
        "message": t("PASSWORD_CHANGED", locale),
        "user": _public_user(updated),
    })


def handle_account_request(handler, method: str, path_only: str,
                           query: Dict[str, Any], store: SaaSStore) -> bool:
    """
    用途: 处理 /api/v1/account/* 下的用户中心请求；非该命名空间返回 False。
    输入: handler、method、path_only、query（当前保留）、store。
    输出: True=已处理；False=不是用户中心路径。
    """
    if not path_only.startswith(_ACCOUNT_PREFIX + "/"):
        return False

    user, err = authenticate_request(handler.headers, store)
    locale = handler._req_locale(user)
    if err is not None or user is None:
        handler._saas_error(401, err or "AUTH_REQUIRED", locale)
        return True

    tail = [part for part in path_only[len(_ACCOUNT_PREFIX):].split("/") if part]
    try:
        if method == "GET" and tail == ["overview"]:
            handler._send_json(200, {"success": True, **_account_payload(store, user)})
        elif method == "POST" and tail == ["password"]:
            _change_password(handler, user, store, locale)
        else:
            handler._saas_error(404, "NOT_FOUND", locale)
    except ValueError as exc:
        code = str(exc)
        if code == "PAYLOAD_TOO_LARGE":
            handler._saas_error(413, "INVALID_INPUT", locale)
        elif code in _VALID_ERROR_CODES:
            handler._saas_error(400, code, locale)
        else:
            handler._saas_error(400, "INVALID_INPUT", locale)
    except Exception:
        handler._saas_error(500, "INTERNAL_ERROR", locale)
    return True


__all__ = ["handle_account_request"]
