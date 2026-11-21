"""订单级多柜规划前端契约测试（M3）。

只做静态契约与语法检查，不启动浏览器：
- index.html 必须按顺序加载 styles → render → UI → planner；
- 必须暴露 OrderPlanningBridge 且复用 applyBackendLoadingResult；
- orderPlanner.js 必须调用 /orders/plan、/orders/{id}、/loading/{id}；
- 新增前端文件不得超过 500 行（AGENTS.md）。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INDEX = PROJECT_ROOT / "index.html"
SRC = PROJECT_ROOT / "frontend" / "src"
FILES = [
    SRC / "orderPlannerStyles.js",
    SRC / "orderPlannerRender.js",
    SRC / "orderPlannerUI.js",
    SRC / "orderPlanner.js",
]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestOrderFrontendContract:
    def test_modules_exist_and_under_500_lines(self):
        for path in FILES:
            assert path.exists(), f"缺少前端模块: {path}"
            lines = len(_text(path).splitlines())
            assert lines < 500, f"{path.name} 行数 {lines} 超过 500 行红线"

    def test_index_loads_modules_in_dependency_order(self):
        html = _text(INDEX)
        positions = [html.find(f"/frontend/src/{path.name}") for path in FILES]
        assert all(pos >= 0 for pos in positions), "index.html 未加载全部订单规划模块"
        assert positions == sorted(positions), "订单规划模块加载顺序错误"

    def test_bridge_exposes_manifest_spec_and_render(self):
        html = _text(INDEX)
        assert "window.OrderPlanningBridge" in html
        assert "getManifest()" in html
        assert "getSpec()" in html
        assert "renderLoadingResult(loadingResult)" in html
        assert "applyBackendLoadingResult(" in html

    def test_planner_calls_order_and_loading_endpoints(self):
        planner = _text(SRC / "orderPlanner.js")
        assert "/orders/plan" in planner
        assert "/orders/${encodeURIComponent(orderId)}" in planner
        assert "getResult(solutionId)" in planner
        assert "renderLoadingResult(loadingResult)" in planner

    def test_ui_exposes_objectives_and_3d_action(self):
        render = _text(SRC / "orderPlannerRender.js")
        ui = _text(SRC / "orderPlannerUI.js")
        assert "MIN_COST" in render or "MIN_COST" in ui
        assert "MIN_CONTAINERS" in render or "MIN_CONTAINERS" in ui
        assert "view3d" in render
        assert "onView3D" in render and "onView3D" in ui

    def test_node_syntax_if_available(self):
        node = shutil.which("node")
        if node is None:
            pytest.skip("node 不可用，跳过 JS 语法检查")
        for path in FILES:
            result = subprocess.run(
                [node, "--check", str(path)],
                capture_output=True, text=True, timeout=30,
            )
            assert result.returncode == 0, f"{path.name} 语法错误:\n{result.stderr}"
