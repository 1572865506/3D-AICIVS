"""
AST 安全沙盒算子注册表（Operator Registry）。

用途：
- 统一管理内置种子算子与进化生成算子（block / scorer / lns）；
- 落盘与动态加载任何自定义算子源码前强制执行 verify_operator_ast 静态审计；
- 在受限全局命名空间内编译并缓存可调用函数。

输入/输出：
- 输入：op_type ("block" | "scorer" | "lns"), op_id, source_code
- 输出：合法算子文件路径或可执行 Python 函数对象

被谁调用：
- backend/solver_v2/rsi/curriculum.py、evolver.py、sandbox_worker.py、facade.py
"""
import dataclasses
import functools
import itertools
import math
import random
from pathlib import Path
import typing
from typing import Any, Callable, Dict, Optional

from backend.solver_v2.domain import models as domain_models
from backend.solver_v2.engine import blocks as engine_blocks
from backend.solver_v2.engine import construct as engine_construct
from backend.solver_v2.engine import ems as engine_ems
from backend.solver_v2.engine import lns as engine_lns
from backend.solver_v2.engine import objective as engine_objective
from backend.solver_v2.engine import router as engine_router
from backend.solver_v2.rsi.constitution import PROJECT_ROOT, verify_operator_ast

DEFAULT_RSI_DATA_DIR = PROJECT_ROOT / "data" / "rsi"

EXPECTED_ENTRYPOINTS: Dict[str, str] = {
    "block": "evolved_gen_blocks",
    "scorer": "evolved_score_state",
    "lns": "evolved_lns_step",
}

BUILTIN_OPERATOR_IDS: Dict[str, str] = {
    "block": "seed_blocks_v1",
    "scorer": "seed_scorer_v1",
    "lns": "seed_lns_v1",
}


class OperatorRegistry:
    """支持 AST 强校验与受限加载的算子插件注册表。"""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else DEFAULT_RSI_DATA_DIR
        self.operators_dir = self.data_dir / "operators"
        self.operators_dir.mkdir(parents=True, exist_ok=True)
        self._cache: Dict[str, Callable[..., Any]] = {}

    def operator_path(self, op_type: str, op_id: str) -> Path:
        if op_type not in EXPECTED_ENTRYPOINTS:
            raise ValueError(f"不支持的算子类型: {op_type!r}")
        return self.operators_dir / op_type / f"{op_id}.py"

    def register_operator_code(self, op_type: str, op_id: str, source_code: str) -> Path:
        """执行 AST 安全门禁校验后将新算子写入仓库沙盒目录。"""
        entry_fn = EXPECTED_ENTRYPOINTS.get(op_type)
        if not entry_fn:
            raise ValueError(f"不支持的算子类型: {op_type!r}")
        ok, reasons = verify_operator_ast(source_code, entry_fn)
        if not ok:
            raise ValueError(f"算子代码安全审计失败: {reasons}")
        target = self.operator_path(op_type, op_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source_code, encoding="utf-8")
        self._cache.pop(f"{op_type}:{op_id}", None)
        return target

    def compile_source(self, op_type: str, source_code: str) -> Callable[..., Any]:
        """在受限命名空间内安全编译并提取算子入口函数（不写入磁盘，供沙盒使用）。"""
        entry_fn = EXPECTED_ENTRYPOINTS.get(op_type)
        if not entry_fn:
            raise ValueError(f"不支持的算子类型: {op_type!r}")
        ok, reasons = verify_operator_ast(source_code, entry_fn)
        if not ok:
            raise ValueError(f"算子代码安全审计失败: {reasons}")

        safe_builtins = {
            "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
            "enumerate": enumerate, "filter": filter, "float": float, "frozenset": frozenset,
            "int": int, "isinstance": isinstance, "len": len, "list": list,
            "map": map, "max": max, "min": min, "pow": pow, "range": range,
            "reversed": reversed, "round": round, "set": set, "sorted": sorted,
            "str": str, "sum": sum, "tuple": tuple, "zip": zip,
            "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
            "__import__": self._restricted_import,
        }
        namespace: Dict[str, Any] = {"__builtins__": safe_builtins}
        code_obj = compile(source_code, f"<rsi_{op_type}>", "exec")
        exec(code_obj, namespace, namespace)  # noqa: S102 - 已过 AST 白名单严格审计
        fn = namespace.get(entry_fn)
        if not callable(fn):
            raise ValueError(f"算子源码缺少可调用入口函数 {entry_fn}")
        return fn

    @staticmethod
    def _restricted_import(name: str, globals=None, locals=None, fromlist=(), level: int = 0):
        allowed_roots = {
            "math": math,
            "random": random,
            "typing": typing,
            "dataclasses": dataclasses,
            "itertools": itertools,
            "functools": functools,
            "backend.solver_v2.domain.models": domain_models,
            "backend.solver_v2.engine.ems": engine_ems,
            "backend.solver_v2.engine.blocks": engine_blocks,
            "backend.solver_v2.engine.objective": engine_objective,
            "backend.solver_v2.engine.construct": engine_construct,
            "backend.solver_v2.engine.lns": engine_lns,
            "backend.solver_v2.engine.router": engine_router,
        }
        if name in allowed_roots:
            return allowed_roots[name]
        if name in ("collections", "backend", "backend.solver_v2", "backend.solver_v2.domain", "backend.solver_v2.engine"):
            return __import__(name, globals, locals, fromlist, level)
        raise ImportError(f"受限沙盒禁止导入模块: {name}")

    def load_callable(self, op_type: str, op_id: Optional[str]) -> Optional[Callable[..., Any]]:
        """加载算子函数：内置 ID 返回原生实现，自定义 ID 校验源码后编译加载。"""
        if not op_id or op_id == BUILTIN_OPERATOR_IDS.get(op_type):
            if op_type == "block":
                return engine_blocks.gen_blocks
            if op_type == "scorer":
                return engine_objective.score_state
            return None

        cache_key = f"{op_type}:{op_id}"
        if cache_key in self._cache:
            return self._cache[cache_key]
        path = self.operator_path(op_type, op_id)
        if not path.exists():
            # 回退默认内置算子，保障线上稳健
            return self.load_callable(op_type, BUILTIN_OPERATOR_IDS.get(op_type))
        src = path.read_text(encoding="utf-8")
        fn = self.compile_source(op_type, src)
        self._cache[cache_key] = fn
        return fn

    def read_source(self, op_type: str, op_id: Optional[str]) -> str:
        """读取指定算子源码文本（用于导出给 Carbon/LLM 做变异参考）。"""
        if not op_id or op_id == BUILTIN_OPERATOR_IDS.get(op_type):
            if op_type == "scorer":
                return Path(engine_objective.__file__).read_text(encoding="utf-8")
            if op_type == "block":
                return Path(engine_blocks.__file__).read_text(encoding="utf-8")[:4500]
            return "# 内置 LNS 多算子链 (X-Slice / Cavity / Floor-TopCap / High-Z)"
        path = self.operator_path(op_type, op_id)
        return path.read_text(encoding="utf-8") if path.exists() else ""
