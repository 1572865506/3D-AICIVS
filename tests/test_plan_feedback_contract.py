"""P0 候选方案反馈契约与数据集导出回归。"""

from __future__ import annotations

from pathlib import Path

from scripts.build_plan_ranking_dataset import build_rows

ROOT = Path(__file__).resolve().parents[1]


def test_expert_annotation_captures_candidate_choice_and_features():
    src = (ROOT / "frontend" / "src" / "expertAnnotation.js").read_text(encoding="utf-8")
    assert "chosenPlanKey" in src
    assert "manifestFeatures" in src
    assert "getCandidatePlans" in src
    assert "plans," in src


def test_index_has_candidate_plan_selector():
    src = (ROOT / "index.html").read_text(encoding="utf-8")
    assert 'id="expert-chosen-plan"' in src
    assert "setExpertChosenPlan" in src


def test_build_rows_expands_candidates_with_label():
    records = [{
        "annotationId": "ann_1",
        "solutionId": "sol_1",
        "chosenPlanKey": "main",
        "rating": "GOLD",
        "plans": [
            {"key": "main", "utilization": 92.22, "gateVerdict": "WARN", "recommended": True},
            {"key": "alt-1", "utilization": 90.0, "gateVerdict": "PASS", "recommended": False},
        ],
        "manifestFeatures": {"skuCount": 15, "totalCbm": 72.66, "panelRatio": 0.4},
    }]
    rows = build_rows(records)
    assert len(rows) == 2
    assert {r["candidate_key"] for r in rows} == {"main", "alt-1"}
    assert next(r for r in rows if r["candidate_key"] == "main")["label"] == 1
    assert next(r for r in rows if r["candidate_key"] == "alt-1")["label"] == 0
    assert rows[0]["group_id"] == "ann_1"
    assert rows[0]["features"]["manifestSkuCount"] == 15


def test_build_rows_skips_missing_choice():
    assert build_rows([{"plans": [{"key": "main"}]}]) == []
