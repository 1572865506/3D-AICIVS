#!/usr/bin/env python3
"""导出人工编辑数据集（P2→P3）。

输入：data/feedback.db 的 edit_events。
输出：一行一个编辑事件的 JSONL，含 before/after、delta、动作、原因、校验与上下文。

用法：
    python scripts/build_edit_dataset.py
    python scripts/build_edit_dataset.py --db ... --output ... --plan ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.feedback import EditStore


def _delta(before: Any, after: Any) -> Dict[str, float]:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {}
    out = {}
    for axis in ("x", "y", "z"):
        try:
            out[axis] = round(float(after.get(axis, 0)) - float(before.get(axis, 0)), 4)
        except (TypeError, ValueError):
            out[axis] = 0.0
    return out


def build_rows(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for ev in events:
        rows.append({
            "event_id": ev.get("id"),
            "plan_id": ev.get("plan_id"),
            "action": ev.get("action"),
            "sku_id": ev.get("sku_id"),
            "box_id": ev.get("box_id"),
            "before": ev.get("before"),
            "after": ev.get("after"),
            "delta": _delta(ev.get("before"), ev.get("after")),
            "reason": ev.get("reason") or "",
            "accepted": bool(ev.get("accepted")),
            "validation": ev.get("validation"),
            "context": ev.get("context"),
            "operator": ev.get("operator") or "",
            "created_at": ev.get("created_at"),
        })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="")
    ap.add_argument("--plan", default="")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--output", default=str(PROJECT_ROOT / "data" / "feedback" / "edit_dataset.jsonl"))
    args = ap.parse_args()
    store = EditStore(args.db or None)
    try:
        events = store.list_events(args.plan, args.limit)
    finally:
        store.close()
    rows = build_rows(events)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"events={len(events)} rows={len(rows)} -> {out}")
    return 0 if rows else 2


if __name__ == "__main__":
    raise SystemExit(main())
