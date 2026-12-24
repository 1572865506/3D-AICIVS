"""设计系统防回退样式审计守卫（P5）。

用途：
  在 pytest 中接入 frontend/src/design/styleAudit.cjs，阻止任意样式技术债指标回弹，
  锁定已收敛纯令牌模块的零硬编码状态与无宽屏断点纪律。
输入/输出：
  调用 styleAudit.cjs --check / --json，读取 frontend/src/design/*.css 与 admin.css；无持久化写入。
调用方：
  pytest 回归测试套件及前端交付检查。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUDIT_SCRIPT = ROOT / "frontend" / "src" / "design" / "styleAudit.cjs"

PURE_TOKEN_MODULES = (
    "frontend/src/design/overlays.css",
    "frontend/src/design/overlay-bridge.css",
    "frontend/src/design/workbench.css",
    "frontend/src/saasClient.js",
    "frontend/src/orderPlannerStyles.js",
)


def _node_bin() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过设计系统审计守卫")
    return node


def test_style_audit_check_passes_baseline():
    node = _node_bin()
    res = subprocess.run(
        [node, str(AUDIT_SCRIPT), "--check"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"styleAudit --check 失败（指标超出基线）:\n{res.stdout}\n{res.stderr}"


def test_style_audit_json_zero_bare_z_index_and_clean_design_modules():
    node = _node_bin()
    res = subprocess.run(
        [node, str(AUDIT_SCRIPT), "--json"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"styleAudit --json 执行失败:\n{res.stderr}"
    report = json.loads(res.stdout)
    assert report["totals"]["zIndexBare"] == 0, f"发现裸数字 z-index: {report['totals']['zIndexBare']}"

    per_file = report["perFile"]
    for rel in PURE_TOKEN_MODULES:
        stats = per_file.get(rel)
        assert stats is not None, f"审计报告缺少目标模块: {rel}"
        assert stats["hexColor"] == 0, f"{rel} 存在硬编码 hex: {stats['hexColor']}"
        assert stats["rgbaColor"] == 0, f"{rel} 存在硬编码 rgba: {stats['rgbaColor']}"
        assert stats["zIndexBare"] == 0, f"{rel} 存在裸 z-index: {stats['zIndexBare']}"


def test_no_max_width_media_queries_in_design_dir():
    targets = list((ROOT / "frontend" / "src" / "design").glob("*.css")) + [
        ROOT / "frontend" / "src" / "admin" / "admin.css"
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "@media (max-width" not in text, f"{path.name} 禁止使用 @media (max-width 断点"
