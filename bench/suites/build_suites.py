"""
泛化基准测试套件构建与冻结脚本（P0）。

用途：
- 调用 bench.generators.standard_gen 生成 3 套互不重叠种子的独立 JSON 套件：
  - bench/suites/dev_suite.json（12 实例，供开发调参）
  - bench/suites/val_suite.json（8 实例，供验证）
  - bench/suites/frozen_test_suite.json（12 实例，严格盲测冻结）
- 生成 bench/suites/frozen_test_suite.sha256 锁定盲测集哈希，防止篡改或过拟合泄漏。

被谁调用：
- 命令行直接执行 `python bench/suites/build_suites.py`
"""
import hashlib
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bench.generators.standard_gen import generate_case

SUITES_DIR = Path(__file__).resolve().parent

SuiteSpec = List[Tuple[str, int, Optional[str]]]

DEV_SPEC: SuiteSpec = [
    ("br_low", 1001, "40HQ"),
    ("br_low", 1002, "20GP"),
    ("br_mid", 1011, "40HQ"),
    ("br_mid", 1012, "40GP"),
    ("br_high", 1021, "40HQ"),
    ("br_extreme", 1031, "45HQ"),
    ("industrial_mixed", 1040, "20GP"),
    ("industrial_mixed", 1041, "40GP"),
    ("industrial_mixed", 1042, "40HQ"),
    ("multistop_and_long", 1051, "40HQ"),
    ("underfilled_rigid", 1061, "40HQ"),
    ("underfilled_rigid", 1062, "20GP"),
]

VAL_SPEC: SuiteSpec = [
    ("br_low", 2001, "40GP"),
    ("br_mid", 2011, "40HQ"),
    ("br_high", 2021, "45HQ"),
    ("br_extreme", 2031, "40HQ"),
    ("industrial_mixed", 2043, "45HQ"),
    ("industrial_mixed", 2040, "20GP"),
    ("multistop_and_long", 2051, "40GP"),
    ("underfilled_rigid", 2061, "40HQ"),
]

FROZEN_SPEC: SuiteSpec = [
    ("br_low", 9001, "40HQ"),
    ("br_low", 9002, "45HQ"),
    ("br_mid", 9011, "20GP"),
    ("br_mid", 9012, "40HQ"),
    ("br_high", 9021, "40GP"),
    ("br_extreme", 9031, "45HQ"),
    ("industrial_mixed", 9040, "20GP"),
    ("industrial_mixed", 9041, "40GP"),
    ("industrial_mixed", 9042, "40HQ"),
    ("industrial_mixed", 9043, "45HQ"),
    ("multistop_and_long", 9051, "40HQ"),
    ("underfilled_rigid", 9061, "40GP"),
]


def build_suite_payload(suite_name: str, specs: SuiteSpec) -> Dict[str, object]:
    """根据规格清单构建确定性套件字典。"""
    cases = [generate_case(fam, seed, ctype) for fam, seed, ctype in specs]
    return {
        "suite": suite_name,
        "version": "1.0",
        "count": len(cases),
        "cases": cases,
    }


def write_json_deterministic(path: Path, payload: Dict[str, object]) -> str:
    """以确定性格式（sort_keys=True）写入 JSON 并返回 SHA-256 十六进制摘要。"""
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    data = raw.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def build_all_suites() -> Dict[str, str]:
    """构建全部 3 套套件并写出 frozen_test_suite.sha256。"""
    SUITES_DIR.mkdir(parents=True, exist_ok=True)
    digests: Dict[str, str] = {}

    for name, spec in (
        ("dev_suite", DEV_SPEC),
        ("val_suite", VAL_SPEC),
        ("frozen_test_suite", FROZEN_SPEC),
    ):
        target = SUITES_DIR / f"{name}.json"
        digest = write_json_deterministic(target, build_suite_payload(name, spec))
        digests[name] = digest

    sha_file = SUITES_DIR / "frozen_test_suite.sha256"
    sha_file.write_text(f"{digests['frozen_test_suite']}  frozen_test_suite.json\n", encoding="utf-8")
    return digests


if __name__ == "__main__":
    result = build_all_suites()
    for suite_name, sha in result.items():
        print(f"{suite_name}.json -> sha256={sha[:16]}...")
