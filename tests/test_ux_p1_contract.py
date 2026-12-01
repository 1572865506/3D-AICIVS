"""前端 UX 整改 P1（体检闭环）静态与运行时契约测试。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
SRC = ROOT / "frontend" / "src"

NEW_MODULES = {
    SRC / "workflow" / "verdict.js": 180,
    SRC / "ui" / "deliveryCard.js": 240,
    SRC / "ui" / "jobProgress.js": 150,
}


def test_p1_modules_exist_and_within_line_limits():
    for path, limit in NEW_MODULES.items():
        assert path.exists(), f"缺少 P1 模块: {path}"
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= limit, f"{path.name} 行数 {lines} 超过上限 {limit}"

    renderer = (SRC / "instancedCargoRenderer.js").read_text(encoding="utf-8")
    assert len(renderer.splitlines()) <= 350, "instancedCargoRenderer.js 追加行数超过 50 行上限"
    for method in ("build(", "syncAll(", "raycast(", "refreshMaterials(", "highlightBoxes(", "clearHighlight("):
        assert method in renderer, f"instancedCargoRenderer.js 缺少方法: {method}"


def test_index_html_p1_scripts_and_hooks():
    html = INDEX.read_text(encoding="utf-8")
    scripts = [
        "/frontend/src/workflow/verdict.js",
        "/frontend/src/ui/deliveryCard.js",
        "/frontend/src/ui/jobProgress.js",
    ]
    for s in scripts:
        assert s in html, f"index.html 未引入脚本: {s}"
    for hook in (
        "DeliveryVerdict.computeVerdict",
        "DeliveryCard.render",
        "JobProgressUI.start",
        "window.focusDeliveryIssue",
        "window.clearDeliveryIssueFocus",
        "instancedCargoRenderer.highlightBoxes",
        "instancedCargoRenderer.clearHighlight",
    ):
        assert hook in html, f"index.html 缺少 P1 联动: {hook}"


def test_p1_js_syntax_and_inline_script():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 校验")

    check_files = list(NEW_MODULES.keys()) + [SRC / "instancedCargoRenderer.js"]
    for path in check_files:
        res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"{path.name} 语法错误:\n{res.stderr}"

    html = INDEX.read_text(encoding="utf-8")
    inline_blocks = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)]
    assert inline_blocks, "未找到 index.html 内联脚本"
    for idx, code in enumerate(inline_blocks):
        res = subprocess.run([node, "--check"], input=code, capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"index.html 内联脚本 #{idx} 语法错误:\n{res.stderr}"


def test_p1_verdict_and_progress_runtime_contract():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过运行时校验")

    script = r"""
    const assert = require('assert');
    const { computeVerdict } = require('./frontend/src/workflow/verdict.js');
    const jp = require('./frontend/src/ui/jobProgress.js');

    // 1. 绿灯：全部达标
    const ok = computeVerdict(
      { cargo: [{ sku: 'A', weight_kg: 10 }, { sku: 'A', weight_kg: 10 }],
        metrics: { utilization_pct: 86.5, total_weight_kg: 20, cog_offset_x_pct: 4.2, cog_offset_y_pct: 1.5, door_safety_factor: 1.8, collisions: 0, violations: 0 } },
      [{ sku: 'A', name: '标准箱', quantity: 2, isElastic: false }],
      { maxWeightKg: 26500 }
    );
    assert.strictEqual(ok.level, 'green');
    assert.strictEqual(ok.headline, '可安全发运');
    assert.strictEqual(ok.issues.length, 0);
    assert.strictEqual(ok.kpis.utilPct, 86.5);

    // 2. 黄灯：弹性缺装 + 轻度重心偏移 + 门区系数偏低
    const warn = computeVerdict(
      { placements: [{ sku: 'E1', weight_kg: 10, x: 1, y: 1, z: 0, l: 1, w: 1, h: 1 }],
        metrics: { utilization_pct: 80, cog_offset_x_pct: 14, cog_offset_y_pct: 2, door_safety_factor: 1.15 } },
      [{ sku: 'E1', quantity: 3, isElastic: true }],
      { maxWeightKg: 20000 }
    );
    assert.strictEqual(warn.level, 'yellow');
    assert.deepStrictEqual(warn.issues.map(i => i.type), ['UNPLACED_SKU', 'COG_BIAS', 'DOOR_SAFETY']);

    // 3. 红灯：碰撞 + 超重 + 刚性缺装 + 严重重心偏移 + 门区危险
    const red = computeVerdict(
      { placements: [{ sku: 'R1', weight_kg: 15000 }],
        metrics: { collisions: 1, violations: 2, total_weight_kg: 30000, cog_offset_x_pct: 22, cog_offset_y_pct: 11, door_safety_factor: 0.85 } },
      [{ sku: 'R1', quantity: 2, isElastic: false }],
      { maxWeightKg: 26500 }
    );
    assert.strictEqual(red.level, 'red');
    assert.deepStrictEqual(red.issues.map(i => i.type), ['COLLISION_OR_VIOLATION', 'OVERWEIGHT', 'UNPLACED_SKU', 'COG_BIAS', 'DOOR_SAFETY']);
    assert(red.issues.every(i => i.severity === 'red'));

    // 4. JobProgressUI 状态流转
    jp.start({ stage: 1, note: '预检中' });
    assert.strictEqual(jp.isRunning(), true);
    jp.setStage(2, '计算中');
    jp.finish({ ok: true, summary: '完成', holdMs: 0 });
    assert.strictEqual(jp.isRunning(), false);
    console.log('P1_RUNTIME_OK');
    """
    res = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"P1 运行时契约失败:\n{res.stderr}\n{res.stdout}"
    assert "P1_RUNTIME_OK" in res.stdout
