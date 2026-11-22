"""WSLS（窗口式堆叠前瞻搜索）核心库。

当前阶段：模板枚举/窗口/评分原型，不替换生产 UnifiedSolver。
"""

from .models import LayerSpec, StackTemplate, TemplateLimits
from .template_enumerator import enumerate_all_templates, enumerate_templates
from .window import Window, select_window
from .service import solve_wsls

__all__ = [
    "LayerSpec", "StackTemplate", "TemplateLimits",
    "enumerate_templates", "enumerate_all_templates", "Window", "select_window", "solve_wsls",
]
