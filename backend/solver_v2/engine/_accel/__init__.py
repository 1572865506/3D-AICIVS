"""
Rust/Cython 加速后端选择器（`AICIVS_ACCEL=auto|off`）。

用途：
- 统一决定是否启用 `aicivs_core`（Rust + PyO3）原生扩展；
- 导入失败（未编译 / ABI 不匹配 / 换机）自动回退纯 Python，**绝不抛出异常**；
- 提供 `accel_info()` 供运维自检与 `tests/test_accel_parity.py` 打印后端状态。

输入/输出：
- 输入：环境变量 `AICIVS_ACCEL`（auto 默认 / off 强制关闭）
- 输出：原生模块对象或 None、后端描述字典

被谁调用：
- backend/solver_v2/engine/ems.py、scripts/rsi_profile.py、tests/test_accel_parity.py
"""
import os
from typing import Any, Dict, Optional

_TRUE_OFF = frozenset({"off", "0", "false", "no", "disabled"})

_backend: Optional[Any] = None
_backend_name: str = "python"
_import_error: str = ""


def _load() -> None:
    """惰性导入原生加速核；任何异常都降级为纯 Python。"""
    global _backend, _backend_name, _import_error
    if os.environ.get("AICIVS_ACCEL", "auto").strip().lower() in _TRUE_OFF:
        _backend, _backend_name, _import_error = None, "python(forced)", ""
        return
    try:
        import aicivs_core  # type: ignore[import-not-found]

        if not hasattr(aicivs_core, "ems_place"):
            raise ImportError("aicivs_core 缺少 ems_place 接口")
        # 冒烟自检：跑一次最小切分，确认扩展 ABI（(new_spaces, pruned_vol_delta)）与签名一致
        probe = aicivs_core.ems_place(
            [(0.0, 0.0, 0.0, 1.0, 1.0, 1.0)], (0.0, 0.0, 0.0, 0.5, 1.0, 1.0), 1e-3, 0.0, 16
        )
        if not (
            isinstance(probe, tuple)
            and len(probe) == 2
            and isinstance(probe[0], list)
            and len(probe[0]) > 0
            and isinstance(probe[1], (int, float))
        ):
            raise ImportError(
                f"aicivs_core.ems_place ABI 已更新需重新编译（期望 (list, float)）: {probe!r}"
            )
        _backend = aicivs_core
        _backend_name = f"rust(aicivs_core {getattr(aicivs_core, 'version', lambda: '?')()})"
        _import_error = ""
    except Exception as exc:  # noqa: BLE001 - 加速不可用属预期路径
        _backend = None
        _backend_name = "python"
        _import_error = f"{type(exc).__name__}: {exc}"


def get_backend() -> Optional[Any]:
    """返回原生加速模块；不可用时返回 None（调用方走纯 Python）。"""
    if _backend is None and _backend_name == "python" and not _import_error:
        _load()
    return _backend


def backend_name() -> str:
    """返回后端可读名（用于日志/自检）。"""
    get_backend()
    return _backend_name


def reset_backend() -> None:
    """清空后端缓存，使 `AICIVS_ACCEL` 环境变量变更立即生效（测试/运维用）。"""
    global _backend, _backend_name, _import_error
    _backend, _backend_name, _import_error = None, "python", ""


def accel_info() -> Dict[str, Any]:
    """返回结构化后端信息（依赖是否可用、回退原因）。"""
    get_backend()
    return {
        "enabled": _backend is not None,
        "backend": _backend_name,
        "import_error": _import_error,
        "env": os.environ.get("AICIVS_ACCEL", "auto"),
    }
