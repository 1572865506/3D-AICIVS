"""Thread-safe in-memory loading-job API and product adapter orchestration."""
import threading
import time
from collections import OrderedDict
from typing import Any, List, Optional, Tuple
from urllib.parse import parse_qs,urlparse

from backend.api.adapters import LayoutAdapter,RepairAdapter,SceneAdapter,SequenceAdapter
from backend.api.routes import (get_animation,get_camera,get_cargo,get_container,get_export,
                                get_highlight,get_layout,get_repair,get_scene,get_sequence,get_walls)
from backend.api.schemas import ResponseValidator
from backend.solver_v2.loading import LoadingSequencePlanner,SequenceRepairEngine


class LoadingJobStore:
    """有界 Job 存储：LRU（max_jobs）+ 空闲 TTL；淘汰时返回被清理的 job_id。

    注意：淘汰回调不能在 store 锁内调用 service 的 plan 锁（会形成 ABBA 死锁），
    因此所有 put/get/clear 都返回 evicted ids，由 LoadingAPIService 在锁外清理。
    """

    def __init__(self, max_jobs: int = 32, ttl_s: float = 3600.0, clock=None):
        self._records = OrderedDict()
        self._lock = threading.RLock()
        self._max_jobs = max(1, int(max_jobs))
        self._ttl_s = max(1.0, float(ttl_s))
        self._clock = clock or time.monotonic

    def put(self, job_id: str, result: Any) -> List[str]:
        with self._lock:
            now = self._clock()
            self._records[job_id] = {
                "result": result,
                "created_at": now,
                "last_access": now,
            }
            self._records.move_to_end(job_id)
            return self._evict_locked(now, protect=job_id)

    def get(self, job_id: str) -> Tuple[Optional[Any], List[str]]:
        with self._lock:
            now = self._clock()
            evicted = self._evict_locked(now, protect=None)
            entry = self._records.get(job_id)
            if entry is None:
                return None, evicted
            if now - float(entry["last_access"]) > self._ttl_s:
                self._records.pop(job_id, None)
                evicted.append(job_id)
                return None, evicted
            entry["last_access"] = now
            self._records.move_to_end(job_id)
            return entry["result"], evicted

    def clear(self) -> List[str]:
        with self._lock:
            ids = list(self._records.keys())
            self._records.clear()
            return ids

    def __len__(self):
        with self._lock:
            return len(self._records)

    def _evict_locked(self, now: float, protect: Optional[str]) -> List[str]:
        evicted: List[str] = []
        for job_id, entry in list(self._records.items()):
            if now - float(entry["last_access"]) > self._ttl_s:
                self._records.pop(job_id, None)
                evicted.append(job_id)
        while len(self._records) > self._max_jobs:
            oldest = next(iter(self._records))
            if protect is not None and oldest == protect:
                break
            self._records.popitem(last=False)
            evicted.append(oldest)
        return evicted


def _sku_diagnostics(solution, cargo):
    """把 per-SKU 尝试/拒绝/未装从 telemetry/placements 汇总到 API metrics。"""
    from collections import Counter
    placed = Counter(p.sku_id for p in solution.placements)
    required = {c.sku_id: c.quantity.required for c in cargo}
    telemetry = getattr(solution, "telemetry", None)
    return {
        "placed_by_sku": dict(placed),
        "unplaced_by_sku": {sid: max(0, required.get(sid, 0) - placed.get(sid, 0))
                            for sid in required},
        "attempts_by_sku": dict(getattr(telemetry, "attempts_by_sku", {}) or {}),
        "rejections_by_sku": {
            k: dict(v) for k, v in (getattr(telemetry, "rejections_by_sku", {}) or {}).items()
        },
    }


