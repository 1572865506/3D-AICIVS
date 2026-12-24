"""中文/英文摆放要求自然语言翻译器与结构化规则合并器。

用途:
    1. 将客户货单中的自然语言备注（如“封柜门”、“最后放”、“不可压”、“正立/向上”、
       “允许平放”、“可以减少点”、“最多堆3层”、“放底层”、“第2站”）结构化为标准
       placement_rules 字典，并生成前端展示标签与标准 requirement 文本；
    2. 支持从 Excel/CSV 显式规则列提取布尔/数值/朝向规则并合并覆盖自然语言推断。

输入/输出:
    输入原始摆放要求、品名备注及可选显式规则列字典；
    输出 placement_rules、规则标签列表、标准 requirement 文本及是否为配件附带行。

被谁调用:
    backend.importer.anomaly_healer
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .cell_sanitizer import is_placeholder, normalize_text

_DOOR_RE = re.compile(r"(最后放|最后装|最后上|封柜?门|放柜?门|贴门|靠门|近门|门口|门端|门区|door|last)", re.I)
_REAR_RE = re.compile(r"(最里面|最内|最深处|靠墙里|靠里|放?柜尾|最先放|最先装|rear|deepest|deep|first)", re.I)
_MID_RE = re.compile(r"(放中间|放中部|中间段?|中部|mid(?:dle)?|center)", re.I)
_ANY_ZONE_RE = re.compile(r"(随意|任意位置|不限位置|不限制位置|无要求|自由摆放|anywhere|any\s*zone|free\s*placement)", re.I)
_FLOOR_RE = re.compile(r"(仅放底层|只放底层|放底层|放最底层|底层落地|贴地|放最下|必须落地|必须贴地|必须置底|底置|floor\s*only|must\s*be\s*on\s*floor|bottom\s*only|ground\s*only)", re.I)
_NO_STACK_RE = re.compile(r"(不可压|不能压|禁止堆压|禁止压顶|不可压顶|不准压顶|不可上压|上方不可压货|勿压|不可叠放|禁止叠放|不压|放最上|顶层|易碎|fragile|no\s*stack|top\s*only)", re.I)
_UPRIGHT_RE = re.compile(r"(仅竖放|只竖放|不可平放|不能平放|严禁平放|禁止平放|不准平放|不得平放|不可倒置|禁止倒置|只能立放|必须竖放|正立|竖放|向上|箭头朝上|不可侧放|禁止侧放|不可躺|不可横放|upright|this\s*side\s*up|no[\s_-]*flat|no[\s_-]*side)", re.I)
_FLAT_ONLY_RE = re.compile(r"(必须平放|仅平放|只平放|flat[\s_-]*only|must\s*lay\s*flat)", re.I)
_ALLOW_ROTATE_RE = re.compile(r"(允许旋转|任意朝向|任意方向|6面可放|any\s*orientation|allow[\s_-]*rotation)", re.I)
_ALLOW_FLAT_RE = re.compile(r"(?<![不勿禁严])(?:允许平放|可(?:以)?平放)|(?<!not\s)(?<!no\s)allow[\s_-]*flat|(?<!not\s)can\s*lay\s*flat", re.I)
_ELASTIC_RE = re.compile(r"(可以少放|可以减少|可减少|减少点|少放|调节|按需|弹性|flexible|elastic)", re.I)
_LAYERS_RE = re.compile(r"(?:最多|限|不超过|max)\s*(?:堆|叠|码|放)?\s*(\d+)\s*(?:层|layers?)", re.I)
_STOP_RE = re.compile(r"(?:第\s*(\d+)\s*站|unload\s*stop\s*[:=]?\s*(\d+)|stop\s*[:=]?\s*(\d+))", re.I)
_ACCESSORY_RE = re.compile(r"(随主箱|同箱附带|混装在内|不单独占箱|含在主箱内)", re.I)
_FRAGILE_NAME_RE = re.compile(r"(易碎|fragile|玻璃)", re.I)


def parse_bool_rule(val: Any) -> Optional[bool]:
    """解析表格单元格中的布尔开关（是/否/true/false/1/0/允许/禁止）。"""
    txt = normalize_text(val).lower()
    if not txt or is_placeholder(txt):
        return None
    if txt in ("true", "1", "yes", "y", "是", "对", "允许", "开启", "必须"):
        return True
    if txt in ("false", "0", "no", "n", "否", "错", "禁止", "关闭", "不可", "不"):
        return False
    return None


def parse_orientation_value(val: Any) -> Optional[str]:
    """将显式朝向列字符串映射为标准枚举（upright / allow_flat / flat_only / any）。"""
    txt = normalize_text(val).lower()
    if not txt or is_placeholder(txt):
        return None
    if txt in ("upright", "flat_only", "allow_flat", "any", "allow_side"):
        return txt
    if _FLAT_ONLY_RE.search(txt):
        return "flat_only"
    if _ALLOW_ROTATE_RE.search(txt) or "任意" in txt:
        return "any"
    if _ALLOW_FLAT_RE.search(txt) or txt in ("是", "yes", "true", "1", "平放"):
        return "allow_flat"
    if _UPRIGHT_RE.search(txt) or txt in ("立放", "标准立放", "否", "no", "false", "0"):
        return "upright"
    return None


def normalize_placement_rules(
    req_text: Any,
    name_text: Any = "",
    explicit_cols: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """将摆放要求文本与可选显式规则列合并解析为结构化规则与展示标签。"""
    raw = normalize_text(req_text)
    name = normalize_text(name_text)
    combined = f"{raw} {name}".strip()

    rules: Dict[str, Any] = {
        "zone_preference": "ANY",
        "is_door_stopper": False,
        "allow_stacking_on_top": True,
        "upright_only": False,
        "must_be_on_floor": False,
        "is_elastic": False,
    }
    tags: List[str] = []
    # 未显式声明纵向区段时默认「随意放置(ANY)」，避免人为锁死中间段导致两头空间浪费
    req_label = "随意放置"
    is_acc = bool(_ACCESSORY_RE.search(combined))

    if raw and not is_placeholder(raw):
        if _DOOR_RE.search(raw):
            rules["zone_preference"] = "DOOR"
            rules["is_door_stopper"] = True
            tags.append("贴门/最后放")
            req_label = "封柜门"
        elif _REAR_RE.search(raw):
            rules["zone_preference"] = "REAR"
            tags.append("最里面/先装")
            req_label = "放柜子最里面"
        elif _MID_RE.search(raw):
            rules["zone_preference"] = "MIDDLE"
            req_label = "放中间"
        elif _ANY_ZONE_RE.search(raw):
            rules["zone_preference"] = "ANY_EXPLICIT"
            tags.append("不限位置")
            req_label = "随意放置"

        if _FLOOR_RE.search(raw):
            rules["must_be_on_floor"] = True
            tags.append("底层落地")

        if _NO_STACK_RE.search(raw):
            rules["allow_stacking_on_top"] = False
            rules["max_stack_layers"] = 1
            tags.append("不可叠压")
        if _FRAGILE_NAME_RE.search(combined):
            # 仅标记易碎属性并交给后端定量承重/禁重货压顶保护；
            # 未显式指定“不可叠压”时，不强行一刀切锁死为单层绝不压顶。
            rules["fragile"] = True
            if "易碎防压" not in tags:
                tags.append("易碎防压")

        if _FLAT_ONLY_RE.search(raw):
            rules["allowed_orientation"] = "flat_only"
            rules["upright_only"] = False
            tags.append("仅限平放")
        elif _ALLOW_ROTATE_RE.search(raw):
            rules["allowed_orientation"] = "any"
            rules["upright_only"] = False
            tags.append("任意朝向")
        elif _ALLOW_FLAT_RE.search(raw):
            rules["allowed_orientation"] = "allow_flat"
            rules["upright_only"] = False
            tags.append("允许平放")
        elif _UPRIGHT_RE.search(raw):
            rules["allowed_orientation"] = "upright"
            rules["upright_only"] = True
            tags.append("正立向上")

        m_layers = _LAYERS_RE.search(raw)
        if m_layers:
            max_l = max(1, int(m_layers.group(1)))
            rules["max_stack_layers"] = max_l
            tags.append(f"限堆{max_l}层")

        if _ELASTIC_RE.search(raw):
            rules["is_elastic"] = True
            tags.append("弹性可少装")

        m_stop = _STOP_RE.search(raw)
        if m_stop:
            stop_num = next((int(g) for g in m_stop.groups() if g), None)
            if stop_num and stop_num >= 1:
                rules["unload_stop"] = stop_num
                tags.append(f"第{stop_num}站")
    elif name and _FRAGILE_NAME_RE.search(name):
        rules["fragile"] = True
        tags.append("易碎防压")

    # 合并 Excel/CSV 显式结构化规则列（显式列优先级最高）
    if explicit_cols:
        ori_v = parse_orientation_value(explicit_cols.get("allowed_orientation"))
        if ori_v:
            rules["allowed_orientation"] = ori_v
            rules["upright_only"] = (ori_v == "upright")
            tag_map = {"upright": "正立向上", "allow_flat": "允许平放", "flat_only": "仅限平放", "any": "任意朝向", "allow_side": "允许侧放"}
            if tag_map.get(ori_v) and tag_map[ori_v] not in tags:
                tags.append(tag_map[ori_v])

        ml = explicit_cols.get("max_stack_layers")
        if isinstance(ml, (int, float)) and int(ml) >= 1:
            rules["max_stack_layers"] = int(ml)
            t = f"限堆{int(ml)}层"
            if t not in tags:
                tags.append(t)

        mb = explicit_cols.get("max_bearing_kg")
        if isinstance(mb, (int, float)) and float(mb) > 0:
            rules["max_bearing_kg"] = round(float(mb), 2)
            tags.append(f"承重≤{mb:g}kg")

        mp = explicit_cols.get("max_pressure_kg_m2")
        if isinstance(mp, (int, float)) and float(mp) > 0:
            rules["max_pressure_kg_m2"] = round(float(mp), 2)
            tags.append(f"压强≤{mp:g}")

        mf = parse_bool_rule(explicit_cols.get("must_be_on_floor"))
        if mf is True:
            rules["must_be_on_floor"] = True
            if "底层落地" not in tags:
                tags.append("底层落地")

        at = parse_bool_rule(explicit_cols.get("allow_stacking_on_top"))
        if at is False:
            rules["allow_stacking_on_top"] = False
            if "不可叠压" not in tags:
                tags.append("不可叠压")
        elif at is True:
            rules["allow_stacking_on_top"] = True

        el = parse_bool_rule(explicit_cols.get("is_elastic"))
        if el is not None:
            rules["is_elastic"] = el
            if el and "弹性可少装" not in tags:
                tags.append("弹性可少装")

        us = explicit_cols.get("unload_stop")
        if isinstance(us, (int, float)) and int(us) >= 1:
            rules["unload_stop"] = int(us)
            t = f"第{int(us)}站"
            if t not in tags:
                tags.append(t)

        fr = parse_bool_rule(explicit_cols.get("fragile"))
        if fr is not None:
            rules["fragile"] = fr
            if fr and "易碎防压" not in tags:
                tags.append("易碎防压")

    # 统一组合 requirement，确保下游与 UI 不丢失封门 / 弹性等关键语义
    final_req = req_label
    if rules["is_elastic"] and "可以少放" not in final_req and "可以减少" not in final_req:
        final_req = f"{final_req}; 可以减少点"

    return {
        "raw": raw,
        "requirement": final_req,
        "logistics_note": "" if is_placeholder(raw) else (raw if raw != final_req else ""),
        "placement_rules": rules,
        "rule_tags": tags,
        "is_accessory_note": is_acc,
    }
