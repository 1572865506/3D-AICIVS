#!/usr/bin/env python3
"""生成单 SKU 生命周期图（PNG）：manifest → CargoSKU → tensor/queue → candidate → gate → validator/API。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "sku-lifecycle.png"
FONT = "/System/Library/Fonts/STHeiti Medium.ttc"
W, H = 1920, 1420
BG = (248, 250, 252)
INK = (15, 23, 42)
MUTED = (71, 85, 105)
GREEN = (15, 118, 110)
BLUE = (37, 99, 235)
ORANGE = (217, 119, 6)
RED = (220, 38, 38)
PURPLE = (124, 58, 237)
GRAY = (100, 116, 139)

F_TITLE = ImageFont.truetype(FONT, 34)
F_SUB = ImageFont.truetype(FONT, 16)
F_H = ImageFont.truetype(FONT, 18)
F_T = ImageFont.truetype(FONT, 15)
F_B = ImageFont.truetype(FONT, 12)
F_S = ImageFont.truetype(FONT, 11)


def tx(d, xy, s, f, c=INK, anchor="la"):
    d.text(xy, s, font=f, fill=c, anchor=anchor)


def box(d, x, y, w, h, title, lines, fill=(255,255,255), outline=GRAY, header=None):
    d.rounded_rectangle((x, y, x+w, y+h), radius=12, fill=fill, outline=outline, width=2)
    if header:
        d.rounded_rectangle((x, y, x+w, y+30), radius=12, fill=outline)
        d.rectangle((x, y+18, x+w, y+30), fill=outline)
        tx(d, (x+12, y+7), header, F_T, (255,255,255))
    tx(d, (x+12, y+38), title, F_T, INK)
    yy = y + 62
    for line in lines:
        tx(d, (x+12, yy), line, F_B, MUTED)
        yy += 18


def arrow(d, pts, color=GREEN, width=3, dashed=False):
    import math
    for i in range(len(pts)-1):
        x1,y1 = pts[i]; x2,y2 = pts[i+1]
        if dashed:
            dist = math.hypot(x2-x1, y2-y1)
            if dist < 1: continue
            for t in range(0, int(dist), 11):
                t2 = min(dist, t+6)
                d.line((x1+(x2-x1)*t/dist, y1+(y2-y1)*t/dist,
                        x1+(x2-x1)*t2/dist, y1+(y2-y1)*t2/dist), fill=color, width=width)
        else:
            d.line((x1,y1,x2,y2), fill=color, width=width)
    if len(pts)>=2:
        x1,y1=pts[-2]; x2,y2=pts[-1]
        ang=math.atan2(y2-y1,x2-x1); s=11
        p1=(x2-s*math.cos(ang-0.45), y2-s*math.sin(ang-0.45))
        p2=(x2-s*math.cos(ang+0.45), y2-s*math.sin(ang+0.45))
        d.polygon([(x2,y2),p1,p2], fill=color)


def tag(d, x, y, s, color=GREEN):
    tw = d.textlength(s, font=F_S) + 12
    d.rounded_rectangle((x,y,x+tw,y+20), radius=5, fill=(255,255,255), outline=color, width=1)
    tx(d, (x+6,y+4), s, F_S, color)


def main():
    img=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(img)
    tx(d,(40,26),"单 SKU 生命周期：从 manifest 到 3D/API",F_TITLE,INK)
    tx(d,(42,74),"每个 SKU 都会经过：解析 → tensor/队列 → candidate → 前置门禁 → placement → 独立验证器/门禁 → API。",F_SUB,MUTED)
    tx(d,(42,100),"未装不是“消失”：它会在 remaining_qty / rejection_counts / unplaced_count 中留下痕迹。",F_SUB,MUTED)

    # stages
    xs=[40,350,660,970,1280,1590]
    y=150; w=280; h=430
    box(d,xs[0],y,w,h,"1. Manifest 原始行",[
        "sku / name",
        "w / d / h（产品尺寸）",
        "weight / quantity",
        "requirement 文本",
        "cargoProfileRef",
        "placement_rules",
        "",
        "字段仍是“业务输入”，",
        "没有统一坐标/语义。",
    ],header="RAW INPUT")
    box(d,xs[1],y,w,h,"2. InputAdapter CargoSKU",[
        "sku_id / name",
        "BoxDim(x,y,z)",
        "weight_kg（含归一化）",
        "QuantityPlan:",
        "  required/min/is_elastic",
        "OrientationPolicy",
        "StackingPolicy",
        "target_zone / packing_roles",
        "source_requirement_text",
        "",
        "到这里仍是“每 SKU 一份",
        "约束对象”，尚未放置。",
    ],header="PARSE / NORMALIZE")
    box(d,xs[2],y,w,h,"3. Tensor + 队列",[
        "_convert_cargo_skus_to_tensors",
        "UniversalCargoTensor:",
        "  dims / weight / qty",
        "  zone_preference",
        "  allow_flat / allow_side",
        "  must_be_on_floor / max_stack",
        "  is_elastic / category",
        "  orientations / priority",
        "",
        "remaining_qty[sku]",
        "sku_map[sku] / group 队列",
        "每次放置后 remaining_qty -= 1",
    ],header="SOLVER STATE")
    box(d,xs[3],y,w,h,"4. Candidate（逐箱）",[
        "当前 SKU 的 1 个待放实例",
        "candidate = {",
        "  sku_id, x, y, z,",
        "  dx, dy, dz, weight_kg,",
        "  orientation, context, step",
        "}",
        "",
        "来源：墙/列/层/锚点/",
        "gap/门区/弹性扫描",
        "",
        "每 SKU 的 required 个实例",
        "逐个尝试 candidate。",
    ],header="CANDIDATE LOOP")
    box(d,xs[4],y,w,h,"5. 统一前置门禁",[
        "_check_candidate_validity",
        "_with_reason(cand, placements)",
        "",
        "拒绝原因（计数）：",
        "OUT_OF_CONTAINER",
        "COLLISION",
        "INSUFFICIENT_SUPPORT",
        "CONSTRAINT_VIOLATION",
        "  payload / floor / stack",
        "  door zone / no-top / bearing",
        "",
        "通过 → _add_placement：",
        "append + bearing + spatial index",
    ],header="PRE-CHECK GATE",outline=RED)
    box(d,xs[5],y,w,h,"6. Final + API",[
        "_dicts_to_placements:",
        "  placement_id=plc_{step}_{sku}",
        "  instance_id=inst_{sku}_{step}",
        "  Placement(position/orientation)",
        "",
        "SolverSolution:",
        "  placements / unplaced_count",
        "  validation_result / telemetry",
        "",
        "IndependentGlobalValidator",
        "DeliveryGate (PASS/WARN/REJECT)",
        "OutputAdapter → placedBoxes",
        "LoadingAPIService → cargo/metrics",
    ],header="VALIDATE / OUTPUT",outline=BLUE)

    # arrows
    for i in range(5):
        arrow(d,[(xs[i]+w+4, y+220),(xs[i+1]-6, y+220)], GREEN)
    tag(d, xs[0]+w+6, y+188, "parse", GREEN)
    tag(d, xs[1]+w+6, y+188, "build", GREEN)
    tag(d, xs[2]+w+6, y+188, "try", GREEN)
    tag(d, xs[3]+w+6, y+188, "gate", RED)
    tag(d, xs[4]+w+6, y+188, "accept", GREEN)

    # rejection loop: stage 5 back to stage 4 (above boxes)
    arrow(d,[(xs[4]+70,y),(xs[4]+70,y-52),(xs[3]+210,y-52),(xs[3]+210,y-2)],RED,3,dashed=True)
    tag(d, xs[3]+120, y-74, "reject：记录 reason，换下一个 candidate", RED)
    # unplaced branch
    arrow(d,[(xs[4]+210,y+h),(xs[4]+210,y+h+42)],ORANGE,3)
    tag(d, xs[4]+224, y+h+10, "required 用尽仍无合法候选 → UNPLACED", ORANGE)

    # branch explanation
    ty=650
    tx(d,(42,ty),"三类 SKU 的分支与“未装”语义",F_H,INK)
    bx=[42,660,1278]; bw=580; bh=180
    box(d,bx[0],ty+30,bw,bh,"主区刚性 SKU",[
        "target=REAR/MIDDLE/ANY，is_elastic=False",
        "队列：main / wall / column / gap",
        "约束：支撑、层数、承重、碰撞、payload",
        "未装：是刚性缺口，必须进入 unplaced 报告；不能静默丢",
        "例子：SKU-05/SKU-07（14-SKU）",
    ],outline=GREEN)
    box(d,bx[1],ty+30,bw,bh,"门封刚性 SKU",[
        "target=DOOR，packing_role=DOOR_SEAL",
        "队列：door group，最后阶段连续段",
        "约束：门区、最后装、朝向、支撑",
        "未装：门区容量不足 → 显式报告；不得移到主区",
        "例子：SKU-02/SKU-03/SKU-04",
    ],outline=ORANGE)
    box(d,bx[2],ty+30,bw,bh,"门封弹性 / 可减少 SKU",[
        "target=DOOR，is_elastic=True（可减少）",
        "队列：弹性填充（刚性履行≥99% 后）",
        "约束：门区、支撑、不得挤占刚性",
        "未装：允许，但必须标记 optional；不能伪装成已满足",
        "例子：SKU-14",
    ],outline=PURPLE)

    # debug map
    dy=880
    tx(d,(42,dy),"每个 SKU 的排查路径（从结果反查）",F_H,INK)
    box(d,42,dy+30,600,150,"① 解析层",[
        "检查 CargoSKU.quantity.required / is_elastic",
        "检查 weight 归一化是否错误",
        "检查 target_zone / packing_roles 是否被 requirement 解析错",
        "检查 BoxDim 是否产品 L/W/H 映射错",
    ],outline=BLUE)
    box(d,660,dy+30,600,150,"② 队列/候选层",[
        "remaining_qty[sku] 是否始终为 0",
        "该 SKU 是否进入 group（door/main/elastic）",
        "是否有 pattern/column candidate",
        "弹性件是否被刚性 99% 门槛挡住",
    ],outline=GREEN)
    box(d,1278,dy+30,600,150,"③ 门禁/最终层",[
        "rejection_counts 的 OUT_OF_CONTAINER / COLLISION / SUPPORT",
        "CONSTRAINT_VIOLATION 的子原因（门区/层数/承重）",
        "IndependentGlobalValidator violations",
        "DeliveryGate blocked_by / warnings",
    ],outline=RED)

    # API fields
    ay=1070
    tx(d,(42,ay),"API 可见的 SKU 结果字段",F_H,INK)
    box(d,42,ay+30,900,135,"placedBoxes[]（每个已放置实例）",[
        "id / sku / name / weight / color / requirement",
        "x,y,z / w,h,d（legacy 坐标）+ canonical{x,y,z,dx,dy,dz}",
        "stepIndex / context / unloadStop",
        "数据源：Placement + CargoSKU metadata",
    ],outline=BLUE)
    box(d,970,ay+30,430,135,"cargo[]（SKU 目录）",[
        "id / sku / name / role / category",
        "weight / dimensions / orientation",
        "profile / stack / placement",
    ],outline=GREEN)
    box(d,1420,ay+30,458,135,"metrics / 质量",[
        "utilization / placedCount / unplacedCount",
        "delivery_gate / geometry_qa / cavities",
        "sequence_feasible / plans",
        "validator violations",
    ],outline=RED)

    tx(d,(42,1275),"关键：一个 SKU 不是只“进 solver”；它要经过 ①解析 ②tensor/队列 ③逐箱 candidate ④前置门禁 ⑤权威 placement ⑥独立验证器/门禁 ⑦API 映射。任何一步都可能让它变成 unplaced。",F_S,MUTED)
    tx(d,(42,1300),"模型/建议/人工编辑只能改 candidate 或选择，不绕过 ⑤/⑥；所有 sku_id 在整条链路中必须保持一致。",F_S,MUTED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT,"PNG")
    print(OUT)


if __name__=="__main__":
    main()
