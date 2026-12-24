"""
W3.1 构建 v3 盲测套件与扩充 dev 题池。

用途：
- 从 `order_factory` 的盲测种子区间生成统计显著性门禁用套件：
  - `bench/suites/val_v3_suite.json`：种子 90000~93999，每场景 ≥30 题；
  - `bench/suites/frozen_v3_suite.json` + `.sha256`：种子 94000~97999，每场景 ≥30 题且总计 ≥180；
- 向 `data/rsi/virtual_orders/train.jsonl` **追加**新种子（训练区间 20000~79999），
  使每个场景 dev 池 ≥96 题；绝不重建已有题目（保持题序稳定）。

输入/输出：
- 输入：--out-dir（默认 bench/suites）、--data-dir（默认 data/rsi）、--min-per-niche（默认 30）、
  --dev-target（默认 96）、--skip-dev、--dry-run
- 输出：套件 JSON/.sha256、扩充后的 train.jsonl、统计摘要

被谁调用：
- W3 首次部署、题库升级、`rsi_test_driver.py` 初始化
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES, classify_manifest_niche  # noqa: E402
from backend.solver_v2.rsi.order_factory import generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402

TRAIN_SEED_RANGE = (20000, 79999)
VAL_SEED_RANGE = (90000, 93999)
FROZEN_SEED_RANGE = (94000, 97999)


def _classify(case: Dict[str, Any]) -> str:
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    return classify_manifest_niche(extract_manifest_features(container, skus))


def _build_suite(seed_range: tuple, min_per_niche: int) -> List[Dict[str, Any]]:
    """按分类器结果自然分桶，直至每个场景不少于 min_per_niche。"""
    counts: Dict[str, int] = Counter()
    buckets: Dict[str, List[Dict[str, Any]]] = {n: [] for n in NICHES}
    lo, hi = seed_range
    for seed in range(lo, hi + 1):
        if all(counts[n] >= min_per_niche for n in NICHES):
            break
        case = generate_order(int(seed))
        niche = _classify(case)
        if counts[niche] >= min_per_niche:
            continue
        buckets[niche].append(case)
        counts[niche] += 1
    return [case for n in NICHES for case in buckets[n]]


def _write_suite(out_dir: Path, name: str, cases: List[Dict[str, Any]], seed_range: tuple) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "cases": cases, "count": len(cases), "suite": name, "version": 3,
        "seed_range": list(seed_range),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "profiles": dict(Counter(str((c.get("meta") or {}).get("profile")) for c in cases)),
    }
    path = out_dir / f"{name}_suite.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expand_dev_pool(data_dir: Path, target: int = 96) -> Dict[str, Any]:
    """向 train.jsonl 追加新种子，使每场景 ≥target；保留原题序、不重建。"""
    pool_path = Path(data_dir) / "virtual_orders" / "train.jsonl"
    if not pool_path.exists():
        return {"path": str(pool_path), "error": "TRAIN_POOL_MISSING"}
    existing_lines: List[str] = []
    existing_seeds = set()
    counts: Dict[str, int] = Counter()
    for line in pool_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        existing_lines.append(line)
        try:
            case = json.loads(line)
        except ValueError:
            continue
        seed = int(case.get("seed") or -1)
        if seed >= 0:
            existing_seeds.add(seed)
        try:
            counts[_classify(case)] += 1
        except Exception:  # noqa: BLE001 - 坏题不阻断
            continue
    added_by_niche: Dict[str, int] = Counter()
    added = 0
    lo, hi = TRAIN_SEED_RANGE
    for seed in range(lo, hi + 1):
        if all(counts[n] >= target for n in NICHES):
            break
        if seed in existing_seeds:
            continue
        case = generate_order(int(seed))
        try:
            niche = _classify(case)
        except Exception:  # noqa: BLE001
            continue
        if counts[niche] >= target:
            continue
        existing_lines.append(json.dumps(case, ensure_ascii=False))
        existing_seeds.add(int(seed))
        counts[niche] += 1
        added_by_niche[niche] += 1
        added += 1
    tmp = pool_path.with_name(pool_path.name + ".tmp")
    tmp.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
    os.replace(tmp, pool_path)
    return {"path": str(pool_path), "added": added, "counts": dict(counts),
            "added_by_niche": dict(added_by_niche)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W3.1 构建 v3 盲测套件与扩充 dev 题池")
    parser.add_argument("--out-dir", default=str(PROJECT_ROOT / "bench" / "suites"))
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--min-per-niche", type=int, default=30)
    parser.add_argument("--dev-target", type=int, default=96)
    parser.add_argument("--skip-dev", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    val_cases = _build_suite(VAL_SEED_RANGE, args.min_per_niche)
    frozen_cases = _build_suite(FROZEN_SEED_RANGE, args.min_per_niche)
    print(json.dumps({
        "val_v3": {"count": len(val_cases), "by_niche": dict(Counter(_classify(c) for c in val_cases))},
        "frozen_v3": {"count": len(frozen_cases),
                      "by_niche": dict(Counter(_classify(c) for c in frozen_cases))},
    }, ensure_ascii=False, indent=2))
    if args.dry_run:
        return 0
    out_dir = Path(args.out_dir)
    val_path = _write_suite(out_dir, "val_v3", val_cases, VAL_SEED_RANGE)
    frozen_path = _write_suite(out_dir, "frozen_v3", frozen_cases, FROZEN_SEED_RANGE)
    sha = _sha256(frozen_path)
    (out_dir / "frozen_v3_suite.sha256").write_text(f"{sha}  {frozen_path.name}\n", encoding="utf-8")
    print(json.dumps({"val_path": str(val_path), "frozen_path": str(frozen_path),
                      "frozen_sha256": sha}, ensure_ascii=False, indent=2))
    if not args.skip_dev:
        print(json.dumps(_expand_dev_pool(Path(args.data_dir), args.dev_target),
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
