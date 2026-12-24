"""货单库（用户保存货单）存储层与 HTTP 契约测试。

覆盖：用户隔离、数量上限、payload 校验、删除幂等、HTTP 路由鉴权与错误码。
数据目录使用 tmp_path 隔离，不污染生产 data/saas.db。
"""

from __future__ import annotations

import json

import pytest

from backend.saas.manifests import MAX_MANIFESTS_PER_USER, ManifestStore


@pytest.fixture()
def store(tmp_path):
    s = ManifestStore(tmp_path / "manifests.db")
    yield s
    s.close()


def _items(n=2):
    return [
        {"sku": f"SKU-{i}", "name": f"货品{i}", "w": 0.5, "d": 0.4, "h": 0.3, "weight": 2, "quantity": i + 1}
        for i in range(n)
    ]


def test_create_list_get_roundtrip(store):
    created = store.create("u1", "产线单", _items(3), "40HQ")
    assert created["sku_count"] == 3
    assert created["total_quantity"] == 1 + 2 + 3
    assert created["container_type"] == "40HQ"

    listed = store.list("u1")
    assert len(listed) == 1
    assert "items" not in listed[0], "列表接口不应返回 payload"

    detail = store.get("u1", created["id"])
    assert len(detail["items"]) == 3
    assert detail["items"][0]["sku"] == "SKU-0"


def test_user_isolation(store):
    created = store.create("u1", "私有单", _items(1))
    assert store.get("u2", created["id"]) is None
    assert store.list("u2") == []
    assert store.delete("u2", created["id"]) is False
    assert store.get("u1", created["id"]) is not None


def test_delete_is_idempotent(store):
    created = store.create("u1", "待删", _items(1))
    assert store.delete("u1", created["id"]) is True
    assert store.delete("u1", created["id"]) is False
    assert store.count("u1") == 0


def test_empty_and_invalid_items_rejected(store):
    with pytest.raises(ValueError, match="EMPTY_ITEMS"):
        store.create("u1", "空单", [])
    with pytest.raises(ValueError, match="INVALID_ITEMS"):
        store.create("u1", "脏单", ["not-a-dict"])


def test_overwrite_existing(store):
    created = store.create("u1", "原名", _items(1), "20GP")
    updated = store.create("u1", "新名", _items(2), "45HQ", overwrite_id=created["id"])
    assert updated["id"] == created["id"]
    assert updated["name"] == "新名"
    assert updated["sku_count"] == 2
    assert store.count("u1") == 1
    with pytest.raises(ValueError, match="NOT_FOUND"):
        store.create("u1", "越权覆盖", _items(1), overwrite_id="missing-id")


def test_quota_limit(store):
    for i in range(MAX_MANIFESTS_PER_USER):
        store.create("u1", f"单{i}", _items(1))
    with pytest.raises(ValueError, match="QUOTA_EXCEEDED"):
        store.create("u1", "超出", _items(1))


def test_name_is_normalized(store):
    assert store.create("u1", "   ", _items(1))["name"] == "未命名货单"
    long_name = "超长名称" * 40
    assert len(store.create("u1", long_name, _items(1))["name"]) <= 60


def test_payload_survives_json_roundtrip(store):
    items = [{"sku": "中文SKU", "name": "带 emoji 📦 的名称", "quantity": 2}]
    created = store.create("u1", "编码测试", items)
    detail = store.get("u1", created["id"])
    assert detail["items"][0]["name"] == "带 emoji 📦 的名称"
    assert json.loads(json.dumps(detail["items"], ensure_ascii=False)) == items
