#!/usr/bin/env python3
"""人机协同数据飞轮端到端 smoke。

在临时目录里：
    1. 写入采用反馈（plan_feedback）；
    2. 写入编辑事件（edit_events，含 gate）；
    3. 写入编辑会话（edit_sessions）；
    4. 导出候选排序/编辑训练集；
    5. 训练 P1/P3 小型模型；
    6. 跑反馈评估器。

不接触生产数据，不修改 solver。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.feedback import EditStore
from backend.feedback.edit_ranker import EditActionRanker, train_edit_logistic
from backend.feedback.suggest import suggest_edits
from backend.solver_v2.evaluation.plan_ranker import train_logistic
from scripts.build_edit_dataset import build_rows as build_edit_rows
from scripts.build_plan_ranking_dataset import adoption_to_records, build_rows as build_plan_rows
from scripts.evaluate_feedback import summarize_edit_sessions, summarize_edits, summarize_plan_feedback

CONTAINER = {"code": "40HQ", "usable": {"L": 12.032, "W": 2.352, "H": 2.698}, "maxPayloadKg": 26500}
CARGO = [{"sku": "A", "name": "A", "w": 0.5, "d": 0.4, "h": 0.3, "weight": 10, "quantity": 2}]
PLACEMENTS = [
    {"placement_id": "p1", "sku_id": "A", "x": 0, "y": 0, "z": 0, "dx": 0.5, "dy": 0.4, "dz": 0.3,
     "weight_kg": 10, "orientation": "UPRIGHT_NORMAL"},
    {"placement_id": "p2", "sku_id": "A", "x": 0.6, "y": 0, "z": 0, "dx": 0.5, "dy": 0.4, "dz": 0.3,
     "weight_kg": 10, "orientation": "UPRIGHT_NORMAL"},
]


def run(tmpdir: str | None = None) -> Dict[str, Any]:
    base = Path(tmpdir or tempfile.mkdtemp(prefix="aicivs_flywheel_"))
    db = str(base / "feedback.db")
    store = EditStore(db)
    try:
        # 1) 采用反馈：3 组，专家选择 alt（利用率更高）
        for g in range(3):
            store.add_plan_feedback({
                "planId": f"sol_{g}", "chosenPlanKey": "alt", "recommendedPlanKey": "main",
                "plans": [
                    {"key": "main", "utilization": 90.0, "gateVerdict": "WARN", "recommended": True},
                    {"key": "alt", "utilization": 93.0, "gateVerdict": "PASS", "recommended": False},
                ],
                "manifestFeatures": {"skuCount": 15, "totalCbm": 72.6},
                "operator": "smoke",
            })
        adoptions = store.list_plan_feedback()
        plan_rows = build_plan_rows(adoption_to_records(adoptions))
        plan_model = train_logistic(plan_rows, epochs=300)

        # 2) 编辑事件：接受 move / 拒绝越界 move
        store.add_event({
            "planId": "sol_0", "action": "move", "axis": "x", "skuId": "A", "boxId": "p1",
            "before": PLACEMENTS[0], "after": {**PLACEMENTS[0], "x": 0.05},
            "context": {"manifestSkuCount": 15, "manifestTotalCbm": 72.6, "container": CONTAINER},
        }, {"valid": True, "gateVerdict": "WARN"})
        store.add_event({
            "planId": "sol_0", "action": "move", "axis": "x", "skuId": "A", "boxId": "p1",
            "before": PLACEMENTS[0], "after": {**PLACEMENTS[0], "x": 9.0},
            "context": {"manifestSkuCount": 15, "manifestTotalCbm": 72.6, "container": CONTAINER},
        }, {"valid": False, "gateVerdict": "REJECT"})
        edits = store.list_events()
        edit_rows = build_edit_rows(edits)
        edit_model = train_edit_logistic([
            {"action": "move", "axis": "x", "pose": r.get("after") or {}, "context": r.get("context") or {},
             "container": CONTAINER, "valid": bool((r.get("validation") or {}).get("valid")),
             "label": 1 if r.get("accepted") else 0}
            for r in edits
        ], epochs=200)
        ranker = EditActionRanker(edit_model)
        suggestions = suggest_edits(CONTAINER, CARGO, PLACEMENTS, "p1", step=0.05,
                                    ranker=ranker, context={"manifestSkuCount": 15})
        # 3) 编辑会话
        store.add_edit_session({
            "planId": "sol_0", "operator": "smoke", "initialUtilization": 90.0,
            "initialGateVerdict": "WARN",
        }, {"valid": True, "utilizationPct": 93.0, "gateVerdict": "PASS"})
        sessions = store.list_edit_sessions()
    finally:
        store.close()

    summary = {
        "plan_rows": len(plan_rows),
        "plan_pairwise": plan_model["metrics"]["pairwise_accuracy"],
        "edit_events": len(edit_rows),
        "edit_pairwise": edit_model["metrics"]["pairwise_accuracy"],
        "suggestions": len(suggestions.get("suggestions") or []),
        "plan_eval": summarize_plan_feedback(plan_rows),
        "edit_eval": summarize_edits(edit_rows),
        "session_eval": summarize_edit_sessions(sessions),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    run()
