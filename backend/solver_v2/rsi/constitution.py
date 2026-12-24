"""
RSI 不可变宪法层与安全门禁（Constitution & AST Safety Gate）。

用途：
- 校验不可变物理裁判核（constraints.py、bounds.py、frozen_v2_suite.json、frozen_v3_suite.json）的 SHA-256 指纹；
- 对进化生成的 Python 算子源码执行 AST 静态安全审计，拦截危险导入、I/O 与越界引用；
- 提供字典序帕累托适应度评分 FitnessScore 与套件聚合函数 compute_suite_fitness。

输入/输出：
- 输入：源码字符串、或泛化评测用例记录列表
- 输出：哈希字典、AST 审计结果 (ok, reasons)、FitnessScore 实例

被谁调用：
- backend/solver_v2/rsi/registry.py、evolver.py、tuner.py、archive.py、tests/
"""
import ast
from dataclasses import dataclass
import os
import hashlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[3]

_FROZEN_SUITE = PROJECT_ROOT / "bench" / "suites" / "frozen_v2_suite.json"
_FROZEN_SHA = PROJECT_ROOT / "bench" / "suites" / "frozen_v2_suite.sha256"
# A1（W3）：新增 frozen_v3 盲测集登记；frozen_v2 及其 .sha256 保持不变
_FROZEN_V3_SUITE = PROJECT_ROOT / "bench" / "suites" / "frozen_v3_suite.json"
_FROZEN_V3_SHA = PROJECT_ROOT / "bench" / "suites" / "frozen_v3_suite.sha256"
_FINGERPRINT_SUITES = (
    (_FROZEN_SUITE, _FROZEN_SHA, "frozen_v2_suite.json"),
    (_FROZEN_V3_SUITE, _FROZEN_V3_SHA, "frozen_v3_suite.json"),
)
_IMMUTABLE_FILES = (
    PROJECT_ROOT / "backend" / "solver_v2" / "engine" / "constraints.py",
    PROJECT_ROOT / "backend" / "solver_v2" / "engine" / "bounds.py",
    PROJECT_ROOT / "backend" / "solver_v2" / "validation" / "independent_validator.py",
)

_ALLOWED_IMPORT_PREFIXES = (
    "math",
    "random",
    "typing",
    "dataclasses",
    "collections",
    "itertools",
    "functools",
    "backend.solver_v2.domain.models",
    "backend.solver_v2.engine.ems",
    "backend.solver_v2.engine.blocks",
    "backend.solver_v2.engine.objective",
    "backend.solver_v2.engine.construct",
    "backend.solver_v2.engine.lns",
    "backend.solver_v2.engine.router",
)

_FORBIDDEN_NAMES = frozenset({
    "open", "eval", "exec", "compile", "__import__", "globals", "locals",
    "getattr", "setattr", "delattr", "vars", "breakpoint", "input", "exit", "quit",
})


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_constitution_integrity(project_root: Optional[Path] = None) -> Dict[str, Any]:
    """校验不可变裁判代码与冻结盲测集未被篡改；异常时立即抛 RuntimeError。"""
    root = project_root or PROJECT_ROOT
    fingerprints: Dict[str, str] = {}
    for suite_path, sha_path, label in _FINGERPRINT_SUITES:
        suite = root / suite_path.relative_to(PROJECT_ROOT)
        sha_file = root / sha_path.relative_to(PROJECT_ROOT)
        if not suite.exists() or not sha_file.exists():
            raise RuntimeError(f"CONSTITUTION_MISSING: {label} 或 .sha256 不存在")
        expected_sha = sha_file.read_text(encoding="utf-8").strip().split()[0]
        actual_sha = _sha256_file(suite)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"CONSTITUTION_TAMPERED: {label} 哈希不匹配 "
                f"(expected={expected_sha[:12]}, actual={actual_sha[:12]})"
            )
        fingerprints[label] = actual_sha
    for rel_path in _IMMUTABLE_FILES:
        target = root / rel_path.relative_to(PROJECT_ROOT)
        if not target.exists():
            raise RuntimeError(f"CONSTITUTION_MISSING: {target}")
        fingerprints[str(rel_path.relative_to(PROJECT_ROOT))] = _sha256_file(target)
    return {"intact": True, "fingerprints": fingerprints}


