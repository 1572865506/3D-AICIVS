"""
虚拟货单的业务参数表（与生成逻辑分离，便于人工评审）。

用途：
- 从**发货方（客户）视角**描述真实货单长什么样：一个客户在发什么货、什么包装、
  多少 SKU、几个卸货点、要不要封门缓冲、订哪种柜、装到几成满；
- 这里**不含任何 RSI 场景（niche）阈值**。场景是生成结果被分类器判出来的，
  不是用来反向定制数据的——如果模型适应不了真实结构，那是模型的问题。

设计原则：
- 一张货单 = 一个发货方 + 一次混装，因此每张单由**多种货类混合**构成；
- 装柜率由商业逻辑决定：拼箱客户装不满（0.4~0.9），整柜客户接近装满（0.8~1.2），
  爆单才会超订（1.2+）；
- 载重瓶颈、超长件、易碎竖放、多站卸货都由业务画像自然带出，不做人为平衡。

被谁调用：
- backend/solver_v2/rsi/order_factory.py
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

# 训练与盲测的种子区间必须互斥："盲测涨分"结论完全依赖这条铁律
TRAIN_SEED_RANGE: Tuple[int, int] = (20000, 79999)
BLIND_SEED_RANGE: Tuple[int, int] = (90000, 99999)

CONTAINERS: Dict[str, Dict[str, Any]] = {
    "20GP": {"inner": (5.898, 2.352, 2.393), "payload": 21700.0},
    "40GP": {"inner": (12.032, 2.352, 2.393), "payload": 26500.0},
    "40HQ": {"inner": (12.032, 2.352, 2.698), "payload": 26500.0},
    "45HQ": {"inner": (13.556, 2.352, 2.698), "payload": 27600.0},
}

# 货类原型：按轴给尺寸范围（米）、密度（kg/m³）、默认弹性概率、摆放约束。
# 尺寸一律以真实包装为准（薄板薄轴 3~12cm、型材可到 6m），不为了好装而放大。
ARCHETYPES: Dict[str, Dict[str, Any]] = {
    "standard_carton": {"dims": {"l": (0.22, 1.15), "w": (0.18, 0.85), "h": (0.15, 0.75)},
                        "density": (80.0, 320.0), "flags": {}},
    "small_parcel": {"dims": {"l": (0.16, 0.58), "w": (0.12, 0.48), "h": (0.10, 0.42)},
                     "density": (60.0, 300.0), "flags": {"allowFlat": True}},
    "long_thin_profile": {"dims": {"l": (1.60, 6.20), "w": (0.10, 0.45), "h": (0.10, 0.45)},
                          "density": (300.0, 1800.0), "flags": {"allowFlat": True}},
    "oversized_frame": {"dims": {"l": (1.80, 4.80), "w": (0.80, 2.20), "h": (0.60, 2.20)},
                        "density": (120.0, 520.0),
                        "flags": {"mustBeOnFloor": True, "maxStackLayers": 2}},
    # 竖放板材：薄轴是水平宽度（3~12cm），直立方向是高度。真实玻璃/门板/光伏板即如此
    "fragile_panel": {"dims": {"l": (0.80, 2.20), "w": (0.03, 0.12), "h": (0.60, 2.00)},
                      "density": (120.0, 460.0),
                      "flags": {"keepUpright": True, "allowFlat": False, "allowSide": False,
                                "allowStackingOnTop": False}},
    "fragile_upright_electronics": {"dims": {"l": (0.50, 1.10), "w": (0.20, 0.45), "h": (0.40, 0.90)},
                                    "density": (110.0, 420.0),
                                    "flags": {"keepUpright": True, "allowFlat": False,
                                              "allowStackingOnTop": False}},
    "heavy_machinery": {"dims": {"l": (0.75, 2.60), "w": (0.50, 1.60), "h": (0.40, 1.50)},
                        "density": (420.0, 2400.0),
                        "flags": {"mustBeOnFloor": True, "maxStackLayers": 1}},
    "pallet_unit": {"dims": {"l": (1.00, 1.25), "w": (0.80, 1.05), "h": (0.90, 1.80)},
                    "density": (140.0, 520.0), "flags": {"maxStackLayers": 2}},
}

# 发货方画像：真实订舱的结构性差异。权重 = 这类客户在订单池里的相对占比。
SHIPPER_PROFILES: Dict[str, Dict[str, Any]] = {
    "ecommerce_parcels": {
        "weight": 0.16, "label_zh": "跨境电商小件",
        "mix": {"small_parcel": 0.55, "standard_carton": 0.45},
        "containers": (("40HQ", 0.4), ("45HQ", 0.3), ("20GP", 0.3)),
        "sku": (20, 90), "elastic": 0.35, "fill": (0.55, 1.10),
        "multistop_p": 0.0, "door_seal_p": 0.05,
    },
    "consumer_goods": {
        "weight": 0.18, "label_zh": "快消日用品",
        "mix": {"standard_carton": 0.80, "small_parcel": 0.20},
        "containers": (("40GP", 0.3), ("40HQ", 0.4), ("20GP", 0.3)),
        "sku": (6, 40), "elastic": 0.30, "fill": (0.80, 1.20),
        "multistop_p": 0.10, "door_seal_p": 0.10,
    },
    "home_appliance": {
        "weight": 0.13, "label_zh": "家电整机",
        "mix": {"fragile_upright_electronics": 0.55, "standard_carton": 0.45},
        "containers": (("40HQ", 0.6), ("45HQ", 0.4)),
        "sku": (4, 22), "elastic": 0.15, "fill": (0.75, 1.10),
        "multistop_p": 0.05, "door_seal_p": 0.15,
    },
    "glass_panel": {
        "weight": 0.10, "label_zh": "玻璃/板材",
        "mix": {"fragile_panel": 0.85, "standard_carton": 0.15},
        "containers": (("40HQ", 0.6), ("20GP", 0.4)),
        "sku": (3, 18), "elastic": 0.10, "fill": (0.50, 0.95),
        "multistop_p": 0.0, "door_seal_p": 0.25,
    },
    "furniture_flatpack": {
        "weight": 0.12, "label_zh": "板式家具",
        "mix": {"fragile_panel": 0.45, "standard_carton": 0.40, "pallet_unit": 0.15},
        "containers": (("40HQ", 0.5), ("45HQ", 0.3), ("40GP", 0.2)),
        "sku": (8, 60), "elastic": 0.25, "fill": (0.70, 1.10),
        "multistop_p": 0.0, "door_seal_p": 0.20,
    },
    "industrial_equipment": {
        "weight": 0.13, "label_zh": "工业设备",
        "mix": {"heavy_machinery": 0.4, "oversized_frame": 0.25, "standard_carton": 0.35},
        "containers": (("20GP", 0.5), ("40GP", 0.5)),
        "sku": (3, 25), "elastic": 0.12, "fill": (0.60, 1.05),
        "multistop_p": 0.0, "door_seal_p": 0.10,
    },
    "building_materials": {
        "weight": 0.10, "label_zh": "建材型材",
        "mix": {"long_thin_profile": 0.55, "heavy_machinery": 0.20, "standard_carton": 0.25},
        "containers": (("20GP", 0.5), ("40GP", 0.5)),
        "sku": (4, 30), "elastic": 0.15, "fill": (0.70, 1.15),
        "multistop_p": 0.0, "door_seal_p": 0.10,
    },
    "retail_replenishment": {
        "weight": 0.08, "label_zh": "零售门店补货（多站）",
        "mix": {"standard_carton": 0.6, "pallet_unit": 0.25, "small_parcel": 0.15},
        "containers": (("40HQ", 0.5), ("20GP", 0.5)),
        "sku": (10, 70), "elastic": 0.28, "fill": (0.75, 1.15),
        "multistop_p": 1.0, "door_seal_p": 0.10,
    },
}

# 门区缓冲封门件：真实是小而轻的纸箱，不是主货本身
DOOR_BUFFER = {
    "sku": "DOOR-BUF-001", "name": "门区缓冲封门件",
    "dimensions": {"length": 0.52, "width": 0.37, "height": 0.36},
    "weightKg": 7.5, "isElastic": True, "requirement": "门区封门缓冲件",
    "archetype": "door_seal_buffer", "allowFlat": True, "allowDoorZone": True,
    "placement_rules": {"zone_preference": "DOOR", "is_door_stopper": True},
}

REQUIREMENT_ZH = {
    "fragile_panel": "易碎品，必须竖放，顶部不可重压",
    "fragile_upright_electronics": "精密设备，必须竖放，顶部不可重压",
    "heavy_machinery": "重型设备，必须落地，禁止叠放",
}
