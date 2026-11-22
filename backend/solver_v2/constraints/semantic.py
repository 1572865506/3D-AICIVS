"""货物装载语义规则编译（原型）。

目的：
    把货单自由文本中的装载要求，编译成显式、可审计的语义规则，
    而不是在求解器里用 `"门" in requirement` 这类关键词猜测。

模型字段：
    phase        装载阶段：FIRST（柜尾/最里面）、MAIN（主区）、DOOR_LAST（门封最后）
    zone         目标区域：REAR / MIDDLE / DOOR / ANY
    door_closure 是否属于门封闭合组：必须在门端连续段、最后装
    stack        堆叠语义：NORMAL / NO_TOP / FLOOR_ONLY / SELF_ONLY
    orientation  朝向语义：ANY / UPRIGHT_ONLY
    optionality  必需/可减少
    fragile      易碎标记（提示，不自动等价于不可压）
    priority     装载优先级（重货优先落地等）

用法：
    rules, diagnostics = compile_semantics(raw_items)
    buckets = sequence_buckets(rules)

注意：
    本模块是语义层原型，不改 UnifiedSolver；生产接入前需由算法/稳定性评审。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


class LoadingPhase(str, Enum):
    FIRST = "FIRST"          # 柜尾/最里面，先装
    MAIN = "MAIN"            # 主区
    DOOR_LAST = "DOOR_LAST"  # 门封闭合组，最后装


class SemanticZone(str, Enum):
    REAR = "REAR"
    MIDDLE = "MIDDLE"
    DOOR = "DOOR"
    ANY = "ANY"


class StackMode(str, Enum):
    NORMAL = "NORMAL"
    NO_TOP = "NO_TOP"        # 不可被压
    FLOOR_ONLY = "FLOOR_ONLY"
    SELF_ONLY = "SELF_ONLY"


class OrientationMode(str, Enum):
    ANY = "ANY"
    UPRIGHT_ONLY = "UPRIGHT_ONLY"


class Optionality(str, Enum):
    REQUIRED = "REQUIRED"
    OPTIONAL = "OPTIONAL"


class CargoPriority(str, Enum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"


@dataclass(frozen=True)
class SemanticRule:
    sku_id: str
    name: str
    phase: LoadingPhase = LoadingPhase.MAIN
    zone: SemanticZone = SemanticZone.ANY
    door_closure: bool = False
    stack: StackMode = StackMode.NORMAL
    orientation: OrientationMode = OrientationMode.ANY
    optionality: Optionality = Optionality.REQUIRED
    fragile: bool = False
    priority: CargoPriority = CargoPriority.NORMAL
    source_text: str = ""
    diagnostics: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_door_seal(self) -> bool:
        return self.door_closure or self.phase == LoadingPhase.DOOR_LAST or self.zone == SemanticZone.DOOR


_DOOR_RE = re.compile(
    r"封柜门|封门|门端|门区|最后放|最后装|door\s*seal|load\s*last|door\s*zone",
    re.IGNORECASE,
)
_REAR_RE = re.compile(r"最里面|最内|柜尾|后部|靠内|rear|deep|inner", re.IGNORECASE)
_MIDDLE_RE = re.compile(r"放中间|中部|中间|mid|middle|center", re.IGNORECASE)
_ANY_RE = re.compile(r"随意|任意位置|不限位置|不限制位置|无要求|自由摆放|anywhere|any\s*zone|free\s*placement", re.IGNORECASE)
_OPTIONAL_RE = re.compile(r"可以少放|可以减少|可减少|调节|按需|flexible|elastic", re.IGNORECASE)
_UPRIGHT_RE = re.compile(r"仅竖放|不可倒置|正立|竖放|向上|箭头朝上|不可侧放|不可躺|upright|this\s*side\s*up", re.IGNORECASE)
_NO_TOP_RE = re.compile(r"不可上压|不能压|不可压|禁止堆叠|不可叠放|no\s*stack|do\s*not\s*stack", re.IGNORECASE)
_FLOOR_RE = re.compile(r"必须落地|仅落地|不可叠|落地|floor\s*only", re.IGNORECASE)
_FRAGILE_RE = re.compile(r"易碎|玻璃|fragile|glass", re.IGNORECASE)
_HEAVY_RE = re.compile(r"重货|重物|重型|heavy", re.IGNORECASE)


def _text(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("requirement") or item.get("raw_requirement") or item.get("source_requirement_text") or "")
    return str(getattr(item, "raw_requirement", "") or getattr(item, "source_requirement_text", "") or "")


def _name(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("name") or "")
    return str(getattr(item, "name", "") or "")


def _sku(item: Any, index: int) -> str:
    if isinstance(item, dict):
        return str(item.get("sku") or item.get("skuId") or item.get("id") or f"SKU-{index}")
    return str(getattr(item, "sku_id", "") or f"SKU-{index}")


def compile_rule(item: Any, index: int = 0) -> SemanticRule:
    """把单条货单文本编译为语义规则；冲突以 diagnostics 返回，不静默吞掉。"""
    text = _text(item)
    name = _name(item)
    sku = _sku(item, index)
    diags: List[str] = []

    zones = []
    if _DOOR_RE.search(text):
        zones.append(SemanticZone.DOOR)
    if _REAR_RE.search(text):
        zones.append(SemanticZone.REAR)
    if _MIDDLE_RE.search(text):
        zones.append(SemanticZone.MIDDLE)
    if _ANY_RE.search(text):
        zones.append(SemanticZone.ANY)

    unique_zones = list(dict.fromkeys(zones))
    if len(unique_zones) > 1:
        diags.append("ZONE_CONFLICT:" + ",".join(z.value for z in unique_zones))
    if SemanticZone.DOOR in unique_zones:
        zone = SemanticZone.DOOR
        phase = LoadingPhase.DOOR_LAST
    elif SemanticZone.REAR in unique_zones:
        zone = SemanticZone.REAR
        phase = LoadingPhase.FIRST
    elif SemanticZone.MIDDLE in unique_zones:
        zone = SemanticZone.MIDDLE
        phase = LoadingPhase.MAIN
    else:
        zone = SemanticZone.ANY
        phase = LoadingPhase.MAIN

    door_closure = SemanticZone.DOOR in unique_zones

    stack = StackMode.NORMAL
    if _NO_TOP_RE.search(text):
        stack = StackMode.NO_TOP
    elif _FLOOR_RE.search(text):
        stack = StackMode.FLOOR_ONLY
    elif re.search(r"只可同款|self\s*stack|self\s*only", text, re.IGNORECASE):
        stack = StackMode.SELF_ONLY

    orientation = OrientationMode.UPRIGHT_ONLY if _UPRIGHT_RE.search(text) else OrientationMode.ANY
    optionality = Optionality.OPTIONAL if _OPTIONAL_RE.search(text) else Optionality.REQUIRED
    fragile = bool(_FRAGILE_RE.search(name) or _FRAGILE_RE.search(text))
    priority = CargoPriority.HIGH if _HEAVY_RE.search(text) else CargoPriority.NORMAL

    if stack == StackMode.FLOOR_ONLY and optionality == Optionality.OPTIONAL:
        # 不是冲突：可选件也可落地；仅记录语义，便于后续规则解释。
        pass

    return SemanticRule(
        sku_id=sku, name=name, phase=phase, zone=zone, door_closure=door_closure,
        stack=stack, orientation=orientation, optionality=optionality,
        fragile=fragile, priority=priority, source_text=text,
        diagnostics=tuple(diags),
    )


def compile_semantics(items: Iterable[Any]) -> Tuple[List[SemanticRule], List[str]]:
    """编译整张货单，返回规则与全局诊断。"""
    rules: List[SemanticRule] = []
    diagnostics: List[str] = []
    for i, item in enumerate(items):
        rule = compile_rule(item, i)
        rules.append(rule)
        for d in rule.diagnostics:
            diagnostics.append(f"{rule.sku_id}:{d}")
    door = [r for r in rules if r.is_door_seal]
    if door and any(r.phase != LoadingPhase.DOOR_LAST for r in door):
        diagnostics.append("DOOR_PHASE_INCONSISTENT")
    return rules, diagnostics


def sequence_buckets(rules: Sequence[SemanticRule]) -> Dict[LoadingPhase, List[SemanticRule]]:
    """按装载阶段分组；门封闭合组永远最后。"""
    buckets: Dict[LoadingPhase, List[SemanticRule]] = {
        LoadingPhase.FIRST: [], LoadingPhase.MAIN: [], LoadingPhase.DOOR_LAST: [],
    }
    for r in rules:
        buckets[r.phase].append(r)
    return buckets


def door_closure_skus(rules: Sequence[SemanticRule]) -> List[str]:
    return [r.sku_id for r in rules if r.is_door_seal]


def explain(rule: SemanticRule) -> Dict[str, Any]:
    """输出可审计解释，供 API/UI 展示，不是求解结果。"""
    return {
        "sku": rule.sku_id, "name": rule.name,
        "phase": rule.phase.value, "zone": rule.zone.value,
        "doorClosure": rule.door_closure, "stack": rule.stack.value,
        "orientation": rule.orientation.value, "optional": rule.optionality.value,
        "fragile": rule.fragile, "priority": rule.priority.value,
        "source": rule.source_text, "diagnostics": list(rule.diagnostics),
    }


__all__ = [
    "LoadingPhase", "SemanticZone", "StackMode", "OrientationMode",
    "Optionality", "CargoPriority", "SemanticRule", "compile_rule",
    "compile_semantics", "sequence_buckets", "door_closure_skus", "explain",
]