def _build_pallet_base_scene_objects(pallet_bases):
    """将托盘底座元数据转换为前端 Three.js 可直接渲染的 scene.objects 条目。"""
    objects = []
    for base in (pallet_bases or []):
        x = float(base.get("x", 0.0))
        y = float(base.get("y", 0.0))
        z = float(base.get("z", 0.0))
        dx = float(base.get("dx", 0.0))
        dy = float(base.get("dy", 0.0))
        dz = float(base.get("dz", 0.0))
        pid = str(base.get("pallet_id") or f"pallet_{len(objects) + 1}")
        objects.append({
            "uuid": f"pallet_base_{pid}",
            "type": "PALLET_BASE",
            "position": [round(x + dx / 2.0, 6), round(y + dy / 2.0, 6), round(z + dz / 2.0, 6)],
            "scale": [round(dx, 6), round(dy, 6), round(dz, 6)],
            "rotation": [0, 0, 0],
            "style": {"color": "#C49A6C", "opacity": 0.95},
            "metadata": {
                "isPalletBase": True,
                "pallet_id": pid,
                "pallet_code": str(base.get("pallet_code") or ""),
                "gross_weight_kg": base.get("gross_weight_kg"),
                "gross_height_m": base.get("gross_height_m"),
                "is_homogeneous": bool(base.get("is_homogeneous", True)),
                "rotated_90": bool(base.get("rotated_90", False)),
            },
        })
    return objects


def build_loading_result(job_id,container,cargo,placements,plan,repair_result=None,solver_metrics=None,recomposition=None,palletization=None):
    final_plan=repair_result.updated_loading_plan if repair_result and repair_result.repaired else plan
    repair_groups=repair_result.groups if repair_result and repair_result.repaired else []
    cargo_model=LayoutAdapter.cargo(placements,cargo,container,final_plan,repair_groups,recomposition)
    walls=LayoutAdapter.walls(placements,container)
    sequence=SequenceAdapter.sequence(final_plan,repair_groups)
    placement_map={p.placement_id:p for p in placements}
    scene_model=SceneAdapter.scene(cargo_model,container)
    metrics_dict={"placement_count":len(placements),"wall_count":len(walls),
                  "sequence_steps":len(sequence["steps"]),"sequence_feasible":final_plan.sequence_feasible,
                  **(solver_metrics or {})}
    if palletization and palletization.get("enabled"):
        metrics_dict["palletization"]=palletization
        scene_model["objects"].extend(
            _build_pallet_base_scene_objects(palletization.get("pallet_bases") or [])
        )
    result={"id":job_id,"container":LayoutAdapter.container(container),"cargo":cargo_model,
            "walls":walls,"sequence":sequence,"repair":RepairAdapter.adapt(repair_result),
            "scene":scene_model,
            "animation":SequenceAdapter.animation(final_plan,placement_map,container),
            "camera":SceneAdapter.camera(container),
            "metrics":metrics_dict,"version":"BLK007C"}
    ResponseValidator.validate_result(result)
    return result


def _default_provenance(solution):
    from backend.api.solver_dispatch import build_algorithm_provenance
    return build_algorithm_provenance(solution=solution, extra={"profile": "STRICT_A"})


