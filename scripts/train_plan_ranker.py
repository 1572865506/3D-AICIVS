#!/usr/bin/env python3
"""训练小型候选排序模型（P1）。

输入：scripts/build_plan_ranking_dataset.py 生成的 JSONL。
输出：JSON 线性 ranker（默认 data/models/plan_ranker.json）。

用法：
    python scripts/train_plan_ranker.py
    python scripts/train_plan_ranker.py --dataset ... --model ...
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.evaluation.plan_ranker import train_logistic

DEFAULT_DATASET = PROJECT_ROOT / "data" / "annotations" / "plan_ranking_dataset.jsonl"
DEFAULT_MODEL = PROJECT_ROOT / "data" / "models" / "plan_ranker.json"


def load_rows(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and "features" in item:
                rows.append(item)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--epochs", type=int, default=500)
    args = ap.parse_args()
    rows = load_rows(Path(args.dataset))
    if not rows:
        print(f"[SKIP] 没有候选排序训练数据: {args.dataset}")
        return 2
    model = train_logistic(rows, epochs=args.epochs)
    model["trained_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    model["dataset"] = str(args.dataset)
    out = Path(args.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[OK] rows={model['metrics']['rows']} "
        f"pairwise={model['metrics']['pairwise_accuracy']} -> {out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
