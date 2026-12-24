"""
W5.3 场景分类器校准报告：统计自然货单与现有题池的场景占比，并对照 AGENTS.md 门槛。

用途：
- 在训练区间自然生成 N 张货单（不使用题池），统计分类器输出的场景占比；
- 统计现有 dev 池 / v3 套件的占比；
- 输出当前 NICHE_THRESHOLDS、AGENTS.md 表格值的差异与是否满足「每场景 8%~35%」；
- 只产出报告，不改阈值（改阈值需 A2 审批并同步 AGENTS.md）。

输入/输出：
- 输入：--data-dir / --natural-samples / --seed-start
- 输出：data/rsi/reports/niche_calibration/<date>.json + .md

被谁调用：
- W5.3 负责人决策、运维手动
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.rsi.genome import (  # noqa: E402
    NICHE_THRESHOLDS, NICHES, classify_manifest_niche,
)
from backend.solver_v2.rsi.order_factory import generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402


def _classify(case: Dict[str, Any]) -> str:
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    return classify_manifest_niche(extract_manifest_features(container, skus))


def _proportions(cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts = Counter(_classify(c) for c in cases)
    total = max(1, sum(counts.values()))
    return {"cases": total,
            "counts": {n: int(counts.get(n, 0)) for n in NICHES},
            "pct": {n: round(counts.get(n, 0) / total, 4) for n in NICHES}}


def _natural(seed_start: int, count: int) -> List[Dict[str, Any]]:
    return [generate_order(int(seed_start) + i) for i in range(int(count))]


def _pool_cases(data_dir: Path) -> List[Dict[str, Any]]:
    path = Path(data_dir) / "virtual_orders" / "train.jsonl"
    cases = []
    if not path.exists():
        return cases
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            cases.append(json.loads(line))
        except ValueError:
            continue
    return cases


def _agents_thresholds() -> Dict[str, Any]:
    """从 AGENTS.md 第二章表格解析阈值（仅用于对照，不修改文件）。"""
    path = PROJECT_ROOT / "AGENTS.md"
    out: Dict[str, Any] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        if "door_thin" in line and "thin_item_ratio" in line:
            m = re.search(r">=\s*([0-9.]+)", line)
            if m:
                out["door_thin_ratio"] = float(m.group(1))
        if "fragile_top" in line and "top_cap_ratio" in line:
            m = re.search(r"top_cap_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["fragile_top_cap"] = float(m.group(1))
        if "dense_thin" in line and "thin_item_ratio" in line:
            m = re.search(r"thin_item_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["dense_thin_ratio"] = float(m.group(1))
        if "high_hetero" in line and "sku_count" in line:
            m = re.search(r"sku_count\s*>=\s*([0-9]+)", line)
            if m:
                out["hetero_sku_count"] = int(m.group(1))
    return out


def build(data_dir: Path, *, natural_samples: int = 2000, seed_start: int = 30000) -> Dict[str, Any]:
    natural = _proportions(_natural(seed_start, natural_samples))
    pool = _proportions(_pool_cases(data_dir)) if _pool_cases(data_dir) else {"cases": 0}
    agents = _agents_thresholds()
    mismatch = {k: {"code": NICHE_THRESHOLDS.get(k), "agents_md": v}
                for k, v in agents.items() if NICHE_THRESHOLDS.get(k) != v}
    in_range = {n: 0.08 <= natural["pct"].get(n, 0.0) <= 0.35 for n in NICHES}
    payload = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "natural": natural, "dev_pool": pool,
               "code_thresholds": dict(NICHE_THRESHOLDS),
               "agents_md_thresholds": agents, "mismatch": mismatch,
               "natural_in_8_35_range": in_range,
               "needs_recalibration": not all(in_range.values())}
    out_dir = Path(data_dir) / "reports" / "niche_calibration"
    out_dir.mkdir(parents=True, exist_ok=True)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (out_dir / f"{date}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    lines = [f"# 场景分类校准 {date}", "",
             "| 场景 | 自然占比 | 题池占比 | 在 8%~35% |", "|:---|:---|:---|:---|"]
    for niche in NICHES:
        lines.append(f"| {niche} | {natural['pct'].get(niche, 0):.2%} | "
                     f"{pool.get('pct', {}).get(niche, 0):.2%} | {in_range[niche]} |")
    lines += ["", f"- 代码阈值：{NICHE_THRESHOLDS}", f"- AGENTS.md 阈值：{agents}",
              f"- 不一致项：{mismatch}", f"- 需校准：{payload['needs_recalibration']}"]
    (out_dir / f"{date}.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W5.3 场景分类器校准报告")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--natural-samples", type=int, default=2000)
    parser.add_argument("--seed-start", type=int, default=30000)
    args = parser.parse_args(argv)
    payload = build(Path(args.data_dir), natural_samples=args.natural_samples,
                    seed_start=args.seed_start)
    print(json.dumps({"natural": payload["natural"]["pct"],
                      "in_range": payload["natural_in_8_35_range"],
                      "needs_recalibration": payload["needs_recalibration"],
                      "mismatch": payload["mismatch"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
