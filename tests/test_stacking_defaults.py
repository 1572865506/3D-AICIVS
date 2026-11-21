"""Stacking default semantics: fragile names must not imply no-top-stack.

回归背景：
    commit 3d26001 在 InputAdapter 中新增“名称含玻璃/易碎 → allow_stacking_on_top=False”
    的推断，导致 81-SKU 用例中 SKU-74/75/76（液晶玻璃）变成不可上压，
    全量填充率从 73.19% 掉到 42.03%。

业务语义：
    货单未显式声明 `allowStackingOnTop=false` / `maxStackLayers` / `mustBeOnFloor`
    时，默认仍为可上压（与 81-SKU 用例描述“unlimited stack/bearing”一致）；
    “不可压”必须由业务显式给出，不能仅凭名称推断。
"""

from __future__ import annotations

from backend.solver_v2.api.adapter import InputAdapter


def _parse(extra=None):
    item = {
        "sku": "GLASS-01",
        "name": "19寸液晶玻璃",
        "w": 0.49,
        "d": 0.28,
        "h": 0.35,
        "weight": 11.8,
        "quantity": 10,
    }
    if extra:
        item.update(extra)
    return InputAdapter.parse_cargo_list([item])[0]


def test_fragile_name_does_not_imply_no_top_stack():
    sku = _parse()
    assert sku.stacking_policy.allow_stacking_on_top is True


def test_explicit_no_top_stack_is_preserved():
    sku = _parse({"allowStackingOnTop": False})
    assert sku.stacking_policy.allow_stacking_on_top is False


def test_non_fragile_name_default_is_stackable():
    sku = InputAdapter.parse_cargo_list([{
        "sku": "NORMAL-01",
        "name": "普通纸箱",
        "w": 0.5,
        "d": 0.4,
        "h": 0.3,
        "weight": 10,
        "quantity": 5,
    }])[0]
    assert sku.stacking_policy.allow_stacking_on_top is True
