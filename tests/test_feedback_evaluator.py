"""反馈评估器：候选选择/编辑事件量化回归。"""

from __future__ import annotations

from scripts.evaluate_feedback import summarize_edits, summarize_plan_feedback


def _plan_rows():
    rows = []
    for g in range(2):
        rows.append({
            "group_id": f"g{g}", "candidate_key": "main", "label": 0,
            "features": {"utilization": 90.0, "gateVerdict": "WARN", "recommended": True},
        })
        rows.append({
            "group_id": f"g{g}", "candidate_key": "alt", "label": 1,
            "features": {"utilization": 93.0, "gateVerdict": "PASS", "recommended": False},
        })
    return rows


def test_summarize_plan_feedback_detects_uplift_and_disagreement():
    result = summarize_plan_feedback(_plan_rows())
    assert result["groups_with_choice"] == 2
    assert result["agreement_rate"] == 0.0
    assert result["chosen_avg_utilization"] == 93.0
    assert result["system_avg_utilization"] == 90.0
    assert result["utilization_uplift"] == 3.0
    assert result["chosen_gate_counts"]["PASS"] == 2


def test_summarize_edits_counts_acceptance_and_actions():
    rows = [
        {"action": "move", "accepted": True, "validation": {"gateVerdict": "WARN"}},
        {"action": "swap", "accepted": False, "validation": {"gateVerdict": "REJECT"}},
        {"action": "move", "accepted": True, "validation": {"gateVerdict": "WARN"}},
    ]
    result = summarize_edits(rows)
    assert result["events"] == 3
    assert result["accepted"] == 2
    assert result["acceptance_rate"] == 0.6667
    assert result["action_counts"] == {"move": 2, "swap": 1}
    assert result["gate_counts"] == {"WARN": 2, "REJECT": 1}


def test_summarize_empty_inputs_are_safe():
    result = summarize_plan_feedback([])
    assert result["groups_with_choice"] == 0
    assert result["agreement_rate"] is None
    assert summarize_edits([])["acceptance_rate"] is None


def test_summarize_edit_sessions_uplift_and_transitions():
    from scripts.evaluate_feedback import summarize_edit_sessions
    result = summarize_edit_sessions([
        {"initial_util": 90.0, "final_util": 93.0, "initial_gate": "REJECT",
         "final_gate": "PASS", "edit_count": 4},
        {"initial_util": 92.0, "final_util": 94.0, "initial_gate": "WARN",
         "final_gate": "WARN", "edit_count": 2},
    ])
    assert result["sessions"] == 2
    assert result["avg_initial_utilization"] == 91.0
    assert result["avg_final_utilization"] == 93.5
    assert result["avg_utilization_uplift"] == 2.5
    assert result["gate_transitions"] == {"REJECT->PASS": 1, "WARN->WARN": 1}
    assert result["avg_edit_count"] == 3.0


def test_summarize_edit_sessions_cavity_reduction():
    from scripts.evaluate_feedback import summarize_edit_sessions
    result = summarize_edit_sessions([
        {"initial_util": 90, "final_util": 93, "initial_gate": "WARN", "final_gate": "PASS",
         "initial_cavity_total": 5.69, "final_cavity_total": 2.0,
         "initial_cavity_abandoned": 1.7, "final_cavity_abandoned": 0.0, "edit_count": 3},
    ])
    assert result["avg_initial_cavity_m3"] == 5.69
    assert result["avg_final_cavity_m3"] == 2.0
    assert result["avg_cavity_reduction_m3"] == -3.69
    assert result["avg_final_abandoned_m3"] == 0.0
