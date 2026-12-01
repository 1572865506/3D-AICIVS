"""信息提示与浮窗体系（Phase A + Phase B）静态与运行时契约测试。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
SRC = ROOT / "frontend" / "src"

NEW_FILES = {
    SRC / "styles" / "layers.css": 80,
    SRC / "ui" / "toastManager.js": 240,
    SRC / "ui" / "boxTooltip.js": 140,
    SRC / "ui" / "rightInspector.js": 240,
}


def test_overlay_files_exist_and_within_line_limits():
    for path, limit in NEW_FILES.items():
        assert path.exists(), f"缺少文件: {path}"
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= limit, f"{path.name} 行数 {lines} 超过上限 {limit}"


def test_layers_css_and_index_static_contract():
    css = (SRC / "styles" / "layers.css").read_text(encoding="utf-8")
    for var in ("--z-canvas:", "--z-dock:", "--z-inspector:", "--z-popover:", "--z-toast:", "--z-modal:", "--inspector-w:", "--dock-clearance:"):
        assert var in css, f"layers.css 缺少变量: {var}"

    html = INDEX.read_text(encoding="utf-8")
    for asset in (
        "/frontend/src/styles/layers.css",
        "/frontend/src/ui/toastManager.js",
        "/frontend/src/ui/boxTooltip.js",
        "/frontend/src/ui/rightInspector.js",
    ):
        assert asset in html, f"index.html 未引入: {asset}"

    # 不存在旧 .toast-container 右下角定位冲突
    toast_block = re.search(r"\.toast-container\s*\{([^}]*)\}", html)
    assert toast_block is not None
    assert "bottom: 110px" not in toast_block.group(1)
    assert "right: 20px" not in toast_block.group(1)

    # .error-log-panel 已迁离右下角到左下 S6
    err_block = re.search(r"\.error-log-panel\s*\{([^}]*)\}", html)
    assert err_block is not None
    assert "left: 20px" in err_block.group(1)
    assert "right: auto" in err_block.group(1)


def test_overlay_js_syntax_and_inline_scripts():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 校验")

    js_files = [
        SRC / "ui" / "toastManager.js",
        SRC / "ui" / "boxTooltip.js",
        SRC / "ui" / "rightInspector.js",
        SRC / "ui" / "deliveryCard.js",
        SRC / "ui" / "jobProgress.js",
    ]
    for path in js_files:
        res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"{path.name} 语法错误:\n{res.stderr}"

    html = INDEX.read_text(encoding="utf-8")
    inline_blocks = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)]
    assert inline_blocks, "未找到 index.html 内联脚本"
    for idx, code in enumerate(inline_blocks):
        res = subprocess.run([node, "--check"], input=code, capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"index.html 内联脚本 #{idx} 语法错误:\n{res.stderr}"


def test_toast_manager_and_right_inspector_runtime():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过运行时校验")

    script = r"""
    const assert = require('assert');
    const { createToastManager } = require('./frontend/src/ui/toastManager.js');
    const { createRightInspector } = require('./frontend/src/ui/rightInspector.js');

    // 1. ToastManager 四级降噪与合并上限验证
    const tm = createToastManager(null);
    for (let i = 0; i < 20; i++) {
      tm.showToast('重复提示', 'success', '保存结果');
    }
    let st = tm.getState();
    assert.strictEqual(st.s2.length, 1, '20 次同类消息应合并为 1 条');
    assert.strictEqual(st.s2[0].count, 20, '合并计数应为 20 (×20)');

    tm.clear();
    for (let i = 0; i < 10; i++) {
      tm.showToast('不同提示 #' + i, 'success', '标题 ' + i);
    }
    st = tm.getState();
    assert.strictEqual(st.s2.length, 2, '10 条不同 T2 最多同时显示 2 条');

    // T1 轻量反馈走 S1 胶囊，不占 S2
    tm.clear();
    tm.showToast('已切换到商业洁净模式', 'info', '界面模式');
    st = tm.getState();
    assert(st.s1 && st.s1.level === 'T1', 'T1 应路由到 S1 胶囊');
    assert.strictEqual(st.s2.length, 0, 'T1 不应占用 S2 Toast 栈');

    // T4 error 不自动消失 (remaining === 0)
    tm.showToast('后端连接失败', 'error', '算柜异常');
    st = tm.getState();
    assert.strictEqual(st.s2.length, 1);
    assert.strictEqual(st.s2[0].level, 'T4');
    assert.strictEqual(st.s2[0].remaining, 0, 'T4 error 不应自动消失');
    tm.clear();

    // 2. RightInspector Tab 注册/激活/展开收起同步 --inspector-w 与 restorePreviousTab
    const cssVars = {};
    const bodyClasses = new Set();
    const fakeWin = {
      document: {
        documentElement: { style: { setProperty: (k, v) => { cssVars[k] = v; } } },
        body: { classList: { toggle: (c, f) => { f ? bodyClasses.add(c) : bodyClasses.delete(c); } } },
        head: null,
        getElementById: () => null,
      },
    };
    const ri = createRightInspector(fakeWin);
    assert.strictEqual(cssVars['--inspector-w'], '300px');
    ri.registerTab({ id: 'delivery', title: '交付体检', icon: '🩺' });
    ri.registerTab({ id: 'cargo', title: '货物详情', icon: '📦' });
    assert.strictEqual(ri.getActiveTab(), 'delivery');

    ri.activate('cargo', { rememberPrevious: true });
    assert.strictEqual(ri.getActiveTab(), 'cargo');
    ri.restorePreviousTab();
    assert.strictEqual(ri.getActiveTab(), 'delivery');

    ri.collapse();
    assert.strictEqual(ri.isCollapsed(), true);
    assert.strictEqual(cssVars['--inspector-w'], '0px');
    assert.strictEqual(bodyClasses.has('inspector-collapsed'), true);
    ri.expand();
    assert.strictEqual(ri.isCollapsed(), false);
    assert.strictEqual(cssVars['--inspector-w'], '300px');
    console.log('OVERLAY_RUNTIME_OK');
    """
    res = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"Overlay 运行时契约失败:\n{res.stderr}\n{res.stdout}"
    assert "OVERLAY_RUNTIME_OK" in res.stdout
