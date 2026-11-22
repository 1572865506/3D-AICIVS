#!/usr/bin/env python3
"""生成窗口式堆叠前瞻搜索（WSLS）算法流程图。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "stack-lookahead-algorithm.png"
FONT = "/System/Library/Fonts/STHeiti Medium.ttc"
W, H = 1900, 1050
BG = (248, 250, 252)
INK = (15, 23, 42)
MUTED = (71, 85, 105)
GREEN = (15, 118, 110)
BLUE = (37, 99, 235)
ORANGE = (217, 119, 6)
RED = (220, 38, 38)
PURPLE = (124, 58, 237)
GRAY = (100, 116, 139)

F_T = ImageFont.truetype(FONT, 32)
F_S = ImageFont.truetype(FONT, 15)
F_H = ImageFont.truetype(FONT, 17)
F_B = ImageFont.truetype(FONT, 12)
F_SM = ImageFont.truetype(FONT, 11)


def tx(d, xy, s, f, c=INK, anchor="la"):
    d.text(xy, s, font=f, fill=c, anchor=anchor)


def box(d, x, y, w, h, title, lines, color=GRAY, fill=(255,255,255), header=True):
    d.rounded_rectangle((x,y,x+w,y+h), radius=12, fill=fill, outline=color, width=2)
    if header:
        d.rounded_rectangle((x,y,x+w,y+30), radius=12, fill=color)
        d.rectangle((x,y+18,x+w,y+30), fill=color)
        tx(d,(x+12,y+6),title,F_H,(255,255,255))
        yy=y+42
    else:
        tx(d,(x+12,y+10),title,F_H,INK)
        yy=y+38
    for line in lines:
        tx(d,(x+12,yy),line,F_B,MUTED)
        yy+=17


def arrow(d, pts, color=GREEN, width=3, dashed=False):
    import math
    for i in range(len(pts)-1):
        x1,y1=pts[i]; x2,y2=pts[i+1]
        if dashed:
            dist=math.hypot(x2-x1,y2-y1)
            if dist<1: continue
            for t in range(0,int(dist),11):
                t2=min(dist,t+6)
                d.line((x1+(x2-x1)*t/dist,y1+(y2-y1)*t/dist,
                        x1+(x2-x1)*t2/dist,y1+(y2-y1)*t2/dist), fill=color, width=width)
        else:
            d.line((x1,y1,x2,y2), fill=color, width=width)
    if len(pts)>=2:
        x1,y1=pts[-2]; x2,y2=pts[-1]; ang=math.atan2(y2-y1,x2-x1); s=10
        d.polygon([(x2,y2),
                   (x2-s*math.cos(ang-0.45), y2-s*math.sin(ang-0.45)),
                   (x2-s*math.cos(ang+0.45), y2-s*math.sin(ang+0.45))], fill=color)


def tag(d,x,y,s,color=GREEN):
    tw=d.textlength(s,font=F_SM)+12
    d.rounded_rectangle((x,y,x+tw,y+20),radius=5,fill=(255,255,255),outline=color,width=1)
    tx(d,(x+6,y+4),s,F_SM,color)


def main():
    img=Image.new("RGB",(W,H),BG); d=ImageDraw.Draw(img)
    tx(d,(40,26),"WSLS：窗口式堆叠前瞻搜索",F_T,INK)
    tx(d,(42,70),"决策单元从“单个箱子 candidate”提升为“柱位堆叠模板”；用未来 2–3 个 SKU 组合，束搜索 + 回溯 + LNS。",F_S,MUTED)

    # top flow
    y=120; h=150; w=240; xs=[30,290,550,810,1070,1330,1590]
    stages=[
        ("0 语义编译",["manifest 文本","→ SemanticRule","区域/阶段","门闭组/朝向/堆叠","/可选性"] ,PURPLE),
        ("1 容量/阶段",["门闭组体积","→ 门端段","非门货 → 主区","FIRST/MAIN","/DOOR_LAST"],BLUE),
        ("2 窗口",["next 2–3 SKU 类型","（不是 2–3 箱）","刚性/门封/稀缺","朝向优先","与 footprint 兼容"],ORANGE),
        ("3 模板枚举",["高度 DP / 有界 DFS","每层 SKU+朝向","总高 ≤ H","支撑/承重/层数","top-N 模板"],GREEN),
        ("4 束搜索/回溯",["top-B 模板","commit/rollback","柱位边界快照","时间/节点预算","失败回退贪心"],GREEN),
        ("5 LNS 修复",["移除空腔/低利用","/未装刚性附近柱位","重新枚举模板","刚性不降","目标改善才接受"],ORANGE),
        ("6 校验/API",["统一门禁","IndependentValidator","DeliveryGate","OutputAdapter","LoadingAPI"],RED),
    ]
    for i,(title,lines,color) in enumerate(stages):
        box(d,xs[i],y,w,h,title,lines,color)
        if i<len(stages)-1:
            arrow(d,[(xs[i]+w+2,y+75),(xs[i+1]-6,y+75)],GREEN,2)

    # template examples panel
    py=320
    box(d,40,py,720,250,"StackTemplate 示例（同一柱位 footprint）",[
        "柱位：base footprint = 0.833 × 0.53",
        "",
        "A  SKU-05 × 2 + SKU-08 × 3 + SKU-13 × 1",
        "   → 总高符合，顶部连续，后续可接薄件",
        "B  SKU-05 × 5（或到柜顶）",
        "   → 单柱体积大，但可能造成顶部台阶",
        "C  SKU-08 × 6 + SKU-13 × 2",
        "   → 适合薄件/剩余空间，但刚性贡献低",
        "",
        "每个模板都记录：base/layers/height/volume/rigid/zone/phase/stability",
    ],PURPLE)

    # search loop panel
    sx=790; sw=1070
    box(d,sx,py,sw,250,"搜索循环（柱位级，不逐箱展开）",[],GREEN)
    # inner boxes
    ix=[sx+20, sx+280, sx+540, sx+800]
    iy=py+45; iw=230; ih=150
    box(d,ix[0],iy,iw,ih,"Window",["next 2–3 SKU","remaining_qty","constraint tightness","door/main phase"],ORANGE,header=False)
    box(d,ix[1],iy,iw,ih,"Templates",["DP over height","orientation/support","top-N=20–50","gate prefilter"],GREEN,header=False)
    box(d,ix[2],iy,iw,ih,"Score",["rigid completion","gate/volume","cavity proxy","stability/scarce"],BLUE,header=False)
    box(d,ix[3],iy,iw,ih,"Beam/DFS",["top-B (4–8)","snapshot at column","commit or rollback","budget → fallback"],GREEN,header=False)
    for i in range(3):
        arrow(d,[(ix[i]+iw+2,iy+75),(ix[i+1]-6,iy+75)],GREEN,2)
    # loop back / snapshot
    arrow(d,[(ix[3]+iw//2,iy+ih+2),(ix[3]+iw//2,py+225),(ix[0]+iw//2,py+225),(ix[0]+iw//2,iy+ih+2)],ORANGE,2,dashed=True)
    tx(d,(sx+20,py+198),"state = placements + remaining + payload + bearing + spatial_index + phase",F_SM,MUTED)

    # constraints panel
    cy=600
    box(d,40,cy,880,165,"硬约束（任何模板/层都不能绕过）",[
        "1. 统一前置门禁：_check_candidate_validity_with_reason",
        "2. 独立验证器：IndependentGlobalValidator",
        "3. 交付门禁：DeliveryGate（PASS/WARN/REJECT）",
        "4. 门封阶段：门闭组只能在门区、最后装；容量不足显式 unplaced",
        "5. 禁止最终解后处理删箱；回滚只发生在搜索分支内",
        "6. 模型只做模板排序/建议，不生成 placement",
    ],RED)

    # objective panel
    box(d,950,cy,900,165,"目标（字典序 + 软评分）",[
        "硬：刚性完成 / gate 可交付 / 门区顺序 / 支撑碰撞",
        "1. 刚性完成率（required）",
        "2. Gate REJECT 最少 / PASS 最多",
        "3. 加权体积利用率",
        "4. 空腔 / 异常空洞 / 稳定性 / 重心",
        "5. 搜索节点/耗时（预算内）",
    ],BLUE)

    # comparison
    by=800
    box(d,40,by,960,145,"当前 vs WSLS：决策单元不同",[
        "当前：队列顺序 → 墙/列 pattern → 单箱 candidate → 补洞",
        "        早期选择锁定；空腔是结果；无整列回退",
        "WSLS：柱位 → 2–3 SKU 混合模板 → gate → 束搜索/回溯 → LNS",
        "        当前柱位为后续留空间；空腔在决策阶段估计；可回滚",
    ],GREEN)
    box(d,1030,by,820,145,"接入与验收",[
        "默认：stack_lookahead_enabled = False",
        "opt-in：K=2–3 / B=4–8 / 模板 20–50 / 节点 2000",
        "A/B：当前贪心 / LNS / WSLS(K2) / WSLS(K3) / WSLS+LNS",
        "验收：violations=0 / 刚性不降 / gate 不降 / 利用率↑ / 空腔↓ / L3",
    ],ORANGE)

    tx(d,(42,982),"关键：墙是搜索结果的一种形态，不是主目标；WSLS 只在柱位边界搜索，不对每个箱子做全组合展开。",F_SM,MUTED)
    tx(d,(42,1006),"详细字段/伪代码/复杂度/路线图见 docs/STACK_LOOKAHEAD_ALGORITHM.md；本图是方案图，不代表已接入生产。",F_SM,MUTED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT,"PNG")
    print(OUT)


if __name__=="__main__":
    main()
