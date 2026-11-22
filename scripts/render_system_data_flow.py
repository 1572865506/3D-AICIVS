#!/usr/bin/env python3
"""生成《3D-AICIVS 系统数据流》总览图（PNG）。

数据来源：backend/server.py、backend/api/service.py、backend/api/orders.py、
backend/feedback、backend/solver_v2/{api,constraints,solver,validation,loading,planning}、
frontend/src。仅文档用途，不改业务代码。
"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "system-data-flow.png"
FONT = "/System/Library/Fonts/STHeiti Medium.ttc"

W, H = 1900, 1140
BG = (248, 250, 252)
INK = (15, 23, 42)
MUTED = (71, 85, 105)
GREEN = (15, 118, 110)
BLUE = (37, 99, 235)
ORANGE = (217, 119, 6)
RED = (220, 38, 38)
GRAY = (71, 85, 105)
PURPLE = (124, 58, 237)

LANE_CLIENT = (236, 253, 245)
LANE_API = (239, 246, 255)
LANE_SOLVER = (250, 245, 255)
LANE_DATA = (255, 251, 235)

F_TITLE = ImageFont.truetype(FONT, 34)
F_SUB = ImageFont.truetype(FONT, 16)
F_LANE = ImageFont.truetype(FONT, 18)
F_BOX_T = ImageFont.truetype(FONT, 17)
F_BOX_B = ImageFont.truetype(FONT, 13)
F_LABEL = ImageFont.truetype(FONT, 13)
F_SMALL = ImageFont.truetype(FONT, 12)


def text(d, xy, s, font, fill=INK, anchor="la"):
    d.text(xy, s, font=font, fill=fill, anchor=anchor)


def box(d, x, y, w, h, title, body="", fill=(255, 255, 255), outline=GRAY, dashed=False):
    d.rounded_rectangle((x, y, x + w, y + h), radius=12, fill=fill, outline=outline, width=2)
    text(d, (x + 14, y + 10), title, F_BOX_T, INK)
    if body:
        lines = body.split("\n")
        for i, line in enumerate(lines):
            text(d, (x + 14, y + 38 + i * 19), line, F_BOX_B, MUTED)
    if dashed:
        # 简单虚线边（紫色规划中）
        for i in range(x + 12, x + w - 12, 14):
            d.line((i, y, min(i + 7, x + w - 12), y), fill=PURPLE, width=3)
            d.line((i, y + h, min(i + 7, x + w - 12), y + h), fill=PURPLE, width=3)


def arrow(d, pts, color=GREEN, width=3, dashed=False, head=True):
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        if dashed:
            # 沿直线画短段
            dist = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
            if dist <= 1:
                continue
            step = 12
            for t in range(0, int(dist), step):
                t2 = min(dist, t + 7)
                d.line((x1 + (x2 - x1) * t / dist, y1 + (y2 - y1) * t / dist,
                        x1 + (x2 - x1) * t2 / dist, y1 + (y2 - y1) * t2 / dist),
                       fill=color, width=width)
        else:
            d.line((x1, y1, x2, y2), fill=color, width=width)
    if head and len(pts) >= 2:
        x1, y1 = pts[-2]
        x2, y2 = pts[-1]
        import math
        ang = math.atan2(y2 - y1, x2 - x1)
        size = 12
        p1 = (x2 - size * math.cos(ang - 0.45), y2 - size * math.sin(ang - 0.45))
        p2 = (x2 - size * math.cos(ang + 0.45), y2 - size * math.sin(ang + 0.45))
        d.polygon([(x2, y2), p1, p2], fill=color)


def tag(d, x, y, s, color=GREEN):
    tw = d.textlength(s, font=F_LABEL) + 12
    d.rounded_rectangle((x, y, x + tw, y + 22), radius=6, fill=(255, 255, 255), outline=color, width=1)
    text(d, (x + 6, y + 4), s, F_LABEL, color)


def main():
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    text(d, (44, 28), "3D-AICIVS 系统数据流（代码路径版）", F_TITLE, INK)
    text(d, (46, 76), "单柜装载 · 订单多柜 · 独立校验/门禁 · 人工编辑 · 反馈学习 · 运营后台", F_SUB, MUTED)

    # 图例
    lx, ly = 1370, 28
    d.rounded_rectangle((lx, ly, lx + 480, ly + 86), radius=10, fill=(255, 255, 255), outline=(203, 213, 225), width=1)
    legend = [("主装柜链路", GREEN), ("订单多柜", BLUE), ("反馈/学习", ORANGE),
              ("校验/门禁", RED), ("管理/鉴权", GRAY), ("语义层（规划中）", PURPLE)]
    for i, (name, c) in enumerate(legend):
        col = i % 3
        row = i // 3
        x = lx + 16 + col * 150
        y = ly + 16 + row * 34
        d.line((x, y + 7, x + 24, y + 7), fill=c, width=3)
        text(d, (x + 32, y), name, F_SMALL, MUTED)

    # 泳道
    for (x, y, w, h, title, fill) in [
        (40, 130, 360, 650, "① 客户端 / 前端", LANE_CLIENT),
        (430, 130, 410, 650, "② API / 编排", LANE_API),
        (870, 130, 1000, 650, "③ 求解 / 校验 / 门禁", LANE_SOLVER),
    ]:
        d.rounded_rectangle((x, y, x + w, y + h), radius=16, fill=fill, outline=(203, 213, 225), width=1)
        text(d, (x + 16, y + 10), title, F_LANE, INK)

    # 客户端
    box(d, 60, 176, 320, 66, "浏览器 UI", "index.html · frontend/src · 3D 场景", (255, 255, 255), GREEN)
    box(d, 60, 260, 320, 64, "货单 / 柜型输入", "manifest · container · 约束文本", (255, 255, 255), GREEN)
    box(d, 60, 342, 320, 64, "人工编辑 P2", "move/rotate/lock/swap/delete/add", (255, 255, 255), ORANGE)
    box(d, 60, 424, 320, 64, "订单规划 M1–M3", "多柜 · 一柜多站 · 柜型选择", (255, 255, 255), BLUE)
    box(d, 60, 506, 320, 58, "专家标注 / 方案采用 P0", "candidate · chosen · recommended", (255, 255, 255), ORANGE)
    box(d, 60, 582, 320, 58, "运营后台 admin.html", "用户/订单/用量/审计/反馈", (255, 255, 255), GRAY)
    box(d, 60, 658, 320, 58, "结果消费", "3D 装柜 · 装载序列 · 导出", (255, 255, 255), GREEN)

    # API
    box(d, 450, 176, 380, 58, "backend/server.py", "路由 · 鉴权 · 限流 · 静态服务", (255, 255, 255), GRAY)
    box(d, 450, 252, 380, 82, "LoadingAPIService", "JobStore(LRU) · plans · sequence/export", (255, 255, 255), GREEN)
    box(d, 450, 352, 380, 68, "OrderPlanService", "拆单 → 每柜 UnifiedSolver → job", (255, 255, 255), BLUE)
    box(d, 450, 438, 380, 82, "Feedback API", "suggest · validate · edits\nsessions · plan-adoption", (255, 255, 255), ORANGE)
    box(d, 450, 538, 380, 64, "Admin API + SaaS Store", "admin_store · 配额 · 审计", (255, 255, 255), GRAY)
    box(d, 450, 620, 380, 54, "Auth / Billing", "register · login · checkout · share", (255, 255, 255), GRAY)

    # 求解
    box(d, 910, 168, 390, 56, "InputAdapter", "container/manifest → CargoSKU/Container", (255, 255, 255), GREEN)
    box(d, 910, 244, 390, 56, "SemanticRule 语义规则", "区域/阶段/门闭组/朝向/堆叠/可选", (255, 255, 255), PURPLE, dashed=True)
    box(d, 910, 320, 390, 64, "Precheck + Policy", "config_precheck · build_product_options · scenario", (255, 255, 255), GREEN)
    box(d, 910, 404, 390, 120, "UnifiedSolver", "PASS1–4 / 4.5 / 4.6 · LNS\n统一候选门禁 · 支撑/碰撞/朝向", (255, 255, 255), GREEN)
    box(d, 1350, 404, 480, 70, "IndependentGlobalValidator", "10 维独立校验：碰撞/支撑/层数/朝向/载重", (255, 255, 255), RED)
    box(d, 1350, 494, 480, 60, "SequencePlanner", "拓扑装载顺序 · 门封最后 · 可执行性", (255, 255, 255), RED)
    box(d, 1350, 574, 480, 80, "Evaluation + DeliveryGate", "plan score · gate PASS/WARN/REJECT\ngeometry_qa / cavities", (255, 255, 255), RED)
    box(d, 910, 548, 390, 60, "OutputAdapter", "legacy response · placedBoxes · metrics", (255, 255, 255), GREEN)
    # 数据层
    d.rounded_rectangle((40, 800, 1860, 1100), radius=16, fill=LANE_DATA, outline=(203, 213, 225), width=1)
    text(d, (56, 812), "④ 数据 / 反馈 / 学习 / 运营", F_LANE, INK)
    box(d, 60, 850, 300, 92, "data/feedback.db", "plan_feedback\nedit_events · edit_sessions", (255, 255, 255), ORANGE)
    box(d, 60, 958, 300, 52, "data/annotations/*.jsonl", "专家候选选择 P0", (255, 255, 255), ORANGE)
    box(d, 400, 850, 300, 92, "训练集", "plan_ranking_dataset.jsonl\nedit_dataset.jsonl", (255, 255, 255), ORANGE)
    box(d, 400, 958, 300, 52, "data/models/*.json", "plan_ranker · edit_ranker", (255, 255, 255), ORANGE)
    box(d, 740, 850, 300, 92, "data/saas.db", "users · orders · quota\naudit · shares", (255, 255, 255), GRAY)
    box(d, 740, 958, 300, 52, "作业/候选缓存", "LoadingJobStore（JVM 内存）", (255, 255, 255), GRAY)
    box(d, 1080, 850, 340, 92, "scripts/", "build_*_dataset · train_*_ranker\nevaluate_feedback · flywheel_smoke", (255, 255, 255), ORANGE)
    box(d, 1080, 958, 340, 52, "评估 / 看板", "A/B · gate 分布 · 空腔 KPI", (255, 255, 255), ORANGE)
    box(d, 1460, 850, 360, 160, "研究原型（不进生产）", "门区块 · 局部降层 · 刚性救援\n空腔填充 · 语义编译（部分）\n必须在验证器/门禁下实验", (255, 255, 255), PURPLE, dashed=True)

    # 主链路箭头
    arrow(d, [(380, 292), (450, 210)], GREEN, 3)
    tag(d, 382, 240, "① job/parse", GREEN)
    arrow(d, [(830, 205), (910, 194)], GREEN, 3)
    tag(d, 832, 178, "② adapter", GREEN)
    arrow(d, [(1105, 224), (1105, 244)], GREEN, 3)
    arrow(d, [(1105, 300), (1105, 320)], GREEN, 3)
    arrow(d, [(1105, 384), (1105, 404)], GREEN, 3)
    arrow(d, [(1300, 440), (1350, 438)], RED, 3)
    tag(d, 1235, 414, "候选门禁", RED)
    arrow(d, [(1590, 474), (1590, 494)], RED, 3)
    arrow(d, [(1590, 554), (1590, 574)], RED, 3)
    arrow(d, [(1350, 610), (1300, 600)], RED, 3)
    tag(d, 1245, 612, "结果+gate", RED)
    arrow(d, [(910, 578), (840, 578), (840, 300), (830, 300)], GREEN, 3)
    tag(d, 744, 548, "③ result", GREEN)
    arrow(d, [(450, 290), (410, 290), (410, 686), (380, 686)], GREEN, 3)
    tag(d, 200, 742, "④ /loading/{id}", GREEN)

    # 人工编辑/反馈
    arrow(d, [(380, 374), (450, 478)], ORANGE, 3)
    tag(d, 386, 414, "P2 编辑", ORANGE)
    arrow(d, [(830, 460), (910, 460)], ORANGE, 3)
    tag(d, 840, 432, "validate", ORANGE)
    arrow(d, [(830, 492), (830, 850)], ORANGE, 3)
    tag(d, 844, 790, "写事件", ORANGE)
    arrow(d, [(660, 462), (660, 850)], ORANGE, 3, dashed=True)
    tag(d, 672, 800, "采用/会话", ORANGE)
    arrow(d, [(360, 902), (400, 880)], ORANGE, 3)
    arrow(d, [(700, 902), (700, 958)], ORANGE, 3)
    arrow(d, [(700, 958), (700, 620), (830, 620)], ORANGE, 3, dashed=True)
    tag(d, 712, 650, "影子/建议", ORANGE)
    arrow(d, [(400, 902), (400, 930)], ORANGE, 2)

    # 订单多柜
    arrow(d, [(380, 456), (450, 386)], BLUE, 3)
    tag(d, 386, 418, "订单", BLUE)
    arrow(d, [(830, 386), (910, 422)], BLUE, 3)
    tag(d, 840, 360, "每柜求解", BLUE)
    arrow(d, [(830, 370), (830, 330)], BLUE, 2, dashed=True)
    tag(d, 842, 338, "注册 job", BLUE)

    # 后台/鉴权
    arrow(d, [(380, 610), (450, 570)], GRAY, 3)
    arrow(d, [(640, 602), (640, 850)], GRAY, 3)
    tag(d, 654, 720, "admin", GRAY)
    arrow(d, [(380, 646), (450, 648)], GRAY, 2)

    # 语义层规划中
    arrow(d, [(1300, 272), (1350, 272), (1350, 330)], PURPLE, 2, dashed=True)
    tag(d, 1320, 282, "规划中", PURPLE)

    # 底部说明
    note = ("说明：绿色=单柜主链路；蓝色=订单多柜；橙色=人工反馈/学习；红色=独立校验/门禁；灰色=管理/鉴权；紫色虚线=语义层规划中。"
            " 生产求解只有 UnifiedSolver 一条路径；模型只排序/建议，不生成放置。")
    text(d, (56, 1112), note, F_SMALL, MUTED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, "PNG")
    print(OUT)


if __name__ == "__main__":
    main()
