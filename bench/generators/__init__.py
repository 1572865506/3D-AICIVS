"""
参数化确定性货单生成器包（P0）。

用途：
- 暴露标准柜型定义、支持的场景族列表以及确定性实例生成入口 generate_case。

被谁调用：
- bench/suites/build_suites.py、tests/test_p0_engine_contract.py
"""
from bench.generators.standard_gen import (
    CONTAINER_SPECS,
    SUPPORTED_FAMILIES,
    generate_case,
)

__all__ = [
    "CONTAINER_SPECS",
    "SUPPORTED_FAMILIES",
    "generate_case",
]
