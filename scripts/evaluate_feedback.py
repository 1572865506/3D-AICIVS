#!/usr/bin/env python3
"""人机协同反馈评估器（P0/P2 数据量化）。

输入：
    - plan_ranking_dataset.jsonl（候选级：label=1 表示专家选中）
    - edit_dataset.jsonl（编辑事件：accepted/action/context）
输出：
    - 候选选择：专家选中 vs 系统推荐的利用率/gate 差异
    - 编辑：接受率、动作分布
    - JSON 摘要（可选）

用途：不训练模型，只回答“人工反馈是否提升”，用于模型上线前 A/B。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]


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


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def summarize_plan_feedback(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(row.get("group_id") or "")].append(row)
    chosen_util, system_util, chosen_gate, system_gate = [], [], [], []
    agree = 0
    for items in groups.values():
        chosen = next((r for r in items if int(r.get("label") or 0) == 1), None)
        system = next((r for r in items if (r.get("features") or {}).get("recommended")), None)
        if chosen is None:
            continue
        chosen_util.append(_num((chosen.get("features") or {}).get("utilization")))
        chosen_gate.append((chosen.get("features") or {}).get("gateVerdict") or "")
        if system is not None:
            system_util.append(_num((system.get("features") or {}).get("utilization")))
            system_gate.append((system.get("features") or {}).get("gateVerdict") or "")
            if system.get("candidate_key") == chosen.get("candidate_key"):
                agree += 1
    n = len(chosen_util)
    return {
        "groups": len(groups),
        "groups_with_choice": n,
        "agreement_with_system": agree,
        "agreement_rate": round(agree / n, 4) if n else None,
        "chosen_avg_utilization": round(sum(chosen_util) / n, 2) if n else None,
        "system_avg_utilization": round(sum(system_util) / len(system_util), 2) if system_util else None,
        "utilization_uplift": (round(sum(chosen_util) / n - sum(system_util) / len(system_util), 2)
                               if n and system_util else None),
        "chosen_gate_counts": dict(Counter(chosen_gate)),
        "system_gate_counts": dict(Counter(system_gate)),
    }


def summarize_edit_sessions(sessions: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    items = list(sessions)
    initial = [float(s.get("initial_util")) for s in items if s.get("initial_util") is not None]
    final = [float(s.get("final_util")) for s in items if s.get("final_util") is not None]
    transitions = Counter(f"{s.get('initial_gate') or 'UNKNOWN'}->{s.get('final_gate') or 'UNKNOWN'}" for s in items)
    edits = [int(s.get("edit_count") or 0) for s in items]
    cav0 = [float(s.get("initial_cavity_total")) for s in items if s.get("initial_cavity_total") is not None]
    cav1 = [float(s.get("final_cavity_total")) for s in items if s.get("final_cavity_total") is not None]
    ab0 = [float(s.get("initial_cavity_abandoned")) for s in items if s.get("initial_cavity_abandoned") is not None]
    ab1 = [float(s.get("final_cavity_abandoned")) for s in items if s.get("final_cavity_abandoned") is not None]
    return {
        "sessions": len(items),
        "avg_initial_utilization": round(sum(initial) / len(initial), 2) if initial else None,
        "avg_final_utilization": round(sum(final) / len(final), 2) if final else None,
        "avg_utilization_uplift": (round(sum(final) / len(final) - sum(initial) / len(initial), 2)
                                   if initial and final else None),
        "avg_initial_cavity_m3": round(sum(cav0) / len(cav0), 4) if cav0 else None,
        "avg_final_cavity_m3": round(sum(cav1) / len(cav1), 4) if cav1 else None,
        "avg_cavity_reduction_m3": (round(sum(cav1) / len(cav1) - sum(cav0) / len(cav0), 4)
                                    if cav0 and cav1 else None),
        "avg_initial_abandoned_m3": round(sum(ab0) / len(ab0), 4) if ab0 else None,
        "avg_final_abandoned_m3": round(sum(ab1) / len(ab1), 4) if ab1 else None,
        "avg_edit_count": round(sum(edits) / len(edits), 2) if edits else None,
        "gate_transitions": dict(transitions),
    }


def summarize_edits(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    items = list(rows)
    accepted = [r for r in items if r.get("accepted")]
    actions = Counter(str(r.get("action") or "") for r in items)
    gates = Counter(((r.get("validation") or {}).get("gateVerdict") or "UNKNOWN") for r in items)
    return {
        "events": len(items),
        "accepted": len(accepted),
        "rejected": len(items) - len(accepted),
        "acceptance_rate": round(len(accepted) / len(items), 4) if items else None,
        "action_counts": dict(actions),
        "gate_counts": dict(gates),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", default=str(PROJECT_ROOT / "data" / "annotations" / "plan_ranking_dataset.jsonl"))
    ap.add_argument("--edits", default=str(PROJECT_ROOT / "data" / "feedback" / "edit_dataset.jsonl"))
    ap.add_argument("--output", default="")
    ap.add_argument("--db", default=str(PROJECT_ROOT / "data" / "feedback.db"))
    args = ap.parse_args()
    plan_rows = _load_jsonl(Path(args.plans))
    edit_rows = _load_jsonl(Path(args.edits))
    sessions = []
    try:
        db_path = Path(args.db)
        if db_path.exists():
            from backend.feedback import EditStore
            store = EditStore(str(db_path))
            try:
                sessions = store.list_edit_sessions(500)
            finally:
                store.close()
    except Exception:
        sessions = []
    result = {
        "plan_feedback": summarize_plan_feedback(plan_rows),
        "edit_feedback": summarize_edits(edit_rows),
        "edit_sessions": summarize_edit_sessions(sessions),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