class LoadingAPIService:
    def __init__(self,store=None):
        self.store=store or LoadingJobStore()
        # 多方案：job_id -> {container, cargo, entries:[{key,label,recommended,evaluation,solution,loading_result}]}
        # 按需构建备选的完整 LoadingResult（切换方案时才付序列化成本）。
        self._plans={}
        self._plan_lock=threading.RLock()
        # 渐进式 job：job_id -> {status,total,cursor,items,error,started_at}
        self._progress={}
        self._progress_lock=threading.RLock()

    def register_solver_output(self,job_id,solution,container,cargo,
                               plan_score=None,plans=None,recommended_plan=None,
                               plan_group_id=None,learning_suggestion=None,
                               store_result: bool = True,sequence_report=None,
                               algorithm_provenance=None,palletization=None,
                               delivery_gate=None):
        from backend.solver_v2.loading.planner import LoadingStep, LoadingPlan, LoadingDependencyGraph
        if sequence_report is None:
            # 物理可执行装载顺序（拓扑排序）：替换此前"按 placements 枚举下标"的假顺序
            from backend.solver_v2.loading.sequence_planner import compute_loading_order
            seq_report = compute_loading_order(solution.placements, container)
        else:
            seq_report = sequence_report
        by_id = {p.placement_id: p for p in solution.placements}
        ordered = [by_id[pid] for pid in seq_report["order"] if pid in by_id]
        solution_placements_ordered = ordered if ordered else list(solution.placements)
        steps = [
            LoadingStep(
                step_index=idx + 1,
                placement_ids=(p.placement_id,),
                action="LOAD",
                insertion_paths=[{"start_x": container.Lx, "accessible": True}],
                required_clearance={},
                blocking_check={},
                support_after_step={},
                stability_after_step={},
                wall_id="WALL_0",
                row_id="ROW_0",
                layer_id="LAYER_0",
                phase=str(p.context.value if hasattr(p.context, 'value') else p.context)
            )
            for idx, p in enumerate(solution_placements_ordered)
        ]
        plan = LoadingPlan(
            static_feasible=solution.validation_result.is_valid if solution.validation_result is not None else True,
            sequence_feasible=bool(seq_report["feasible"]),
            steps=steps,
            graph=LoadingDependencyGraph(nodes={p.placement_id: p for p in solution.placements}, edges=[]),
            groups=[],
            infeasible_reasons=[],
            debts=[],
            metrics={"sequence_signature": f"sig_{job_id}", "total_steps": len(steps)},
            repair_requests=[],
            runtime_sec=0.01
        )
        repair = None
        recomposition = (solution.telemetry.wall_plan_search_metrics or {}).get("cargo_recomposition")
        braking = (solution.telemetry.wall_plan_search_metrics or {}).get("braking_stability")
        if delivery_gate is None:
            from backend.solver_v2.validation.delivery_gate import evaluate_delivery
            delivery_gate = evaluate_delivery(solution, cargo, container, sequence_report=seq_report)
        result = build_loading_result(
            job_id, container, cargo, solution.placements, plan, repair,
            {"utilization_pct": solution.volume_utilization_pct, "total_weight_kg": solution.total_weight_kg,
             "loading_order_feasible": bool(seq_report["feasible"]),
             "loading_order_edges": seq_report["edge_count"],
             "blocked_in_naive_order": seq_report["blocked_in_naive_order"],
             "sequence_cycles": len(seq_report["cycles"]),
             "braking_stability": braking,
             "geometry_qa": solution.telemetry.geometry_qa,
             # 归一化空腔清单（box/volume_m3/dims/open/category），供前端叠加渲染
             "cavities": ((solution.telemetry.geometry_qa or {}).get("cavities") or {}).get("top") or [],
            "lns_metrics": solution.telemetry.lns_metrics,
            "plan_score": plan_score,
            "plans": plans or [],
            "recommended_plan": recommended_plan,
            "plan_group_id": plan_group_id or job_id,
            "learning_suggestion": learning_suggestion,
            "delivery_gate": delivery_gate,
            "sku_diagnostics": _sku_diagnostics(solution, cargo),
            "solver_profile": "STRICT_A",
            "algorithm_provenance": algorithm_provenance or _default_provenance(solution)},
            recomposition,
            palletization=palletization,
        )
        if store_result:
            evicted = self.store.put(job_id, result)
            self._drop_plans(evicted)
        return result

    def _drop_plans(self, job_ids: List[str]) -> None:
        if not job_ids:
            return
        with self._plan_lock:
            for job_id in job_ids:
                self._plans.pop(job_id, None)

    def clear(self) -> None:
        """清空 job 与备选方案缓存（测试/运维用）。"""
        evicted = self.store.clear()
        self._drop_plans(evicted)
        with self._plan_lock:
            self._plans.clear()

    def register_alternatives(self,job_id,entries,container,cargo):
        """登记同一货单的候选方案，供 GET /loading/{id}/plans/{idx} 按需构建。

        entries: [{key,label,recommended,evaluation,solution}]；solution 必须已带
        telemetry.geometry_qa（求解器产出时已计算），避免切换方案时重算几何。
        单方案（<=1 entry）不保留备选包，避免每个 job 都常驻一份完整 solution。
        """
        normalized = [{
            "key":e.get("key"),
            "label":e.get("label"),
            "recommended":bool(e.get("recommended")),
            "evaluation":e.get("evaluation"),
            "solution":e.get("solution"),
            "sequence_report":e.get("sequence_report"),
            "loading_result":None,
            "lock":threading.Lock(),
        } for e in (entries or [])]
        with self._plan_lock:
            if not normalized or (len(normalized) <= 1 and normalized[0]["recommended"]):
                self._plans.pop(job_id, None)
                return
            self._plans[job_id]={
                "container":container,
                "cargo":cargo,
                "entries":normalized,
            }

    def begin_progress(self, job_id: str, total: int = 0) -> None:
        with self._progress_lock:
            self._progress[job_id] = {
                "status": "RUNNING", "total": int(total or 0), "cursor": 0,
                "items": [], "error": "", "started_at": time.time(),
                "last_step": -1, "generation": 0,
            }
            # 有界：最多保留 64 个进度会话
            while len(self._progress) > 64:
                oldest = next(iter(self._progress))
                self._progress.pop(oldest, None)

    @staticmethod
    def _compact_progress_item(cand: Any, default_step: int = 0) -> dict:
        """兼容 dict 与 Placement 领域对象，压缩为渐进式推演前端帧。"""
        if isinstance(cand, dict):
            step = int(cand.get("step", cand.get("step_index", default_step)))
            sku = str(cand.get("sku_id") or cand.get("sku") or "")
            x = float(cand.get("x", 0.0))
            y = float(cand.get("y", 0.0))
            z = float(cand.get("z", 0.0))
            dx = float(cand.get("dx", 0.0))
            dy = float(cand.get("dy", 0.0))
            dz = float(cand.get("dz", 0.0))
            orientation = str(cand.get("orientation") or "")
            context = str(cand.get("context") or "")
        else:
            step = int(getattr(cand, "step_index", default_step) or default_step)
            sku = str(getattr(cand, "sku_id", "") or "")
            pos = getattr(cand, "position", None)
            ori = getattr(cand, "orientation", None)
            ctx = getattr(cand, "context", "")
            x = float(getattr(pos, "x", 0.0))
            y = float(getattr(pos, "y", 0.0))
            z = float(getattr(pos, "z", 0.0))
            dx = float(getattr(ori, "dx", 0.0))
            dy = float(getattr(ori, "dy", 0.0))
            dz = float(getattr(ori, "dz", 0.0))
            orientation = str(getattr(ori, "name", "") or "")
            context = str(getattr(ctx, "value", ctx) or "")
        return {
            "id": f"plc_{step}_{sku}",
            "sku": sku,
            "x": round(x, 4),
            "y": round(y, 4),
            "z": round(z, 4),
            "dx": round(dx, 4),
            "dy": round(dy, 4),
            "dz": round(dz, 4),
            "orientation": orientation,
            "context": context,
        }

    def apply_progress_event(self, job_id: str, event: dict) -> None:
        """commit-aware 快照：reset 清空，snapshot 覆盖当前试算。"""
        with self._progress_lock:
            rec = self._progress.get(job_id)
            if rec is None:
                return
            typ = str(event.get("type") or "")
            if typ == "reset":
                rec["items"] = []
                rec["cursor"] = 0
                rec["generation"] = rec.get("generation", 0) + 1
                rec["status"] = "RUNNING"
                rec["trial"] = int(event.get("trial", 0))
                return
            if typ != "snapshot":
                return
            placements = event.get("placements") or []
            rec["items"] = [self._compact_progress_item(p) for p in placements]
            rec["cursor"] = len(rec["items"])
            rec["placed"] = len(rec["items"])
            rec["status"] = "RUNNING"
            rec["trial"] = int(event.get("trial", 0))

    def push_progress(self, job_id: str, cand: Any) -> None:
        with self._progress_lock:
            rec = self._progress.get(job_id)
            if rec is None or rec["status"] != "RUNNING":
                return
            item = self._compact_progress_item(cand, default_step=len(rec["items"]))
            step = int(cand.get("step", len(rec["items"]))) if isinstance(cand, dict) else int(getattr(cand, "step_index", len(rec["items"])) or len(rec["items"]))
            # 内部重试/新 trial 会重置 step；清空上一轮，避免把已丢弃 placement 叠加进进度。
            if step < rec.get("last_step", -1):
                rec["items"] = []
                rec["cursor"] = 0
                rec["generation"] = rec.get("generation", 0) + 1
            rec["last_step"] = max(step, rec.get("last_step", -1))
            rec["items"].append(item)
            rec["cursor"] = len(rec["items"])

    def finish_progress(self, job_id: str, error: str = "") -> None:
        with self._progress_lock:
            rec = self._progress.get(job_id)
            if rec is None:
                return
            rec["status"] = "FAILED" if error else "COMPLETE"
            rec["error"] = str(error or "")

    def get_progress(self, job_id: str, cursor: int = 0) -> dict:
        with self._progress_lock:
            rec = self._progress.get(job_id)
            if rec is None:
                return {"status": "NOT_FOUND", "cursor": 0, "total": 0, "items": [], "error": ""}
            return {
                "status": rec["status"],
                "cursor": rec["cursor"],
                "total": rec["total"],
                "placed": len(rec["items"]),
                "generation": rec.get("generation", 0),
                "trial": rec.get("trial", 0),
                # 快照模式：始终返回当前完整快照，前端按 generation 覆盖。
                "items": list(rec["items"]),
                "error": rec["error"],
            }

    def drop_progress(self, job_id: str) -> None:
        with self._progress_lock:
            self._progress.pop(job_id, None)

    def _handle_plans(self,job_id,record,rest):
        """GET /loading/{job}/plans 与 /loading/{job}/plans/{idx}。"""
        with self._plan_lock:
            bundle=self._plans.get(job_id)
        if bundle is None:
            return 404,{"error":"LOADING_PLANS_NOT_FOUND","id":job_id,"version":"BLK007C"}
        entries=bundle["entries"]
        if not rest:
            return 200,{"id":job_id,"plans":[{
                "key":e["key"],"label":e["label"],"recommended":e["recommended"],
                "score":(e.get("evaluation") or {}).get("score"),
                "grade":(e.get("evaluation") or {}).get("grade"),
                "metrics":(e.get("evaluation") or {}).get("metrics"),
                "deductions":(e.get("evaluation") or {}).get("deductions") or [],
            } for e in entries]}
        try:
            idx=int(rest[0])
        except (TypeError,ValueError):
            return 400,{"error":"INVALID_PLAN_INDEX","id":job_id,"version":"BLK007C"}
        if idx<0 or idx>=len(entries):
            return 404,{"error":"PLAN_NOT_FOUND","id":job_id,"index":idx,"version":"BLK007C"}
        entry=entries[idx]
        # 推荐方案与主记录是同一份结果，直接复用，切换回推荐方案不重算。
        if entry["recommended"]:
            return 200,record
        if entry["loading_result"] is not None:
            return 200,entry["loading_result"]
        lock=entry.get("lock") or threading.Lock()
        with lock:
            # 双检：并发请求只构建一次
            if entry["loading_result"] is None:
                evaluation=entry.get("evaluation") or {}
                public={k:v for k,v in evaluation.items() if k!="qa"}
                try:
                    entry["loading_result"]=self.register_solver_output(
                        f"{job_id}__plan_{idx}", entry["solution"],
                        bundle["container"], bundle["cargo"],
                        plan_score=public,
                        plans=(record.get("metrics") or {}).get("plans") or [],
                        recommended_plan=(record.get("metrics") or {}).get("recommended_plan"),
                        plan_group_id=job_id,
                        learning_suggestion=(record.get("metrics") or {}).get("learning_suggestion"),
                        store_result=False,
                        sequence_report=entry.get("sequence_report"),
                    )
                except Exception as exc:
                    return 500,{"error":"PLAN_BUILD_FAILED","id":job_id,
                                "index":idx,"detail":str(exc),"version":"BLK007C"}
        return 200,entry["loading_result"]

    def put_result(self,result):
        ResponseValidator.validate_result(result)
        evicted=self.store.put(result["id"],result)
        self._drop_plans(evicted)

    def dispatch(self,path):
        parsed=urlparse(path);parts=[p for p in parsed.path.split("/") if p]
        if len(parts)<4 or parts[:3] != ["api","v1","loading"]:
            return None
        job_id=parts[3];record,evicted=self.store.get(job_id)
        self._drop_plans(evicted)
        if record is None:return 404,{"error":"LOADING_JOB_NOT_FOUND","id":job_id,"version":"BLK007C"}
        if len(parts)==4:return 200,record
        endpoint=parts[4]
        if endpoint=="plans":return self._handle_plans(job_id,record,parts[5:])
        routes={"layout":get_layout,"container":get_container,"cargo":get_cargo,"walls":get_walls,
                "sequence":get_sequence,"repair":get_repair,"scene":get_scene,"animation":get_animation,
                "camera":get_camera,"export":get_export}
        if endpoint=="highlight":
            query=parse_qs(parsed.query);kind=(query.get("type") or ["object"])[0];value=(query.get("id") or [""])[0]
            return 200,get_highlight(record,kind,value)
        handler=routes.get(endpoint)
        if handler is None:return 404,{"error":"LOADING_ENDPOINT_NOT_FOUND","endpoint":endpoint,"version":"BLK007C"}
        return 200,handler(record)


DEFAULT_LOADING_API=LoadingAPIService()
