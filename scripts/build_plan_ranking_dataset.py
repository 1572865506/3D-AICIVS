#!/usr/bin/env python3
"""把专家候选方案标注转换为候选排序训练集（P0/P1 数据地基）。

输入：data/annotations/annotations.jsonl（每行一条专家标注，含 plans / chosenPlanKey）。
输出：一行一个候选方案的 JSONL，字段：
    group_id, candidate_key, label(1=专家选中), features, annotation

用途：训练小型 Learning-to-Rank 模型；不修改生产求解器。

用法：
    python scripts/build_plan_ranking_dataset.py
    python scripts/build_plan_ranking_dataset.py --input ... --output ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = PROJECT_ROOT / "data" / "annotations" / "annotations.jsonl"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "annotations" / "plan_ranking_dataset.jsonl"

FEATURE_FIELDS = (
    "utilization", "placedCount", "rigidRatioPct", "score", "grade",
    "gateVerdict", "planQualityScore", "recommended", "profile",
)


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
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
            if isinstance(item, dict):
                rows.append(item)
    return rows


def adoption_to_records(adoptions: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把 plan_feedback 采用记录转换为与专家标注一致的结构。"""
    out = []
    for item in adoptions:
        out.append({
            "annotationId": f"pf_{item.get('id')}",
            "solutionId": item.get("plan_id"),
            "chosenPlanKey": item.get("chosen_plan_key"),
            "recommendedPlanKey": item.get("recommended_plan_key"),
            "plans": item.get("plans") or [],
            "manifestFeatures": item.get("manifestFeatures") or {},
            "rating": "ADOPTED",
            "annotator": item.get("operator") or "ui-adopt",
            "timestamp": item.get("created_at"),
        })
    return out


def build_rows(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """将标注记录展开为候选级训练行。没有候选或没有选择时跳过。"""
    out: List[Dict[str, Any]] = []
    for rec in records:
        plans = rec.get("plans")
        chosen = str(rec.get("chosenPlanKey") or "")
        if not isinstance(plans, list) or not plans or not chosen:
            continue
        if not any(str(p.get("key") or "") == chosen for p in plans if isinstance(p, dict)):
            continue
        group_id = str(rec.get("annotationId") or rec.get("solutionId") or rec.get("timestamp") or "")
        manifest = rec.get("manifestFeatures") or {}
        for plan in plans:
            if not isinstance(plan, dict):
                continue
            key = str(plan.get("key") or "")
            features = {field: plan.get(field) for field in FEATURE_FIELDS}
            features["manifestSkuCount"] = manifest.get("skuCount")
            features["manifestTotalCbm"] = manifest.get("totalCbm")
            features["manifestPanelRatio"] = manifest.get("panelRatio")
            features["manifestFragileQty"] = manifest.get("fragileQty")
            out.append({
                "group_id": group_id,
                "candidate_key": key,
                "label": 1 if key == chosen else 0,
                "features": features,
                "annotation": {
                    "rating": rec.get("rating"),
                    "score": rec.get("score"),
                    "tags": rec.get("tags") or [],
                    "annotator": rec.get("annotator"),
                    "timestamp": rec.get("timestamp"),
                },
            })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(DEFAULT_INPUT))
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT))
    ap.add_argument("--db", default=str(PROJECT_ROOT / "data" / "feedback.db"))
    args = ap.parse_args()
    records = _load_jsonl(Path(args.input))
    db_path = Path(args.db)
    if db_path.exists():
        try:
            from backend.feedback import EditStore
            store = EditStore(str(db_path))
            try:
                records += adoption_to_records(store.list_plan_feedback(500))
            finally:
                store.close()
        except Exception:
            pass
    rows = build_rows(records)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    groups = {row["group_id"] for row in rows}
    print(f"annotations={len(records)} groups={len(groups)} rows={len(rows)} -> {out}")
    return 0 if rows else 2


if __name__ == "__main__":
    sys.exit(main())
