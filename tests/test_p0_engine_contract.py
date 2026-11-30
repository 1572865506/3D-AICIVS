"""
P0 泛化基准与新通用引擎契约守护单测。

覆盖项：
1. 校验 frozen_test_suite.json 的 SHA-256 与 frozen_test_suite.sha256 一致；
2. 校验 bench/generators 同 seed 100% 确定性，且全部场景族均可被 InputAdapter 直接解析；
3. 校验 backend/solver_v2/engine/ 下所有 .py 文件不包含特定货单 SKU 硬编码（防过拟合守卫）；
4. 校验 solve_with_engine(..., engine="legacy") 正常求解并通过 validate_plan_hard_constraints；
5. 校验 solve_with_engine(..., engine="v2") 抛出清晰的 EngineNotImplementedError。
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine import (
    EngineNotImplementedError,
    EnginePlan,
    solve_with_engine,
    validate_plan_hard_constraints,
)
from bench.generators import SUPPORTED_FAMILIES, generate_case

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUITES_DIR = PROJECT_ROOT / "bench" / "suites"
ENGINE_DIR = PROJECT_ROOT / "backend" / "solver_v2" / "engine"

_FORBIDDEN_HARDCODE_PATTERNS = (
    re.compile(r"\bSKU-0\d*\b"),
    re.compile(r"\bSKU-1\d*\b"),
    re.compile(r"\b14-SKU\b", re.IGNORECASE),
    re.compile(r"TALL-SLENDER-TIPPING"),
)


def test_frozen_suite_sha256_integrity() -> None:
    """盲测冻结套件哈希必须与 sha256 锁文件完全一致，防止篡改或泄漏调参。"""
    suite_path = SUITES_DIR / "frozen_test_suite.json"
    sha_path = SUITES_DIR / "frozen_test_suite.sha256"
    assert suite_path.exists(), "缺少 frozen_test_suite.json"
    assert sha_path.exists(), "缺少 frozen_test_suite.sha256"

    expected_sha = sha_path.read_text(encoding="utf-8").strip().split()[0]
    actual_sha = hashlib.sha256(suite_path.read_bytes()).hexdigest()
    assert actual_sha == expected_sha, (
        f"frozen_test_suite.json 哈希校验失败: actual={actual_sha}, expected={expected_sha}"
    )

    payload = json.loads(suite_path.read_text(encoding="utf-8"))
    assert payload["count"] == 12
    assert len(payload["cases"]) == 12


def test_dev_and_val_suites_exist_with_expected_counts() -> None:
    """dev(12) / val(8) 套件存在且与 frozen(12) 种子完全隔离。"""
    dev = json.loads((SUITES_DIR / "dev_suite.json").read_text(encoding="utf-8"))
    val = json.loads((SUITES_DIR / "val_suite.json").read_text(encoding="utf-8"))
    frozen = json.loads((SUITES_DIR / "frozen_test_suite.json").read_text(encoding="utf-8"))

    assert len(dev["cases"]) == 12
    assert len(val["cases"]) == 8
    assert len(frozen["cases"]) == 12

    dev_seeds = {c["seed"] for c in dev["cases"]}
    val_seeds = {c["seed"] for c in val["cases"]}
    frozen_seeds = {c["seed"] for c in frozen["cases"]}
    assert dev_seeds.isdisjoint(val_seeds)
    assert dev_seeds.isdisjoint(frozen_seeds)
    assert val_seeds.isdisjoint(frozen_seeds)


@pytest.mark.parametrize("family", SUPPORTED_FAMILIES)
def test_generator_determinism_and_input_adapter_compat(family: str) -> None:
    """同 seed 100% 确定性复现，且输出可被 InputAdapter 零转换直接解析。"""
    c1 = generate_case(family, seed=777)
    c2 = generate_case(family, seed=777)
    assert c1 == c2, f"场景族 {family} 同 seed 生成结果不一致"

    container = InputAdapter.parse_container(c1["container"])
    skus = InputAdapter.parse_cargo_list(c1["manifest"])
    assert container.volume > 0
    assert len(skus) == len(c1["manifest"])


def test_engine_package_has_no_sku_or_manifest_hardcoding() -> None:
    """CI 防过拟合守卫：backend/solver_v2/engine/ 下禁止任何特定 SKU ID 或货单名硬编码。"""
    py_files = sorted(ENGINE_DIR.rglob("*.py"))
    assert len(py_files) >= 4, "engine 目录缺少核心契约模块"

    offenders = []
    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for pat in _FORBIDDEN_HARDCODE_PATTERNS:
            if pat.search(text):
                offenders.append(f"{py_file.name}:{pat.pattern}")
    assert not offenders, f"engine 模块检测到禁止的特定货单/SKU硬编码: {offenders}"


def test_solve_with_engine_legacy_and_hard_gate() -> None:
    """engine='legacy' 可正常求解并通过统一硬约束门禁复检。"""
    case = generate_case("underfilled_rigid", seed=314, container_type="20GP")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    plan = solve_with_engine(container, skus, engine="legacy", budget_s=3.0, seed=42)
    assert isinstance(plan, EnginePlan)
    assert plan.engine == "legacy"
    assert plan.score.placed_count > 0
    assert plan.score.volume_utilization_pct > 0.0

    report = validate_plan_hard_constraints(container, plan.raw_placements, skus)
    assert report.collision_count == 0
    assert report.oob_count == 0
    assert report.total_hard_violations == 0
    assert report.is_valid is True


def test_solve_with_engine_v2_enabled_and_hard_gate() -> None:
    """engine='v2' 在 P1 阶段已接入，应返回合法 EnginePlan 且通过统一硬约束门禁。"""
    case = generate_case("br_low", seed=123, container_type="20GP")
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])

    plan = solve_with_engine(container, skus, engine="v2", budget_s=2.0, seed=42)
    assert isinstance(plan, EnginePlan)
    assert plan.engine == "v2"
    assert plan.score.placed_count > 0
    assert plan.score.is_valid is True
    assert plan.score.hard_violation_count == 0
    assert issubclass(EngineNotImplementedError, NotImplementedError)
