"""订单级多柜规划的数据契约。

用途：
    定义订单规划的输入（OrderPlanRequest / ContainerOption）与输出
    （OrderPlan / ContainerPlan），供编排层、API 层与测试共用。

输入 / 输出：
    - 输入：货单 CargoSKU、候选柜型 ContainerSpec + 运费；
    - 输出：柜型组合、每柜放置结果、未装清单、汇总指标。

被谁调用：
    backend/solver_v2/planning/order_planner.py、
    backend/api/orders.py（M2）、tests/test_order_planner.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec

# 目标函数：默认按最低运费；另一档按最少柜数。
OBJECTIVE_MIN_COST = "MIN_COST"
OBJECTIVE_MIN_CONTAINERS = "MIN_CONTAINERS"
SUPPORTED_OBJECTIVES = (OBJECTIVE_MIN_COST, OBJECTIVE_MIN_CONTAINERS)


@dataclass(frozen=True)
class ContainerOption:
    """一个可选柜型：柜体规格 + 单柜运费 + 可选用量上限。"""

    code: str
    spec: ContainerSpec
    cost: float = 0.0
    currency: str = "USD"
    available: Optional[int] = None

    @property
    def volume(self) -> float:
        return float(self.spec.volume)

    @property
    def cost_per_m3(self) -> float:
        if self.volume <= 0:
            return float("inf")
        return float(self.cost) / self.volume


@dataclass
class ContainerPlan:
    """单个柜的规划结果（一柜可服务多个卸货站）。"""

    index: int
    option: ContainerOption
    assigned: Dict[str, int]
    solution: Any
    placed: Dict[str, int]
    utilization_pct: float
    weight_kg: float
    seed: int
    stops: List[Dict[str, Any]] = field(default_factory=list)
    gate: Optional[Dict[str, Any]] = None
    sequence: Optional[Dict[str, Any]] = None
    fallback: bool = False
    warnings: List[str] = field(default_factory=list)

    @property
    def placed_count(self) -> int:
        return int(sum(self.placed.values()))

    @property
    def cost(self) -> float:
        return float(self.option.cost)


@dataclass
class OrderPlanRequest:
    """订单规划请求（算法层不关心 HTTP；由 API 层组装）。"""

    cargo_list: List[CargoSKU]
    container_options: List[ContainerOption]
    objective: str = OBJECTIVE_MIN_COST
    max_containers: int = 20
    total_time_budget_s: float = 120.0
    per_container_time_budget_s: float = 8.0
    final_time_budget_s: float = 12.0
    mode: str = "BALANCED"
    policy: Optional[str] = "SAFETY_FIRST"
    random_seed: int = 42
    include_elastic: bool = True
    multi_stop: bool = True
    solver_options: Dict[str, Any] = field(default_factory=dict)


@dataclass
class OrderPlan:
    """订单级规划输出。"""

    feasible: bool
    objective: str
    containers: List[ContainerPlan]
    unplaced: List[Dict[str, Any]]
    suggestions: List[str]
    metrics: Dict[str, Any]
    warnings: List[str] = field(default_factory=list)
    runtime_ms: float = 0.0
    candidate: str = ""
    deadline_exceeded: bool = False
