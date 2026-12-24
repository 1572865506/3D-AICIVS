"""
运营后台「算法进化舱」HTTP 路由处理器（/api/v1/admin/rsi/*）。

用途：
- GET  /api/v1/admin/rsi/dashboard      聚合进化趋势曲线、6大特种兵战力格、家谱、错题本与快照
- GET  /api/v1/admin/rsi/live           训练工作台实时遥测（当前阶段/进度/训练 epoch/最近晋升）
- GET  /api/v1/admin/rsi/perf           练功房实时性能（CPU/内存/GPU/磁盘 + RSI 运行态）
- GET  /api/v1/admin/rsi/north_star     北极星报告紧凑看板（最新报告 + 历史列表 + 裁决）
- GET  /api/v1/admin/rsi/tests          练功房测试驱动器实时状态 + 历史运行列表
- POST /api/v1/admin/rsi/tests/run      异步启动一轮练功房测试（smoke/standard/full）
- POST /api/v1/admin/rsi/tests/stop     停止当前测试
- GET  /api/v1/admin/rsi/tests/<id>     单次运行详情（阶段明细 + 控制台尾部）
- GET  /api/v1/admin/rsi/tests/<id>/report.html 自包含 HTML 报告
- POST /api/v1/admin/rsi/jobs           在后台守护线程异步触发调优/对抗出题/API进化/蒸馏任务
- POST /api/v1/admin/rsi/jobs/<id>/cancel 中止运行中的进化任务
- POST /api/v1/admin/rsi/rollback       1 秒原子回滚至任意历史快照并写后台审计日志

输入/输出：
- 输入：AdminStore、当前管理员信息 admin、HTTP 方法与子路径 tail
- 输出：通过 handler._send_json 返回标准 JSON 响应，返回 True 表示已消费路由

被谁调用：
- backend/api/admin_api.py（handle_admin_request 鉴权后分发）
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from backend.saas.admin_store import AdminStore
from backend.solver_v2.rsi import (
    NICHES,
    NICHE_INFO,
    CodeEvolver,
    HyperParamTuner,
    MAPElitesArchive,
    OperatorRegistry,
    RSILedger,
    ValueDistiller,
    mine_adversarial_cases,
)
from backend.solver_v2.rsi.llm_provider import LLMMutatorProvider
from backend.solver_v2.rsi.daemon_live import read_live, read_train_progress
from backend.solver_v2.rsi.health import build_health_report
from backend.solver_v2.rsi.virtual_pool import catalog as virtual_order_catalog
from backend.solver_v2.rsi.lab_mirror import start_if_needed as start_lab_mirror
from backend.solver_v2.rsi.lab_mirror import status as lab_mirror_status
from backend.solver_v2.rsi.north_star_report import build_north_star_view, load_latest_north_star_report
from backend.solver_v2.rsi.perf_probe import get_collector
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR
from backend.solver_v2.rsi.routing import check_snapshot_assets
from backend.solver_v2.rsi.test_runner import get_manager

_JOB_LOCK = threading.Lock()
_ACTIVE_JOB: Dict[str, Any] = {"job_id": None, "cancel_event": None}


def _make_rsi_ctx(data_dir=None):
    ledger = RSILedger(None if data_dir is None else data_dir / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=data_dir)
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    return archive, registry, ledger


def build_rsi_dashboard(data_dir=None) -> Dict[str, Any]:
    """聚合运营后台「算法进化舱」全部可视化数据。"""
    start_lab_mirror()  # 首个请求时惰性启动练功房数据镜像线程
    # 展示用数据源：优先练功房镜像（RSI_LAB_DATA_DIR），再退回本机
    base = Path(data_dir) if data_dir is not None else Path(
        os.environ.get("RSI_LAB_DATA_DIR") or os.environ.get("RSI_DATA_DIR") or DEFAULT_RSI_DATA_DIR)
    archive, _, ledger = _make_rsi_ctx(data_dir=base)
    state = archive.get_active_state()
    raw_elites = state.get("elites") or {}
    elites_list: List[Dict[str, Any]] = []
    valid_utils: List[float] = []
    valid_gaps: List[float] = []
    for n in NICHES:
        info = NICHE_INFO[n]
        rec = raw_elites.get(n) or {}
        g = rec.get("genome") or {}
        fit = rec.get("fitness") or {}
        ops = g.get("operators") or {}
        leg = rec.get("legacy_baseline_util")
        has_fit = bool(fit.get("case_count", 0) > 0)
        util_val = float(fit.get("avg_utilization_pct", 0.0)) if has_fit else None
        gap_val = float(fit.get("avg_gap_to_ub_pct", 0.0)) if has_fit else None
        if util_val is not None:
            valid_utils.append(util_val)
            valid_gaps.append(gap_val or 0.0)
        elites_list.append({
            "niche": n,
            "label_zh": info["label_zh"],
            "desc_zh": info["desc_zh"],
            "genome_id": g.get("genome_id") or "-",
            "generation": int(g.get("generation", 0)),
            "scorer_op_id": ops.get("scorer_op_id") or "seed_scorer_v1",
            "block_op_id": ops.get("block_op_id") or "seed_blocks_v1",
            "lns_op_id": ops.get("lns_op_id") or "seed_lns_v1",
            "value_pruner_id": ops.get("value_pruner_id"),
            "policy_id": ops.get("policy_id"),
            "avg_utilization_pct": round(util_val, 2) if util_val is not None else None,
            "avg_gap_to_ub_pct": round(gap_val, 2) if gap_val is not None else None,
            "avg_rigid_pct": round(float(fit.get("avg_rigid_fulfillment_pct", 100.0)), 2) if has_fit else None,
            "legacy_baseline_util": round(float(leg), 2) if leg is not None else None,
            "delta_vs_legacy": round(util_val - float(leg), 2) if (util_val is not None and leg is not None) else None,
            "updated_at": rec.get("updated_at") or state.get("updated_at"),
        })

    jobs = ledger.list_jobs(limit=5)
    running_job = next((j for j in jobs if j.get("status") == "running"), None)
    curve = ledger.get_evolution_curve()
    generations = ledger.list_generations(limit=60)
    snapshots = ledger.list_snapshots(limit=15)
    for snap in snapshots:
        snap.update(check_snapshot_assets(archive.data_dir, str(snap.get("snapshot_id") or "")))
    hard_cases = ledger.list_hard_cases(limit=12)
    for hc in hard_cases:
        hc.pop("case_data", None)

    test_mgr = get_manager()  # 测试驱动器的报告仍在本机 data/rsi，不受镜像影响
    models: List[Dict[str, Any]] = []
    models_dir = (archive.data_dir / "models") if hasattr(archive, "data_dir") else None
    if models_dir and models_dir.exists():
        for meta_path in sorted(models_dir.glob("*.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if str(meta.get("model_type")) in ("pv_net_v3", "pv_net_v4"):
                models.append({
                    "model_id": meta.get("model_id"),
                    "model_type": meta.get("model_type"),
                    "npz_sha256": str(meta.get("npz_sha256") or "")[:12],
                    "state_dim": meta.get("state_dim"),
                    "action_dim": meta.get("action_dim"),
                    "created_at": meta.get("created_at"),
                })
    board = None
    try:
        board_path = base / "reports" / "champion_board.json"
        if board_path.exists():
            board = json.loads(board_path.read_text(encoding="utf-8"))
    except Exception:
        board = None
    live_now = read_live(base)
    train_now = read_train_progress(base)
    try:
        orders = virtual_order_catalog(base)
    except Exception as exc:  # noqa: BLE001 - 考题目录失败不得影响看板主体
        orders = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    recent_promotions = [g for g in ledger.list_generations(limit=40) if g.get("promoted")][:8]
    try:
        health = build_health_report(ledger, base)
    except Exception as exc:  # noqa: BLE001 - 巡检失败不得影响看板主体
        health = {"status": "warn", "alerts": [{"code": "HEALTH_ERROR", "level": "warn",
                                                "message": f"{type(exc).__name__}: {exc}"}],
                  "phases": {}, "heartbeat": {"available": False}}
    return {
        "mirror": lab_mirror_status(),
        "health": health,
        "virtual_orders": orders,
        "live": live_now,
        "champion_board": board,
        "train": train_now,
        "recent_promotions": recent_promotions,
        "policy_models": models,
        "tests": {"active": test_mgr.status(), "runs": test_mgr.list_runs(8)},
        "active_snapshot_id": state.get("active_snapshot_id"),
        "generation_num": int(state.get("generation_num", 0)),
        "avg_utilization_pct": round(sum(valid_utils) / len(valid_utils), 2) if valid_utils else 0.0,
        "avg_gap_to_ub_pct": round(sum(valid_gaps) / len(valid_gaps), 2) if valid_gaps else 0.0,
        "llm_status": LLMMutatorProvider().status_summary(),
        "running_job": running_job,
        "recent_jobs": jobs,
        "curve": curve,
        "elites": elites_list,
        "generations": generations,
        "snapshots": snapshots,
        "hard_cases": hard_cases,
        "failure_modes": ledger.count_failure_modes(),
    }


def _start_rsi_background_job(
    job_type: str,
    niche: str,
    iters: int,
    *,
    data_dir=None,
) -> Dict[str, Any]:
    if job_type not in ("tune", "mine", "evolve_code", "distill"):
        raise ValueError("INVALID_INPUT")
    if job_type == "evolve_code" and not LLMMutatorProvider().is_configured():
        raise ValueError("LLM_API_KEY_NOT_CONFIGURED")

    with _JOB_LOCK:
        if _ACTIVE_JOB["job_id"] is not None:
            raise ValueError("JOB_ALREADY_RUNNING")
        job_id = f"rsijob_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        cancel_ev = threading.Event()
        _ACTIVE_JOB["job_id"] = job_id
        _ACTIVE_JOB["cancel_event"] = cancel_ev

    archive, registry, ledger = _make_rsi_ctx(data_dir=data_dir)
    ledger.create_job(job_id, job_type, f"任务已启动: {job_type} ({niche})")

    def _run():
        try:
            def _progress(pct: float, msg: str):
                ledger.update_job(job_id, progress_pct=round(float(pct), 1), message=msg)

            if job_type == "mine":
                res = mine_adversarial_cases(archive, registry, ledger, count=max(4, min(24, iters * 2)), progress_cb=_progress)
            elif job_type == "tune":
                tuner = HyperParamTuner(archive, registry, ledger)
                if niche == "all" or niche not in NICHES:
                    res = tuner.tune_all(iterations_per_niche=max(1, min(8, iters)), max_steps=9000, progress_cb=_progress, cancel_check=cancel_ev.is_set)
                else:
                    res = tuner.tune_niche(niche, iterations=max(1, min(12, iters)), max_steps=10000, progress_cb=_progress, cancel_check=cancel_ev.is_set)
            elif job_type == "distill":
                distiller = ValueDistiller(archive, registry, ledger, data_dir=archive.data_dir)
                res = distiller.run_distillation_cycle(cases_per_niche=1, progress_cb=_progress)
            else:
                evolver = CodeEvolver(archive, registry, ledger)
                tgt = niche if niche in NICHES else "door_thin_seal"
                res = evolver.evolve_with_api(tgt, "scorer", rounds=max(1, min(5, iters)), max_steps=10000, progress_cb=_progress, cancel_check=cancel_ev.is_set)

            final_status = "cancelled" if cancel_ev.is_set() else "completed"
            ledger.update_job(
                job_id,
                status=final_status,
                progress_pct=100.0,
                message="任务已取消" if final_status == "cancelled" else "任务已完成",
                result=res,
            )
        except Exception as exc:
            ledger.update_job(job_id, status="failed", message=f"任务失败: {exc}")
        finally:
            with _JOB_LOCK:
                if _ACTIVE_JOB["job_id"] == job_id:
                    _ACTIVE_JOB["job_id"] = None
                    _ACTIVE_JOB["cancel_event"] = None

    t = threading.Thread(target=_run, name=f"rsi-{job_id}", daemon=True)
    t.start()
    return {"job_id": job_id, "job_type": job_type, "status": "running"}


def handle_rsi_admin(
    handler,
    method: str,
    tail: List[str],
    query: Dict[str, Any],
    store: AdminStore,
    admin: Dict[str, Any],
    locale: str,
    *,
    data_dir=None,
) -> bool:
    """分发 /api/v1/admin/rsi/* 路由请求。"""
    if method == "GET" and tail == ["dashboard"]:
        handler._send_json(200, {"success": True, **build_rsi_dashboard(data_dir=data_dir)})
        return True

    if method == "GET" and tail == ["north_star"]:
        handler._send_json(200, {"success": True, **build_north_star_view(data_dir=data_dir)})
        return True

    if method == "GET" and tail == ["north_star", "latest"]:
        latest, payload = load_latest_north_star_report(data_dir=data_dir)
        if latest is None:
            handler._send_json(200, {"success": True, "report": None, "message": "暂无北极星报告"})
            return True
        if payload is None:
            handler._send_json(200, {"success": True, "report": None, "message": "报告解析失败"})
            return True
        handler._send_json(200, {"success": True, "report": payload, "path": str(latest)})
        return True

    if method == "POST" and tail == ["jobs"]:
        try:
            body = handler._read_json_body()
        except Exception:
            raise ValueError("INVALID_INPUT")
        job_type = str((body or {}).get("job_type") or "").strip()
        niche = str((body or {}).get("niche") or "all").strip()
        iters = int((body or {}).get("iters") or 3)
        try:
            job = _start_rsi_background_job(job_type, niche, iters, data_dir=data_dir)
        except ValueError as exc:
            code = str(exc)
            if code == "JOB_ALREADY_RUNNING":
                handler._saas_error(409, code, locale)
                return True
            if code == "LLM_API_KEY_NOT_CONFIGURED":
                handler._send_json(400, {
                    "success": False,
                    "code": code,
                    "error": "未配置 RSI_LLM_API_KEY 环境变量，请配置 API Key 后再从网页启动代码进化（或直接通过 Carbon CLI 进化）。",
                })
                return True
            raise
        store.record_admin_action(admin["id"], f"rsi_start_{job_type}", "rsi_job", job["job_id"], {"niche": niche, "iters": iters})
        handler._send_json(202, {"success": True, "job": job})
        return True

    if method == "POST" and len(tail) == 3 and tail[0] == "jobs" and tail[2] == "cancel":
        job_id = tail[1]
        with _JOB_LOCK:
            if _ACTIVE_JOB["job_id"] == job_id and _ACTIVE_JOB["cancel_event"] is not None:
                _ACTIVE_JOB["cancel_event"].set()
        handler._send_json(200, {"success": True, "job_id": job_id, "cancelling": True})
        return True

    # ---------------- 训练工作台实时遥测 ----------------
    if method == "GET" and tail == ["live"]:
        base = Path(data_dir) if data_dir is not None else Path(
            os.environ.get("RSI_LAB_DATA_DIR") or os.environ.get("RSI_DATA_DIR") or DEFAULT_RSI_DATA_DIR)
        live = read_live(base)
        train = read_train_progress(base)
        try:
            _, _, ledger = _make_rsi_ctx(data_dir=base)
            gens = ledger.list_generations(limit=40)
            promotions = [g for g in gens if g.get("promoted")][:8]
            generation_num = 0
        except Exception:
            promotions, generation_num = [], 0
        try:
            archive, _, _ = _make_rsi_ctx(data_dir=base)
            generation_num = int(archive.get_active_state().get("generation_num", 0))
        except Exception:
            pass
        handler._send_json(200, {"success": True, "live": live, "train": train,
                                 "recent_promotions": promotions,
                                 "champion_board": (lambda: None)(),
                                 "mirror": lab_mirror_status(),
                                 "generation_num": generation_num})
        return True

    # ---------------- 考题目录（虚拟货单池） ----------------
    if method == "GET" and tail == ["orders"]:
        base = Path(data_dir) if data_dir is not None else Path(
            os.environ.get("RSI_LAB_DATA_DIR") or os.environ.get("RSI_DATA_DIR") or DEFAULT_RSI_DATA_DIR)
        handler._send_json(200, {"success": True, "orders": virtual_order_catalog(base)})
        return True

    # ---------------- 练功房实时性能 ----------------
    if method == "GET" and tail == ["health"]:
        base = Path(data_dir) if data_dir is not None else Path(
            os.environ.get("RSI_LAB_DATA_DIR") or os.environ.get("RSI_DATA_DIR") or DEFAULT_RSI_DATA_DIR)
        _, _, ledger = _make_rsi_ctx(data_dir=base)
        handler._send_json(200, {"success": True, "health": build_health_report(ledger, base)})
        return True

    if method == "GET" and tail == ["perf"]:
        handler._send_json(200, {"success": True, "perf": get_collector().collect()})
        return True

    # ---------------- 练功房测试驱动器 ----------------
    if method == "GET" and tail == ["tests"]:
        mgr = get_manager(data_dir)
        handler._send_json(200, {"success": True, "active": mgr.status(), "runs": mgr.list_runs(10)})
        return True

    if method == "POST" and tail == ["tests", "run"]:
        try:
            body = handler._read_json_body() or {}
        except Exception:
            raise ValueError("INVALID_INPUT")
        profile = str(body.get("profile") or "smoke")
        if profile not in ("smoke", "standard", "full"):
            raise ValueError("INVALID_INPUT")
        try:
            started = get_manager(data_dir).start(
                profile,
                skip=str(body.get("skip") or ""),
                max_steps=body.get("max_steps"),
                niche=body.get("niche") or None,
            )
        except RuntimeError as exc:
            if str(exc) == "JOB_ALREADY_RUNNING":
                handler._send_json(409, {"success": False, "code": "TEST_ALREADY_RUNNING",
                                         "error": "已有测试在运行，请先停止或等待结束。"})
                return True
            raise
        store.record_admin_action(admin["id"], "rsi_test_start", "rsi_test", started["run_id"],
                                  {"profile": profile})
        handler._send_json(202, {"success": True, "test": started})
        return True

    if method == "POST" and tail == ["tests", "stop"]:
        stopped = get_manager(data_dir).stop()
        handler._send_json(200, {"success": True, "stop": stopped})
        return True

    if method == "GET" and len(tail) == 3 and tail[0] == "tests" and tail[2] == "report.html":
        path = get_manager(data_dir).report_path(tail[1])
        if path is None:
            handler._send_json(404, {"success": False, "code": "TEST_REPORT_NOT_FOUND"})
            return True
        handler._send_bytes(200, path.read_bytes(), "text/html; charset=utf-8")
        return True

    if method == "GET" and len(tail) == 2 and tail[0] == "tests":
        try:
            detail = get_manager(data_dir).get_run(tail[1])
        except FileNotFoundError:
            handler._send_json(404, {"success": False, "code": "TEST_RUN_NOT_FOUND"})
            return True
        handler._send_json(200, {"success": True, "run": detail})
        return True

    if method == "POST" and tail == ["rollback"]:
        try:
            body = handler._read_json_body()
        except Exception:
            raise ValueError("INVALID_INPUT")
        snap_id = str((body or {}).get("snapshot_id") or "").strip()
        if not snap_id:
            raise ValueError("INVALID_INPUT")
        archive, _, _ = _make_rsi_ctx(data_dir=data_dir)
        try:
            res = archive.rollback(snap_id)
        except FileNotFoundError as exc:
            handler._send_json(404, {"success": False, "code": "SNAPSHOT_NOT_FOUND", "error": str(exc)})
            return True
        store.record_admin_action(admin["id"], "rsi_rollback", "rsi_snapshot", snap_id, res)
        handler._send_json(200, {"success": True, "rollback": res})
        return True

    return False
