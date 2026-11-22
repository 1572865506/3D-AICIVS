"""P2/P3 人工编辑反馈子系统：事件存储、布局校验、编辑建议。"""

from .edit_store import EditStore, validate_layout
from .suggest import suggest_edits

__all__ = ["EditStore", "validate_layout", "suggest_edits"]