def verify_operator_ast(
    source_code: str,
    expected_fn_name: str,
    max_lines: int = 300,
) -> Tuple[bool, List[str]]:
    """对候选进化算子源码执行 AST 静态安全审计。"""
    reasons: List[str] = []
    if not isinstance(source_code, str) or not source_code.strip():
        return False, ["EMPTY_SOURCE"]
    lines = source_code.splitlines()
    if len(lines) > max_lines:
        reasons.append(f"TOO_MANY_LINES:{len(lines)}>{max_lines}")
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        return False, [f"SYNTAX_ERROR:L{exc.lineno}:{exc.msg}"]

    has_expected_fn = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == expected_fn_name:
            # 仅统计模块顶层函数名命中
            if node in tree.body:
                has_expected_fn = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                if not any(mod == p or mod.startswith(p + ".") for p in _ALLOWED_IMPORT_PREFIXES):
                    reasons.append(f"FORBIDDEN_IMPORT:{mod}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level != 0 or not any(mod == p or mod.startswith(p + ".") for p in _ALLOWED_IMPORT_PREFIXES):
                reasons.append(f"FORBIDDEN_IMPORT_FROM:{mod}")
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_NAMES:
            reasons.append(f"FORBIDDEN_BUILTIN:{node.id}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            reasons.append(f"FORBIDDEN_DUNDER_ATTR:{node.attr}")

    if not has_expected_fn:
        reasons.append(f"MISSING_ENTRYPOINT:{expected_fn_name}")
    return len(reasons) == 0, reasons


@dataclass(frozen=True)
class FitnessScore:
    """不可变字典序帕累托适应度评分。"""

    case_count: int
    valid_cases: int
    total_hard_violations: int
    starved_rigid_cases: int
    priority_inversion_cases: int
    avg_rigid_fulfillment_pct: float
    avg_utilization_pct: float
    p10_utilization_pct: float
    avg_gap_to_ub_pct: float
    worst_gap_to_ub_pct: float
    avg_runtime_s: float

    @property
    def is_valid(self) -> bool:
        return (
            self.case_count > 0
            and self.valid_cases == self.case_count
            and self.total_hard_violations == 0
            and self.starved_rigid_cases == 0
            and self.priority_inversion_cases == 0
        )

    def rigid_tier(self) -> int:
        """刚性履约分档（0–6）：档位越高越接近"刚性全满足"。

        dense / general 这类场景此前出现"利用率 95% 但刚性只有 30–70%"的退化解，
        根因是排序键把紧上界差距放在刚性之前，搜索自然牺牲刚性换填充率。
        """
        r = float(self.avg_rigid_fulfillment_pct)
        for tier, threshold in ((6, 99.0), (5, 97.0), (4, 95.0), (3, 90.0), (2, 80.0), (1, 70.0)):
            if r >= threshold:
                return tier
        return 0

    def sort_key(self) -> Tuple[int, ...]:
        """严格字典序：合规 -> 刚性分档 -> 刚性值 -> -紧上界差距 -> P10托底 -> 平均利用率。

        默认「刚性优先」（RSI_RIGID_FIRST=0 可回退到历史口径：差距优先、刚性排第四）。
        """
        if os.environ.get("RSI_RIGID_FIRST", "1") == "0":
            return (
                1 if self.is_valid else 0,
                round(-self.avg_gap_to_ub_pct, 4),
                round(self.p10_utilization_pct, 4),
                round(self.avg_rigid_fulfillment_pct, 3),
                round(self.avg_utilization_pct, 4),
            )
        return (
            1 if self.is_valid else 0,
            self.rigid_tier(),
            round(self.avg_rigid_fulfillment_pct, 2),
            round(-self.avg_gap_to_ub_pct, 4),
            round(self.p10_utilization_pct, 4),
            round(self.avg_utilization_pct, 4),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "case_count": self.case_count,
            "valid_cases": self.valid_cases,
            "total_hard_violations": self.total_hard_violations,
            "starved_rigid_cases": self.starved_rigid_cases,
            "priority_inversion_cases": self.priority_inversion_cases,
            "avg_rigid_fulfillment_pct": round(self.avg_rigid_fulfillment_pct, 4),
            "avg_utilization_pct": round(self.avg_utilization_pct, 4),
            "p10_utilization_pct": round(self.p10_utilization_pct, 4),
            "avg_gap_to_ub_pct": round(self.avg_gap_to_ub_pct, 4),
            "worst_gap_to_ub_pct": round(self.worst_gap_to_ub_pct, 4),
            "avg_runtime_s": round(self.avg_runtime_s, 4),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FitnessScore":
        return cls(
            case_count=int(data.get("case_count", 0)),
            valid_cases=int(data.get("valid_cases", 0)),
            total_hard_violations=int(data.get("total_hard_violations", 0)),
            starved_rigid_cases=int(data.get("starved_rigid_cases", 0)),
            priority_inversion_cases=int(data.get("priority_inversion_cases", 0)),
            avg_rigid_fulfillment_pct=float(data.get("avg_rigid_fulfillment_pct", 0.0)),
            avg_utilization_pct=float(data.get("avg_utilization_pct", 0.0)),
            p10_utilization_pct=float(data.get("p10_utilization_pct", 0.0)),
            avg_gap_to_ub_pct=float(data.get("avg_gap_to_ub_pct", 100.0)),
            worst_gap_to_ub_pct=float(data.get("worst_gap_to_ub_pct", 100.0)),
            avg_runtime_s=float(data.get("avg_runtime_s", 0.0)),
        )


def _percentile(values: Sequence[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (p / 100.0) * (len(ordered) - 1)
    lo = int(rank)
    hi = min(len(ordered) - 1, lo + 1)
    frac = rank - lo
    return float(ordered[lo] + frac * (ordered[hi] - ordered[lo]))


def compute_suite_fitness(records: Sequence[Dict[str, Any]]) -> FitnessScore:
    """将单用例评测结果列表聚合成帕累托 FitnessScore。"""
    if not records:
        return FitnessScore(0, 0, 0, 0, 0, 0.0, 0.0, 0.0, 100.0, 100.0, 0.0)
    utils = [float(r.get("utilization_pct", 0.0)) for r in records]
    gaps = [float(r.get("gap_to_ub_pct", 0.0)) for r in records]
    rigids = [float(r.get("rigid_fulfillment_pct", 100.0)) for r in records]
    runtimes = [float(r.get("runtime_s", 0.0)) for r in records]
    valid_cnt = sum(1 for r in records if r.get("is_valid"))
    hard_viols = sum(int(r.get("hard_violations", 0)) for r in records)
    starved = sum(1 for r in records if int(r.get("starved_rigid_count", 0)) > 0)
    inversions = sum(1 for r in records if bool(r.get("priority_inversion", False)))
    return FitnessScore(
        case_count=len(records),
        valid_cases=valid_cnt,
        total_hard_violations=hard_viols,
        starved_rigid_cases=starved,
        priority_inversion_cases=inversions,
        avg_rigid_fulfillment_pct=round(sum(rigids) / len(records), 4),
        avg_utilization_pct=round(sum(utils) / len(records), 4),
        p10_utilization_pct=round(_percentile(utils, 10.0), 4),
        avg_gap_to_ub_pct=round(sum(gaps) / len(records), 4),
        worst_gap_to_ub_pct=round(max(gaps), 4),
        avg_runtime_s=round(sum(runtimes) / len(records), 4),
    )
