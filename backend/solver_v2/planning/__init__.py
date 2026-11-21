"""订单级多柜规划（Order Planning）编排层。

用途：
    在不改动 UnifiedSolver PASS1–5 的前提下，把现有求解器当作“单柜 oracle”，
    在订单层完成柜型选择、货物分配、刚性救援、合并优化与多站透传。

输入 / 输出：
    - 输入：一票货的 CargoSKU 列表 + 候选柜型（含运费）；
    - 输出：OrderPlan（柜数、柜型组合、每柜方案、未装清单、建议）。

被谁调用：
    backend/api/orders.py（M2）、tests/test_order_planner.py。

约束：
    - 本包不实现 3D 装箱算法，不复制支撑/承重/倾覆规则；
    - 多站语义原样复用 backend/solver_v2/loading/multistop.py；
    - 未装刚性件必须显式返回，禁止静默丢弃。
"""

from __future__ import annotations

from .models import (
    OBJECTIVE_MIN_CONTAINERS,
    OBJECTIVE_MIN_COST,
    SUPPORTED_OBJECTIVES,
    ContainerOption,
    ContainerPlan,
    OrderPlan,
    OrderPlanRequest,
)
from .order_planner import OrderPlanner

__all__ = [
    "OBJECTIVE_MIN_CONTAINERS",
    "OBJECTIVE_MIN_COST",
    "SUPPORTED_OBJECTIVES",
    "ContainerOption",
    "ContainerPlan",
    "OrderPlan",
    "OrderPlanRequest",
    "OrderPlanner",
]
