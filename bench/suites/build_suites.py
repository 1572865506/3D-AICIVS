"""
泛化基准测试套件构建与冻结脚本（P0 / R1）。

用途：
- 调用 bench.generators.standard_gen 生成互不重叠种子的独立 JSON 套件：
  - bench/suites/dev_suite.json（12 实例，供开发调参，种子段 1000+）
  - bench/suites/val_suite.json（8 实例，供验证，种子段 2000+）
  - bench/suites/frozen_test_suite.json（12 实例，旧盲测冻结，种子段 9000+）
  - bench/suites/frozen_v2_suite.json（60 实例，R1 扩充盲测冻结，种子段 20000+）
- 生成对应的 `.sha256` 锁文件，防止篡改或过拟合泄漏。

被谁调用：
- 命令行直接执行 `python bench/suites/build_suites.py --only frozen_v2`
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bench.generators.standard_gen import generate_case

SUITES_DIR = Path(__file__).resolve().parent

SuiteSpec = List[Tuple[str, int, Optional[str]]]
_CONTAINERS: Tuple[str, ...] = ("20GP", "40GP", "40HQ", "45HQ")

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


def _make_family_spec(
    family: str,
    base_seed: int,
    count: int,
    container_offset: int,
) -> SuiteSpec:
    """按固定种子段与均衡柜型轮转生成指定场景族的规格列表。"""
    return [
        (family, base_seed + i, _CONTAINERS[(container_offset + i) % len(_CONTAINERS)])
        for i in range(count)
    ]


# R1 全新 60 例冻结盲测集（种子段 20001-20605，与 dev/val/frozen 零重叠）
FROZEN_V2_SPEC: SuiteSpec = (
    _make_family_spec("br_low", 20001, 10, 0)
    + _make_family_spec("br_mid", 20101, 10, 1)
    + _make_family_spec("br_high", 20201, 10, 2)
    + _make_family_spec("br_extreme", 20301, 10, 3)
    + _make_family_spec("industrial_mixed", 20401, 10, 0)
    + _make_family_spec("multistop_and_long", 20501, 5, 1)
    + _make_family_spec("underfilled_rigid", 20601, 5, 2)
)


def build_suite_payload(
    suite_name: str,
    specs: SuiteSpec,
    *,
    version: str = "1.0",
) -> Dict[str, object]:
    """根据规格清单构建确定性套件字典。"""
    cases = [generate_case(fam, seed, ctype) for fam, seed, ctype in specs]
    return {
        "suite": suite_name,
        "version": version,
        "count": len(cases),
        "cases": cases,
    }


def write_json_deterministic(path: Path, payload: Dict[str, object]) -> str:
    """以确定性格式（sort_keys=True）写入 JSON 并返回 SHA-256 十六进制摘要。"""
    raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    data = raw.encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def build_frozen_v2_suite() -> str:
    """仅生成 60 例冻结盲测集 frozen_v2_suite.json 及其 SHA-256 锁文件。"""
    SUITES_DIR.mkdir(parents=True, exist_ok=True)
    target = SUITES_DIR / "frozen_v2_suite.json"
    digest = write_json_deterministic(
        target,
        build_suite_payload("frozen_v2_suite", FROZEN_V2_SPEC, version="2.0"),
    )
    sha_file = SUITES_DIR / "frozen_v2_suite.sha256"
    sha_file.write_text(f"{digest}  frozen_v2_suite.json\n", encoding="utf-8")
    return digest


def build_all_suites() -> Dict[str, str]:
    """构建全部套件并写出对应冻结集的 SHA-256 锁文件。"""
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
    digests["frozen_v2_suite"] = build_frozen_v2_suite()
    return digests


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建泛化基准测试套件")
    parser.add_argument(
        "--only",
        choices=("all", "frozen_v2"),
        default="frozen_v2",
        help="默认仅生成 frozen_v2，保护旧冻结集不被误覆盖",
    )
    args = parser.parse_args()
    if args.only == "frozen_v2":
        sha = build_frozen_v2_suite()
        print(f"frozen_v2_suite.json -> sha256={sha[:16]}... (count={len(FROZEN_V2_SPEC)})")
    else:
        result = build_all_suites()
        for suite_name, sha in result.items():
            print(f"{suite_name}.json -> sha256={sha[:16]}...")
