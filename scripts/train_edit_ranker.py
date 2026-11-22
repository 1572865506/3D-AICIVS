#!/usr/bin/env python3
"""训练小型编辑动作排序器（P3）。

输入：data/feedback/edit_dataset.jsonl（build_edit_dataset.py 导出）。
输出：data/models/edit_ranker.json。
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

from backend.feedback.edit_ranker import train_edit_logistic

DEFAULT_DATASET = PROJECT_ROOT / "data" / "feedback" / "edit_dataset.jsonl"
DEFAULT_MODEL = PROJECT_ROOT / "data" / "models" / "edit_ranker.json"


def _axis(event: Dict[str, Any]) -> str:
    delta = event.get("delta") or {}
    values = {a: abs(float(delta.get(a, 0) or 0)) for a in ("x", "y", "z")}
    axis = max(values, key=values.get)
    return axis if values[axis] > 1e-6 else ""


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
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            rows.append({
                "action": ev.get("action") or "move",
                "axis": _axis(ev),
                "pose": ev.get("after") or {},
                "context": ev.get("context") or {},
                "container": (ev.get("context") or {}).get("container"),
                "valid": bool((ev.get("validation") or {}).get("valid", False)),
                "label": 1 if ev.get("accepted") else 0,
            })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(DEFAULT_DATASET))
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--epochs", type=int, default=400)
    args = ap.parse_args()
    rows = load_rows(Path(args.dataset))
    if not rows:
        print(f"[SKIP] 没有编辑训练数据: {args.dataset}")
        return 2
    model = train_edit_logistic(rows, epochs=args.epochs)
    model["trained_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    model["dataset"] = str(args.dataset)
    out = Path(args.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] rows={model['metrics']['rows']} pairwise={model['metrics']['pairwise_accuracy']} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
