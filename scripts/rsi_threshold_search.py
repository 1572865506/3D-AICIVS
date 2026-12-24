"""
W5.3 阈值搜索：在自然货单上寻找满足「每场景 8%~35%」的 NICHE_THRESHOLDS 候选。

用途：
- 不改代码、不改 AGENTS.md，只输出候选阈值组合与预期占比；
- 供负责人审批 A2 时直接采用；批准后再改 genome.py / AGENTS.md 并重建 v3 套件。

输入/输出：
- 输入：--samples（默认 1000）、--seed-start（默认 30000）
- 输出：stdout 候选表 + data/rsi/reports/niche_calibration/threshold_search.json

被谁调用：
- W5.3 负责人决策、运维手动
"""
import argparse
from itertools import product
import json
from pathlib import Path
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES  # noqa: E402
from backend.solver_v2.rsi.order_factory import generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402


def _features(samples: int, seed_start: int) -> List[Any]:
    out = []
    for i in range(int(samples)):
        case = generate_order(int(seed_start) + i)
        container = InputAdapter.parse_container(case["container"])
        skus = InputAdapter.parse_cargo_list(case["manifest"])
        out.append(extract_manifest_features(container, skus))
    return out


def _classify(f, t: Dict[str, float]) -> str:
    if f.has_multistop:
        return "multistop_lifo"
    if f.has_door_seal and f.thin_item_ratio >= t["door_thin_ratio"]:
        return "door_thin_seal"
    if f.top_cap_ratio >= t["fragile_top_cap"] or f.floor_only_ratio >= t["fragile_floor_only"]:
        return "fragile_top_cap"
    if f.thin_item_ratio >= t["dense_thin_ratio"]:
        return "dense_thin_panel"
    if f.sku_count >= t["hetero_sku_count"]:
        return "high_hetero_mixed"
    return "general_standard"


def _score(feats: List[Any], t: Dict[str, float]):
    counts = {n: 0 for n in NICHES}
    for f in feats:
        counts[_classify(f, t)] += 1
    total = max(1, len(feats))
    pct = {n: counts[n] / total for n in NICHES}
    ok = all(0.08 <= pct[n] <= 0.35 for n in NICHES)
    worst = max(max(0.08 - pct[n], 0.0) + max(pct[n] - 0.35, 0.0) for n in NICHES)
    return ok, worst, pct, counts


def search(feats: List[Any]) -> List[Dict[str, Any]]:
    grid = {
        "door_thin_ratio": (0.10, 0.12, 0.15, 0.20),
        "fragile_top_cap": (0.30, 0.35, 0.40, 0.45, 0.50),
        "fragile_floor_only": (0.30, 0.35, 0.40, 0.45, 0.50),
        "dense_thin_ratio": (0.25, 0.30, 0.35, 0.40),
        "hetero_sku_count": (12, 15, 18, 20),
    }
    results = []
    for combo in product(*grid.values()):
        t = dict(zip(grid.keys(), combo))
        ok, worst, pct, counts = _score(feats, t)
        results.append({"thresholds": t, "ok": ok, "worst_violation": round(worst, 4),
                        "pct": {k: round(v, 4) for k, v in pct.items()},
                        "counts": counts})
    results.sort(key=lambda r: (not r["ok"], r["worst_violation"],
                                abs(r["pct"]["general_standard"] - 0.2)))
    return results[:10]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W5.3 阈值搜索")
    parser.add_argument("--samples", type=int, default=1000)
    parser.add_argument("--seed-start", type=int, default=30000)
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    args = parser.parse_args(argv)
    feats = _features(args.samples, args.seed_start)
    best = search(feats)
    out_dir = Path(args.data_dir) / "reports" / "niche_calibration"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "threshold_search.json").write_text(
        json.dumps({"samples": args.samples, "seed_start": args.seed_start, "top": best},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    for row in best:
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
