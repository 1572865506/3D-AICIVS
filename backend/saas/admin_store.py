"""
用途: 运营后台专用持久层。在 SaaSStore 之上提供用户/订单/用量聚合查询、账号运营操作与审计日志。
输入: 继承 SaaSStore 的数据库连接；查询过滤条件、分页参数与后台操作参数。
输出: 概览指标、用户/订单/用量/审计分页结果，以及带审计记录的账号变更。
被谁调用: backend/api/admin_api.py、scripts/create_admin.py、tests。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .plans import PLANS, get_plan
from .store import SaaSStore, _current_month_key, _utc_now

VALID_STATUSES = ("active", "disabled")
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _cutoff(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _like(value: str) -> str:
    """转义 LIKE 通配符，避免用户输入把查询变成全表模式。"""
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _paginate(page: Any, page_size: Any) -> Tuple[int, int, int]:
    try:
        page_no = max(1, int(page or 1))
    except (TypeError, ValueError):
        page_no = 1
    try:
        size = int(page_size or DEFAULT_PAGE_SIZE)
    except (TypeError, ValueError):
        size = DEFAULT_PAGE_SIZE
    size = max(1, min(MAX_PAGE_SIZE, size))
    return page_no, size, (page_no - 1) * size


class AdminStore(SaaSStore):
    """
    用途: 后台管理数据访问层（单连接、线程安全，复用 SaaSStore 的表与配额逻辑）。
    输入: db_path (Optional[str | Path])。
    输出: 后台聚合查询与运营操作结果。
    被谁调用: server.py（作为唯一 SaaS 存储实例）、admin_api.py、create_admin.py。
    """

    @staticmethod
    def _safe(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        return {k: v for k, v in row.items() if k != "password_hash"}

    def _audit(self, actor_id: str, action: str, target_type: str,
               target_id: str = "", detail: Optional[Dict[str, Any]] = None) -> None:
        """写一条后台审计日志（与业务变更同一连接，调用方负责事务提交）。"""
        self._conn.execute(
            "INSERT INTO admin_audit_log (actor_id, action, target_type, target_id, detail_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (actor_id, action, target_type, target_id,
             json.dumps(detail or {}, ensure_ascii=False), _utc_now()),
        )

    # ---------- 管理员账号 ----------

    def ensure_admin(self, email: str, password_hash: str) -> Tuple[Dict[str, Any], bool]:
        """
        用途: 幂等创建或提升管理员账号；已存在则重置密码并确保 admin/active。
        输入: email、password_hash。
        输出: (user_dict, created_bool)。
        被谁调用: scripts/create_admin.py 与服务启动引导。
        """
        user = self.get_user_by_email(email)
        created = user is None
        with self._lock:
            if created:
                user = self.create_user(email, password_hash)
                self._conn.execute(
                    "UPDATE users SET role = 'admin', status = 'active' WHERE id = ?", (user["id"],))
            else:
                self._conn.execute(
                    "UPDATE users SET role = 'admin', status = 'active', password_hash = ? WHERE id = ?",
                    (password_hash, user["id"]),
                )
            self._conn.commit()
            updated = self.get_user_by_id(user["id"]) if user else None
        if updated is None:
            raise ValueError("USER_NOT_FOUND")
        return updated, created

    # ---------- 概览 ----------

    def overview(self) -> Dict[str, Any]:
        """用途: 运营概览指标（用户、活跃、调用量、收入、分布、Top 用户、最近审计）。"""
        month_key = _current_month_key()
        with self._lock:
            one = lambda sql, params=(): self._conn.execute(sql, params).fetchone()[0]  # noqa: E731
            plan_rows = self._conn.execute(
                "SELECT plan_id, COUNT(*) AS count FROM users GROUP BY plan_id ORDER BY count DESC"
            ).fetchall()
            region_rows = self._conn.execute(
                "SELECT region, COUNT(*) AS count FROM users GROUP BY region ORDER BY count DESC"
            ).fetchall()
            top_rows = self._conn.execute(
                "SELECT u.id, u.email, u.plan_id, COALESCE(SUM(l.delta), 0) AS used "
                "FROM usage_ledger l JOIN users u ON u.id = l.user_id "
                "WHERE l.month_key = ? GROUP BY u.id ORDER BY used DESC LIMIT 8", (month_key,)
            ).fetchall()
            recent = self._conn.execute(
                "SELECT a.*, u.email AS actor_email FROM admin_audit_log a "
                "LEFT JOIN users u ON u.id = a.actor_id ORDER BY a.id DESC LIMIT 8"
            ).fetchall()
            return {
                "month_key": month_key,
                "users": {
                    "total": one("SELECT COUNT(*) FROM users"),
                    "disabled": one("SELECT COUNT(*) FROM users WHERE status = 'disabled'"),
                    "new_7d": one("SELECT COUNT(*) FROM users WHERE created_at >= ?", (_cutoff(7),)),
                    "new_30d": one("SELECT COUNT(*) FROM users WHERE created_at >= ?", (_cutoff(30),)),
                },
                "usage": {
                    "solves_month": one("SELECT COUNT(*) FROM usage_ledger WHERE month_key = ?", (month_key,)),
                    "active_month": one(
                        "SELECT COUNT(DISTINCT user_id) FROM usage_ledger WHERE month_key = ?", (month_key,)),
                },
                "billing": {
                    "pending_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'pending'"),
                    "paid_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'paid'"),
                    "revenue_total": round(float(one(
                        "SELECT COALESCE(SUM(amount), 0) FROM orders WHERE status = 'paid'")), 2),
                    "revenue_month": round(float(one(
                        "SELECT COALESCE(SUM(amount), 0) FROM orders "
                        "WHERE status = 'paid' AND substr(paid_at, 1, 7) = ?", (month_key,))), 2),
                },
                "plan_distribution": [dict(r) for r in plan_rows],
                "region_distribution": [dict(r) for r in region_rows],
                "top_users": [dict(r) for r in top_rows],
                "recent_audit": [self._audit_row(dict(r)) for r in recent],
            }

    @staticmethod
    def _audit_row(row: Dict[str, Any]) -> Dict[str, Any]:
        try:
            row["detail"] = json.loads(row.pop("detail_json") or "{}")
        except Exception:
            row["detail"] = {}
        return row

    # ---------- 用户 ----------

    def list_users(self, q: str = "", plan_id: str = "", status: str = "",
                   role: str = "", page: Any = 1, page_size: Any = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
        """用途: 分页查询用户，支持邮箱/ID 搜索与套餐/状态/角色过滤。"""
        page_no, size, offset = _paginate(page, page_size)
        where, params = ["1=1"], []
        if q:
            where.append("(email LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')")
            params.extend([_like(q), _like(q)])
        if plan_id:
            where.append("plan_id = ?")
            params.append(plan_id)
        if status:
            where.append("status = ?")
            params.append(status)
        if role:
            where.append("role = ?")
            params.append(role)
        clause = " AND ".join(where)
        month_key = _current_month_key()
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM users WHERE {clause}", params).fetchone()[0]
            rows = self._conn.execute(
                "SELECT u.*, COALESCE((SELECT SUM(delta) FROM usage_ledger "
                "WHERE user_id = u.id AND month_key = ? AND source = 'monthly_plan'), 0) AS monthly_used "
                f"FROM users u WHERE {clause} ORDER BY u.created_at DESC, u.id DESC LIMIT ? OFFSET ?",
                [month_key, *params, size, offset],
            ).fetchall()
        return {
            "items": [self._safe(dict(r)) for r in rows], "total": total,
            "page": page_no, "page_size": size,
            "pages": int(math.ceil(total / size)) if total else 0,
        }

    def get_user_detail(self, user_id: str) -> Optional[Dict[str, Any]]:
        """用途: 用户详情（配额、最近用量、订单、API Key、分享链接）。"""
        user = self.get_user_by_id(user_id)
        if user is None:
            return None
        with self._lock:
            ledger = self._conn.execute(
                "SELECT id, month_key, delta, source, sku_count, algorithm_mode, created_at "
                "FROM usage_ledger WHERE user_id = ? ORDER BY id DESC LIMIT 30", (user_id,)).fetchall()
            orders = self._conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT 20", (user_id,)).fetchall()
            shares = self._conn.execute(
                "SELECT token, job_id, created_at FROM share_links "
                "WHERE user_id = ? ORDER BY created_at DESC LIMIT 20", (user_id,)).fetchall()
        return {
            "user": self._safe(user),
            "quota": self.get_quota_summary(user_id),
            "ledger": [dict(r) for r in ledger],
            "orders": [dict(r) for r in orders],
            "api_keys": self.list_api_keys(user_id),
            "share_links": [dict(r) for r in shares],
        }

    def set_user_plan(self, actor_id: str, user_id: str, plan_id: str) -> Dict[str, Any]:
        """用途: 后台调整用户套餐（写审计）。"""
        if plan_id not in PLANS:
            raise ValueError("INVALID_PLAN")
        return self._update_user(actor_id, user_id, "set_plan", "plan_id = ?", plan_id,
                                 {"plan_id": plan_id})

    def set_user_status(self, actor_id: str, user_id: str, status: str) -> Dict[str, Any]:
        """用途: 后台启用/停用账号（写审计）。"""
        if status not in VALID_STATUSES:
            raise ValueError("INVALID_STATUS")
        return self._update_user(actor_id, user_id, "set_status", "status = ?", status,
                                 {"status": status})

    def add_credits(self, actor_id: str, user_id: str, delta: int, reason: str = "") -> Dict[str, Any]:
        """用途: 后台增减加油包次数，余额下限为 0（写审计）。"""
        try:
            amount = int(delta)
        except (TypeError, ValueError) as exc:
            raise ValueError("INVALID_CREDITS") from exc
        if amount == 0:
            raise ValueError("INVALID_CREDITS")
        return self._update_user(
            actor_id, user_id, "add_credits",
            "extra_credits = MAX(0, extra_credits + ?)", amount,
            {"delta": amount, "reason": reason[:200]},
        )

    def set_password_hash(self, actor_id: str, user_id: str, password_hash: str) -> Dict[str, Any]:
        """用途: 后台重置用户密码（写审计，不记录明文/哈希）。"""
        return self._update_user(actor_id, user_id, "reset_password",
                                 "password_hash = ?", password_hash, {})

    def update_user_prefs_admin(self, actor_id: str, user_id: str,
                                region: Optional[str] = None, locale: Optional[str] = None,
                                unit_system: Optional[str] = None) -> Dict[str, Any]:
        """用途: 后台修改用户地区/语言/单位偏好（写审计）。"""
        updated = self.update_user_prefs(user_id, region=region, locale=locale, unit_system=unit_system)
        if updated is None:
            raise ValueError("USER_NOT_FOUND")
        with self._lock:
            self._audit(actor_id, "update_prefs", "user", user_id,
                        {"region": region, "locale": locale, "unit_system": unit_system})
            self._conn.commit()
        return self._safe(updated) or {}

    def _update_user(self, actor_id: str, user_id: str, action: str,
                     set_sql: str, value: Any, detail: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self.get_user_by_id(user_id) is None:
                raise ValueError("USER_NOT_FOUND")
            self._conn.execute(f"UPDATE users SET {set_sql} WHERE id = ?", (value, user_id))
            self._audit(actor_id, action, "user", user_id, detail)
            self._conn.commit()
            return self._safe(self.get_user_by_id(user_id)) or {}

    # ---------- 订单 / 用量 / 审计 ----------

    def list_orders(self, status: str = "", q: str = "",
                    page: Any = 1, page_size: Any = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
        """用途: 分页查询订单，支持状态过滤与订单号/邮箱搜索。"""
        page_no, size, offset = _paginate(page, page_size)
        where, params = ["1=1"], []
        if status:
            where.append("o.status = ?")
            params.append(status)
        if q:
            where.append("(o.order_id LIKE ? ESCAPE '\\' OR u.email LIKE ? ESCAPE '\\')")
            params.extend([_like(q), _like(q)])
        clause = " AND ".join(where)
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM orders o JOIN users u ON u.id = o.user_id WHERE {clause}",
                params).fetchone()[0]
            rows = self._conn.execute(
                "SELECT o.*, u.email FROM orders o JOIN users u ON u.id = o.user_id "
                f"WHERE {clause} ORDER BY o.created_at DESC LIMIT ? OFFSET ?",
                [*params, size, offset],
            ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "page": page_no,
                "page_size": size, "pages": int(math.ceil(total / size)) if total else 0}

    def mark_order_paid_admin(self, actor_id: str, order_id: str,
                              provider_ref: str = "admin-manual") -> Optional[Dict[str, Any]]:
        """用途: 后台人工确认订单已支付（幂等，写审计）。"""
        order = self.mark_order_paid(order_id, provider_ref)
        if order is None:
            return None
        with self._lock:
            self._audit(actor_id, "mark_order_paid", "order", order_id,
                        {"provider_ref": provider_ref, "item_type": order["item_type"],
                         "item_id": order["item_id"], "amount": order["amount"]})
            self._conn.commit()
        return order

    def list_usage(self, month_key: str = "", q: str = "",
                   page: Any = 1, page_size: Any = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
        """用途: 按月聚合每个用户的调用次数、SKU 总量与最后调用时间。"""
        page_no, size, offset = _paginate(page, page_size)
        month = month_key or _current_month_key()
        where, params = ["l.month_key = ?"], [month]
        if q:
            where.append("u.email LIKE ? ESCAPE '\\'")
            params.append(_like(q))
        clause = " AND ".join(where)
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(DISTINCT l.user_id) FROM usage_ledger l "
                f"JOIN users u ON u.id = l.user_id WHERE {clause}", params).fetchone()[0]
            rows = self._conn.execute(
                "SELECT u.id, u.email, u.plan_id, COUNT(*) AS solves, COALESCE(SUM(l.sku_count), 0) AS skus, "
                "MAX(l.created_at) AS last_at FROM usage_ledger l JOIN users u ON u.id = l.user_id "
                f"WHERE {clause} GROUP BY u.id ORDER BY solves DESC LIMIT ? OFFSET ?",
                [*params, size, offset],
            ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "page": page_no,
                "page_size": size, "pages": int(math.ceil(total / size)) if total else 0,
                "month_key": month}

    def list_audit(self, page: Any = 1, page_size: Any = DEFAULT_PAGE_SIZE) -> Dict[str, Any]:
        """用途: 分页查询后台审计日志（新到旧）。"""
        page_no, size, offset = _paginate(page, page_size)
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM admin_audit_log").fetchone()[0]
            rows = self._conn.execute(
                "SELECT a.*, u.email AS actor_email FROM admin_audit_log a "
                "LEFT JOIN users u ON u.id = a.actor_id ORDER BY a.id DESC LIMIT ? OFFSET ?",
                (size, offset)).fetchall()
        return {"items": [self._audit_row(dict(r)) for r in rows], "total": total,
                "page": page_no, "page_size": size,
                "pages": int(math.ceil(total / size)) if total else 0}

    # ---------- API Key / 分享链接 ----------

    def list_api_keys(self, user_id: str) -> List[Dict[str, Any]]:
        """用途: 列出用户的 API Key（仅前缀，绝不返回哈希）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT key_prefix, name, created_at, last_used_at FROM api_keys "
                "WHERE user_id = ? ORDER BY created_at DESC", (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def revoke_api_key(self, actor_id: str, user_id: str, key_prefix: str) -> int:
        """用途: 按前缀吊销用户 API Key，返回删除条数（写审计）。"""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM api_keys WHERE user_id = ? AND key_prefix = ?", (user_id, key_prefix))
            self._audit(actor_id, "revoke_api_key", "api_key", key_prefix, {"user_id": user_id})
            self._conn.commit()
            return int(cur.rowcount or 0)

    def record_admin_action(
        self,
        actor_id: str,
        action: str,
        target_type: str,
        target_id: str = "",
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        """线程安全记录外部业务扩展模块（如 RSI 进化舱）的管理员操作审计日志。"""
        with self._lock:
            self._audit(actor_id, action, target_type, target_id, detail)
            self._conn.commit()

    def revoke_share_link(self, actor_id: str, token: str) -> int:
        """用途: 吊销 3D 分享链接，返回删除条数（写审计）。"""
        with self._lock:
            cur = self._conn.execute("DELETE FROM share_links WHERE token = ?", (token,))
            self._audit(actor_id, "revoke_share_link", "share_link", token, {})
            self._conn.commit()
            return int(cur.rowcount or 0)
