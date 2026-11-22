"""P2 编辑事件存储与编辑校验。

用途：
    1. 记录人工编辑事件（before/after、动作、原因、验证结果）；
    2. 对客户端提交的完整布局调用 IndependentGlobalValidator 重新裁决；
    3. 为 P3 编辑建议模型提供可回放数据。

边界：
    本模块不生成放置、不修改 solver；只校验和记录。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.domain.models import (
    Orientation3D,
    Placement,
    PlacementContext,
    Point3D,
)
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator

DEFAULT_DB = "data/feedback.db"


class EditStore:
    """SQLite 编辑事件存储；线程安全、幂等建表。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.environ.get("AICIVS_FEEDBACK_DB") or DEFAULT_DB
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS edit_events (
                    id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    sku_id TEXT NOT NULL DEFAULT '',
                    box_id TEXT NOT NULL DEFAULT '',
                    before_json TEXT,
                    after_json TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    validation_json TEXT,
                    context_json TEXT,
                    accepted INTEGER NOT NULL DEFAULT 0,
                    operator TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_edit_plan ON edit_events(plan_id, created_at)")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS plan_feedback (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL DEFAULT '',
                    chosen_plan_key TEXT NOT NULL, recommended_plan_key TEXT NOT NULL DEFAULT '',
                    plans_json TEXT, manifest_json TEXT, operator TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_plan_feedback_plan ON plan_feedback(plan_id, created_at)")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS edit_sessions (
                    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL DEFAULT '',
                    initial_util REAL, initial_gate TEXT, final_util REAL, final_gate TEXT,
                    initial_cavity_total REAL, initial_cavity_abandoned REAL,
                    final_cavity_total REAL, final_cavity_abandoned REAL,
                    edit_count INTEGER NOT NULL DEFAULT 0, accepted_count INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT, operator TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
                )
                """
            )
            self._ensure_column("edit_events", "context_json", "TEXT")
            self._ensure_column("edit_sessions", "initial_cavity_total", "REAL")
            self._ensure_column("edit_sessions", "initial_cavity_abandoned", "REAL")
            self._ensure_column("edit_sessions", "final_cavity_total", "REAL")
            self._ensure_column("edit_sessions", "final_cavity_abandoned", "REAL")
            self._conn.commit()

    def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        cols = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add_event(self, event: Dict[str, Any], validation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        event_id = str(event.get("id") or f"edit_{int(time.time() * 1000)}_{os.urandom(3).hex()}")
        accepted = bool(event.get("accepted", (validation or {}).get("valid", False)))
        row = {
            "id": event_id,
            "plan_id": str(event.get("planId") or event.get("plan_id") or ""),
            "action": str(event.get("action") or "move"),
            "sku_id": str(event.get("skuId") or event.get("sku_id") or ""),
            "box_id": str(event.get("boxId") or event.get("box_id") or ""),
            "before_json": json.dumps(event.get("before"), ensure_ascii=False) if event.get("before") is not None else None,
            "after_json": json.dumps(event.get("after"), ensure_ascii=False) if event.get("after") is not None else None,
            "reason": str(event.get("reason") or ""),
            "validation_json": json.dumps(validation, ensure_ascii=False) if validation is not None else None,
            "context_json": json.dumps(event.get("context"), ensure_ascii=False) if event.get("context") is not None else None,
            "accepted": 1 if accepted else 0,
            "operator": str(event.get("operator") or ""),
            "created_at": time.time(),
        }
        with self._lock:
            self._conn.execute(
                "INSERT INTO edit_events (id,plan_id,action,sku_id,box_id,before_json,after_json,reason,validation_json,context_json,accepted,operator,created_at) "
                "VALUES (:id,:plan_id,:action,:sku_id,:box_id,:before_json,:after_json,:reason,:validation_json,:context_json,:accepted,:operator,:created_at)",
                row,
            )
            self._conn.commit()
        return self._row(row)

    def add_plan_feedback(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """记录用户采用的候选方案（隐式/显式采用反馈）。"""
        chosen = str(payload.get("chosenPlanKey") or payload.get("chosen_plan_key") or "")
        if not chosen:
            raise ValueError("CHOSEN_PLAN_REQUIRED")
        row = {
            "id": str(payload.get("id") or f"pf_{int(time.time() * 1000)}_{os.urandom(3).hex()}"),
            "plan_id": str(payload.get("planId") or payload.get("plan_id") or ""),
            "chosen_plan_key": chosen,
            "recommended_plan_key": str(payload.get("recommendedPlanKey") or payload.get("recommended_plan_key") or ""),
            "plans_json": json.dumps(payload.get("plans") or [], ensure_ascii=False),
            "manifest_json": json.dumps(payload.get("manifestFeatures") or {}, ensure_ascii=False),
            "operator": str(payload.get("operator") or ""),
            "created_at": time.time(),
        }
        with self._lock:
            self._conn.execute(
                "INSERT INTO plan_feedback (id,plan_id,chosen_plan_key,recommended_plan_key,plans_json,manifest_json,operator,created_at) "
                "VALUES (:id,:plan_id,:chosen_plan_key,:recommended_plan_key,:plans_json,:manifest_json,:operator,:created_at)",
                row,
            )
            self._conn.commit()
        return self._plan_row(row)

    def list_plan_feedback(self, limit: int = 200) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 200), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM plan_feedback ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._plan_row(dict(r)) for r in rows]

    @staticmethod
    def _plan_row(row: Dict[str, Any]) -> Dict[str, Any]:
        data = dict(row)
        for key, target in (("plans_json", "plans"), ("manifest_json", "manifestFeatures")):
            raw = data.pop(key, None)
            try:
                data[target] = json.loads(raw) if raw else ([] if target == "plans" else {})
            except (TypeError, json.JSONDecodeError):
                data[target] = [] if target == "plans" else {}
        return data

    def add_edit_session(self, payload: Dict[str, Any], validation: Dict[str, Any]) -> Dict[str, Any]:
        """记录一次人工编辑会话的最终结果，用于自动 vs 人工 A/B。"""
        plan_id = str(payload.get("planId") or payload.get("plan_id") or "")
        with self._lock:
            counts = self._conn.execute(
                "SELECT COUNT(*) AS total, SUM(accepted) AS accepted FROM edit_events WHERE plan_id=?",
                (plan_id,),
            ).fetchone()
            total = int(counts["total"] or 0) if counts else 0
            accepted = int(counts["accepted"] or 0) if counts else 0
            session = {
                "id": str(payload.get("id") or f"es_{int(time.time() * 1000)}_{os.urandom(3).hex()}"),
                "plan_id": plan_id,
                "initial_util": payload.get("initialUtilization"),
                "initial_gate": str(payload.get("initialGateVerdict") or ""),
                "final_util": validation.get("utilizationPct"),
                "final_gate": str(validation.get("gateVerdict") or ""),
                "initial_cavity_total": payload.get("initialCavityTotal"),
                "initial_cavity_abandoned": payload.get("initialCavityAbandoned"),
                "final_cavity_total": (validation.get("cavity") or {}).get("totalM3"),
                "final_cavity_abandoned": (validation.get("cavity") or {}).get("abandonedM3"),
                "edit_count": total,
                "accepted_count": accepted,
                "payload_json": json.dumps(payload, ensure_ascii=False),
                "operator": str(payload.get("operator") or ""),
                "created_at": time.time(),
            }
            self._conn.execute(
                "INSERT INTO edit_sessions (id,plan_id,initial_util,initial_gate,final_util,final_gate,initial_cavity_total,initial_cavity_abandoned,final_cavity_total,final_cavity_abandoned,edit_count,accepted_count,payload_json,operator,created_at) "
                "VALUES (:id,:plan_id,:initial_util,:initial_gate,:final_util,:final_gate,:initial_cavity_total,:initial_cavity_abandoned,:final_cavity_total,:final_cavity_abandoned,:edit_count,:accepted_count,:payload_json,:operator,:created_at)",
                session,
            )
            self._conn.commit()
        return self._session_row(session)

    def list_edit_sessions(self, limit: int = 200) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 200), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM edit_sessions ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._session_row(dict(r)) for r in rows]

    @staticmethod
    def _session_row(row: Dict[str, Any]) -> Dict[str, Any]:
        data = dict(row)
        raw = data.pop("payload_json", None)
        try:
            data["payload"] = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            data["payload"] = {}
        return data

    def summary(self) -> Dict[str, Any]:
        """编辑事件只读汇总：接受率、动作分布、gate 分布。"""
        with self._lock:
            rows = self._conn.execute("SELECT action, accepted, validation_json FROM edit_events").fetchall()
        total = len(rows)
        accepted = sum(1 for r in rows if r["accepted"])
        actions: Dict[str, int] = {}
        gates: Dict[str, int] = {}
        for r in rows:
            action = str(r["action"] or "")
            actions[action] = actions.get(action, 0) + 1
            gate = "UNKNOWN"
            try:
                val = json.loads(r["validation_json"] or "{}")
                gate = str(val.get("gateVerdict") or "UNKNOWN")
            except (TypeError, json.JSONDecodeError):
                pass
            gates[gate] = gates.get(gate, 0) + 1
        return {
            "events": total,
            "accepted": accepted,
            "rejected": total - accepted,
            "acceptanceRate": round(accepted / total, 4) if total else None,
            "actionCounts": actions,
            "gateCounts": gates,
        }

    def list_events(self, plan_id: str = "", limit: int = 100) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 100), 500))
        with self._lock:
            if plan_id:
                rows = self._conn.execute(
                    "SELECT * FROM edit_events WHERE plan_id=? ORDER BY created_at DESC LIMIT ?",
                    (plan_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM edit_events ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(row: Any) -> Dict[str, Any]:
        data = dict(row)
        for key in ("before_json", "after_json", "validation_json", "context_json"):
            raw = data.get(key)
            if isinstance(raw, str) and raw:
                try:
                    data[key.replace("_json", "")] = json.loads(raw)
                except json.JSONDecodeError:
                    data[key.replace("_json", "")] = None
            else:
                data[key.replace("_json", "")] = None
            data.pop(key, None)
        data["accepted"] = bool(data.get("accepted"))
        return data


def validate_layout(container_payload: Dict[str, Any], cargo_payload: List[Dict[str, Any]],
                    placements_payload: List[Dict[str, Any]],
                    include_cavity: bool = False) -> Dict[str, Any]:
    """用独立验证器校验客户端提交的完整布局；返回可 JSON 化的结果。"""
    try:
        container = InputAdapter.parse_container(container_payload)
        cargo = InputAdapter.parse_cargo_list(cargo_payload)
        placements: List[Placement] = []
        for i, p in enumerate(placements_payload or []):
            name = str(p.get("orientation") or "UPRIGHT_NORMAL")
            placements.append(Placement(
                placement_id=str(p.get("placement_id") or p.get("objectId") or f"p_{i}"),
                instance_id=str(p.get("instance_id") or f"i_{i}"),
                sku_id=str(p.get("sku_id") or p.get("sku") or ""),
                position=Point3D(float(p.get("x", 0)), float(p.get("y", 0)), float(p.get("z", 0))),
                orientation=Orientation3D(
                    float(p.get("dx", 0)), float(p.get("dy", 0)), float(p.get("dz", 0)),
                    name, "UPRIGHT" in name, "FLAT" in name, "SIDE" in name,
                ),
                weight_kg=float(p.get("weight_kg", p.get("weight", 0)) or 0),
                context=PlacementContext.MAIN_WALL,
                step_index=i,
            ))
        result = IndependentGlobalValidator.validate(container, placements, cargo)
        violations = [
            {"type": getattr(v.violation_type, "value", str(v.violation_type)),
             "message": str(v.message), "sku_id": getattr(v, "sku_id", "")}
            for v in (result.violations or [])
        ]
        volume = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in placements)
        util = round(100.0 * volume / max(1e-9, container.volume), 2)
        gate = {}
        try:
            solution = SolverSolution(
                "SUCCESS" if result.is_valid else "INVALID",
                container, placements, len(placements),
                max(0, sum(c.quantity.required for c in cargo) - len(placements)),
                util, sum(p.weight_kg for p in placements), result,
                SolverTelemetry(runtime_ms=0.0, steps_committed=len(placements)),
            )
            gate = evaluate_delivery(solution, cargo, container)
        except Exception:
            gate = {}
        out = {
            "valid": bool(result.is_valid),
            "violationCount": len(violations),
            "violations": violations[:20],
            "utilizationPct": util,
            "gateVerdict": gate.get("verdict"),
            "gateBlockedBy": gate.get("blocked_by") or [],
            "gateWarnings": gate.get("warnings") or [],
        }
        if include_cavity:
            try:
                solver = UnifiedSolver(container)
                tensors = solver._convert_cargo_skus_to_tensors(cargo)
                raw = [{
                    "x": p.position.x, "y": p.position.y, "z": p.position.z,
                    "dx": p.orientation.dx, "dy": p.orientation.dy, "dz": p.orientation.dz,
                } for p in placements]
                cavs = solver._compute_cavity_diagnostics(raw, tensors)
                totals = {}
                for c in cavs:
                    cat = str(c.get("exclusion_category") or "UNKNOWN")
                    totals[cat] = totals.get(cat, 0.0) + float(c.get("volume") or 0.0)
                out["cavity"] = {
                    "totalM3": round(sum(totals.values()), 4),
                    "abandonedM3": round(totals.get("STRATEGY_ABANDONED", 0.0), 4),
                    "physicalM3": round(totals.get("PHYSICALLY_UNAVAILABLE", 0.0), 4),
                    "constraintM3": round(totals.get("CONSTRAINT_EXCLUDED", 0.0), 4),
                    "count": len(cavs),
                }
            except Exception:
                out["cavity"] = None
        return out
    except Exception as exc:
        return {"valid": False, "violationCount": 1, "violations": [{"type": "VALIDATION_ERROR", "message": str(exc)}]}
