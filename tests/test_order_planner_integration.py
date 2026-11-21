"""订单级多柜规划 — 真实求解器集成测试（M2）。

只保留一个“可在一分钟内跑完”的多站多柜用例：
- 800 箱、2 个卸货站；
- 40HQ、MIN_COST；
- 断言全部刚性装入、至少 2 柜、每柜保留多站区段信息。

真实 14-SKU 全量对比放到 M4/L3 基准，不在此处逐 SKU 打印。
"""

from __future__ import annotations

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.planning import ContainerOption, OrderPlanRequest, OrderPlanner


def _container_40hq():
    return InputAdapter.parse_container({
        "code": "40HQ",
        "usable": {"L": 12.032, "W": 2.352, "H": 2.698},
        "maxPayloadKg": 26500,
    })


def _cargo():
    return InputAdapter.parse_cargo_list([
        {"sku": "A", "name": "一站货", "w": 0.6, "d": 0.5, "h": 0.4,
         "weight": 8, "quantity": 400, "unloadStop": 1},
        {"sku": "B", "name": "二站货", "w": 0.5, "d": 0.5, "h": 0.5,
         "weight": 10, "quantity": 400, "unloadStop": 2},
    ])


class TestRealSolverOrderPlanning:
    def test_multistop_two_containers_all_rigid_placed(self):
        request = OrderPlanRequest(
            cargo_list=_cargo(),
            container_options=[ContainerOption("40HQ", _container_40hq(), cost=3200.0)],
            objective="MIN_COST",
            max_containers=4,
            total_time_budget_s=60.0,
            per_container_time_budget_s=5.0,
            final_time_budget_s=0.0,
            random_seed=42,
        )
        plan = OrderPlanner().plan(request)

        assert plan.feasible, plan.unplaced
        assert plan.metrics["rigidCompletionPct"] == 100.0
        assert plan.metrics["containerCount"] >= 2
        assert plan.metrics["unplacedCartons"] == 0
        for container in plan.containers:
            assert container.placed_count > 0
            assert container.stops, "多站方案每柜都应输出站点摘要"
            stops = [int(item["stop"]) for item in container.stops]
            assert stops == sorted(stops, reverse=True)
            for item in container.stops:
                region = item.get("region") or {}
                assert region.get("x_start", 0.0) <= region.get("x_end", 0.0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
