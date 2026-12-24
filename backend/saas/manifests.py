"""
用途: 用户「货单库」持久化层。让登录用户把自己的货单（SKU 明细 + 柜型 + 备注）保存到 SaaS 主库，
      下次直接载入，无需重复导入 Excel。
输入: db_path（与 SaaS 主库同路径）、user_id、货单名称、SKU 明细列表、柜型代码。
输出: 货单记录字典（列表接口不含 payload，单条接口含 payload）；所有读写按 user_id 强制隔离。
被谁调用: backend/server.py 的 /api/v1/manifests 路由、backend/saas/__init__.py 导出、单元测试。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# 单用户最多保存的货单数量（防止滥用占满磁盘）
MAX_MANIFESTS_PER_USER = 50
# 单个货单 payload 上限（字节），约 1MB，足够 5000 行 SKU
MAX_PAYLOAD_BYTES = 1_000_000
# 货单名称长度上限
MAX_NAME_LEN = 60


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_items(items: Any) -> List[Dict[str, Any]]:
    """
    用途: 校验并归一化 SKU 明细列表，保证入库结构稳定。
    输入: items —— 前端传来的 SKU 数组，每项至少含 sku / quantity。
    输出: 归一化后的列表（保留原始字段，剔除不可序列化值）。
    异常: ValueError('EMPTY_ITEMS' | 'INVALID_ITEMS' | 'PAYLOAD_TOO_LARGE')。
    """
    if not isinstance(items, list) or not items:
        raise ValueError("EMPTY_ITEMS")
    cleaned: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise ValueError("INVALID_ITEMS")
        item = dict(raw)
        # 颜色等前端字段可能出现 undefined，序列化时统一丢弃
        cleaned.append({k: v for k, v in item.items() if v is not None})
    try:
        payload = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("INVALID_ITEMS") from exc
    if len(payload.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("PAYLOAD_TOO_LARGE")
    return cleaned


def normalize_name(name: Any) -> str:
    """用途: 归一化货单名称（去空白、限长）。输入: 任意名称；输出: 合法名称字符串。"""
    text = str(name or "").strip()
    if not text:
        text = "未命名货单"
    return text[:MAX_NAME_LEN]


class ManifestStore:
    """
    用途: 线程安全的「货单库」SQLite 存储引擎，独立建表但复用 SaaS 主库文件。
    输入: db_path —— SQLite 文件路径或 ":memory:"；缺省读取 AICIVS_SAAS_DB 或 data/saas.db。
    输出: 提供 list / get / create / delete / count 方法。
    被谁调用: backend/server.py（单例 MANIFEST_STORE）与单元测试。
    """

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        resolved = db_path or os.environ.get("AICIVS_SAAS_DB") or "data/saas.db"
        self.db_path = str(resolved)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS saved_manifests (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    container_type TEXT NOT NULL DEFAULT '',
                    sku_count INTEGER NOT NULL DEFAULT 0,
                    total_quantity INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_manifests_user ON saved_manifests(user_id, updated_at DESC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _meta(row: sqlite3.Row) -> Dict[str, Any]:
        """用途: 行转元数据字典（不含 payload，列表接口用）。"""
        return {
            "id": row["id"],
            "name": row["name"],
            "container_type": row["container_type"],
            "sku_count": int(row["sku_count"] or 0),
            "total_quantity": int(row["total_quantity"] or 0),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _row_to_dict(self, row: sqlite3.Row, with_payload: bool) -> Dict[str, Any]:
        data = self._meta(row)
        if with_payload:
            try:
                data["items"] = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                data["items"] = []
        return data

    def count(self, user_id: str) -> int:
        """用途: 统计某用户已保存的货单数量。"""
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) AS n FROM saved_manifests WHERE user_id = ?", (user_id,))
            return int(cur.fetchone()["n"])

    def list(self, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """用途: 列出某用户的货单（按更新时间倒序，不含 payload）。"""
        capped = max(1, min(int(limit or 50), MAX_MANIFESTS_PER_USER))
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM saved_manifests WHERE user_id = ? ORDER BY updated_at DESC, created_at DESC LIMIT ?",
                (user_id, capped),
            )
            return [self._meta(row) for row in cur.fetchall()]

    def get(self, user_id: str, manifest_id: str) -> Optional[Dict[str, Any]]:
        """用途: 读取单条货单（含 payload）；不存在或不属于该用户时返回 None。"""
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM saved_manifests WHERE id = ? AND user_id = ?", (manifest_id, user_id)
            )
            row = cur.fetchone()
            return self._row_to_dict(row, True) if row else None

    def create(
        self,
        user_id: str,
        name: Any,
        items: Any,
        container_type: Any = "",
        overwrite_id: str = "",
    ) -> Dict[str, Any]:
        """
        用途: 新建（或覆盖同 ID）一条货单记录。
        输入: user_id；name；items（SKU 明细）；container_type（柜型代码）；overwrite_id（可选，覆盖已有条目）。
        输出: 货单元数据 + payload。
        异常: ValueError('QUOTA_EXCEEDED' | 'EMPTY_ITEMS' | 'INVALID_ITEMS' | 'PAYLOAD_TOO_LARGE' | 'NOT_FOUND')。
        """
        clean_items = normalize_items(items)
        clean_name = normalize_name(name)
        clean_type = str(container_type or "")[:40]
        sku_count = len(clean_items)
        total_qty = 0
        for item in clean_items:
            try:
                total_qty += int(float(item.get("quantity") or 0))
            except (TypeError, ValueError):
                continue
        payload = json.dumps(clean_items, ensure_ascii=False, separators=(",", ":"))
        now = _utc_now()

        with self._lock:
            if overwrite_id:
                cur = self._conn.execute(
                    "SELECT id FROM saved_manifests WHERE id = ? AND user_id = ?", (overwrite_id, user_id)
                )
                if not cur.fetchone():
                    raise ValueError("NOT_FOUND")
                self._conn.execute(
                    """UPDATE saved_manifests
                       SET name = ?, container_type = ?, sku_count = ?, total_quantity = ?,
                           payload_json = ?, updated_at = ?
                       WHERE id = ? AND user_id = ?""",
                    (clean_name, clean_type, sku_count, total_qty, payload, now, overwrite_id, user_id),
                )
                self._conn.commit()
                return self.get(user_id, overwrite_id) or {}

            if self.count(user_id) >= MAX_MANIFESTS_PER_USER:
                raise ValueError("QUOTA_EXCEEDED")

            manifest_id = uuid.uuid4().hex
            self._conn.execute(
                """INSERT INTO saved_manifests
                   (id, user_id, name, container_type, sku_count, total_quantity, payload_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (manifest_id, user_id, clean_name, clean_type, sku_count, total_qty, payload, now, now),
            )
            self._conn.commit()
            return self.get(user_id, manifest_id) or {}

    def delete(self, user_id: str, manifest_id: str) -> bool:
        """用途: 删除某用户的货单；返回是否删除成功（不存在或越权返回 False）。"""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM saved_manifests WHERE id = ? AND user_id = ?", (manifest_id, user_id)
            )
            self._conn.commit()
            return cur.rowcount > 0
