"""运营后台数据层与权限单测：管理员角色、停用拦截、聚合查询、账号操作与审计。"""

from __future__ import annotations

import pytest

from backend.saas import (
    AdminStore,
    authenticate_admin,
    authenticate_request,
    create_jwt,
    hash_password,
    verify_password,
)


def _fast_hash(password: str) -> str:
    return hash_password(password, iterations=1_000)


@pytest.fixture()
def store(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AICIVS_JWT_SECRET", "admin-unit-test-secret")
    db = AdminStore(":memory:")
    try:
        yield db
    finally:
        db.close()


def _make_admin(store: AdminStore, email: str = "admin@example.com"):
    user, _ = store.ensure_admin(email, _fast_hash("AdminPass123"))
    return user


def _make_user(store: AdminStore, email: str = "user@example.com"):
    return store.create_user(email, _fast_hash("UserPass123"))


def _bearer(user_id: str) -> dict:
    return {"Authorization": f"Bearer {create_jwt({'sub': user_id}, expires_in=600)}"}


def test_admin_bootstrap_and_role_guard(store: AdminStore):
    normal = _make_user(store)
    admin = _make_admin(store)

    assert admin["role"] == "admin" and admin["status"] == "active"
    ok, err = authenticate_admin(_bearer(admin["id"]), store)
    assert err is None and ok is not None and ok["id"] == admin["id"]

    denied, err = authenticate_admin(_bearer(normal["id"]), store)
    assert denied is None and err == "ADMIN_REQUIRED"

    # 已存在账号可被幂等提升，且密码同步重置
    promoted, created = store.ensure_admin("user@example.com", _fast_hash("NewPass1234"))
    assert created is False and promoted["role"] == "admin"
    assert verify_password("NewPass1234", promoted["password_hash"]) is True
    assert verify_password("UserPass123", promoted["password_hash"]) is False


def test_disabled_account_is_rejected(store: AdminStore):
    admin = _make_admin(store)
    user = _make_user(store)
    store.set_user_status(admin["id"], user["id"], "disabled")

    got, err = authenticate_request(_bearer(user["id"]), store)
    assert got is None and err == "ACCOUNT_DISABLED"
    # 停用账号优先报账号状态，而不是笼统的权限不足
    assert authenticate_admin(_bearer(user["id"]), store)[1] == "ACCOUNT_DISABLED"


def test_overview_and_user_listing(store: AdminStore):
    admin = _make_admin(store)
    for i in range(3):
        user = _make_user(store, f"u{i}@example.com")
        user = store.set_user_plan(admin["id"], user["id"], "pro") if i == 0 else user
        store.check_and_consume_solve(user["id"], 12)
    order = store.create_order(user["id"], "credit_pack", "pack_30", "CNY", "wechat")
    store.mark_order_paid_admin(admin["id"], order["order_id"])

    overview = store.overview()
    assert overview["users"]["total"] == 4
    assert overview["usage"]["solves_month"] == 3
    assert overview["billing"]["paid_orders"] == 1
    assert overview["billing"]["revenue_month"] == 99.0
    assert {row["plan_id"] for row in overview["plan_distribution"]} >= {"free", "pro"}

    page = store.list_users(q="u1@", page=1, page_size=2)
    assert page["total"] == 1 and page["items"][0]["email"] == "u1@example.com"
    assert "password_hash" not in page["items"][0]

    all_users = store.list_users(page=1, page_size=2)
    assert all_users["total"] == 4 and all_users["pages"] == 2
    assert len(all_users["items"]) == 2


def test_user_operations_write_audit(store: AdminStore):
    admin = _make_admin(store)
    user = _make_user(store)

    updated = store.set_user_plan(admin["id"], user["id"], "business")
    assert updated["plan_id"] == "business"
    assert store.get_quota_summary(user["id"])["monthly_quota"] == 1000

    store.add_credits(admin["id"], user["id"], 5, "补偿")
    store.add_credits(admin["id"], user["id"], -2, "修正")
    assert store.get_user_by_id(user["id"])["extra_credits"] == 3
    store.add_credits(admin["id"], user["id"], -100, "清零")
    assert store.get_user_by_id(user["id"])["extra_credits"] == 0

    store.set_password_hash(admin["id"], user["id"], _fast_hash("ResetPass123"))
    assert verify_password("ResetPass123", store.get_user_by_id(user["id"])["password_hash"])

    store.update_user_prefs_admin(admin["id"], user["id"], region="US", locale="en-US",
                                  unit_system="imperial")
    prefs = store.get_user_by_id(user["id"])
    assert (prefs["region"], prefs["locale"], prefs["unit_system"]) == ("US", "en-US", "imperial")

    audit = store.list_audit(page=1, page_size=50)
    actions = [row["action"] for row in audit["items"]]
    assert audit["total"] >= 5
    assert {"set_plan", "add_credits", "reset_password", "update_prefs"} <= set(actions)
    assert all("password" not in str(row["detail"]).lower() for row in audit["items"])


def test_invalid_operations_raise(store: AdminStore):
    admin = _make_admin(store)
    user = _make_user(store)
    with pytest.raises(ValueError, match="INVALID_PLAN"):
        store.set_user_plan(admin["id"], user["id"], "platinum")
    with pytest.raises(ValueError, match="INVALID_STATUS"):
        store.set_user_status(admin["id"], user["id"], "sleeping")
    with pytest.raises(ValueError, match="INVALID_CREDITS"):
        store.add_credits(admin["id"], user["id"], 0)
    with pytest.raises(ValueError, match="USER_NOT_FOUND"):
        store.set_user_plan(admin["id"], "usr_missing", "pro")


def test_orders_api_keys_and_shares(store: AdminStore):
    admin = _make_admin(store)
    user = _make_user(store)

    order = store.create_order(user["id"], "plan", "pro", "USD", "stripe")
    listing = store.list_orders(status="pending", q="user@example.com")
    assert listing["total"] == 1
    paid = store.mark_order_paid_admin(admin["id"], order["order_id"])
    assert paid["status"] == "paid"
    assert store.get_user_by_id(user["id"])["plan_id"] == "pro"
    assert store.list_orders(status="paid")["total"] == 1

    key = store.create_api_key(user["id"], name="ci")
    keys = store.list_api_keys(user["id"])
    assert keys and keys[0]["key_prefix"] == key["key_prefix"]
    assert "key_hash" not in keys[0]
    assert store.revoke_api_key(admin["id"], user["id"], key["key_prefix"]) == 1
    assert authenticate_request({"X-API-Key": key["api_key"]}, store)[1] == "INVALID_API_KEY"

    share = store.create_share_link(user["id"], "job_1", {"ok": True})
    assert store.get_share_link(share["token"]) is not None
    assert store.revoke_share_link(admin["id"], share["token"]) == 1
    assert store.get_share_link(share["token"]) is None


def test_detail_never_exposes_password_hash(store: AdminStore):
    admin = _make_admin(store)
    user = _make_user(store)
    store.create_order(user["id"], "plan", "pro", "CNY", "wechat")

    detail = store.get_user_detail(user["id"])
    assert detail is not None
    assert "password_hash" not in detail["user"]
    assert detail["quota"]["plan_id"] == "free"
    assert len(detail["orders"]) == 1
    assert store.get_user_detail("usr_missing") is None
