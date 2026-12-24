"""
RSI 进化健康巡检（Health Watchdog）。

用途：
- 回答"训练是不是还在真的进化"这个问题，把「静默失效」变成可告警的信号。
- 背景：2026-12-12 曾出现沙盒子进程报错，导致 GP 代码进化连续 6 小时 100% 无效，
  但守护进程、账本写入、看板刷新全部正常，没有任何地方报错——只能靠人工发现。
- 本模块把「基础设施失败」与「搜索正常收敛（零晋升）」区分开：前者必须立刻告警，
  后者是搜索饱和，属于正常现象，不应刷屏。

输入/输出：
- 输入：RSILedger、可选 data_dir（用于读守护心跳 live.json）、可选 now
- 输出：`{"status": "ok|warn|critical", "alerts": [...], "phases": {...}}`

被谁调用：
- backend/api/rsi_admin_api.py（admin /rsi/dashboard、/rsi/health）
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

# 参与健康巡检的进化阶段（rebaseline 是基线重测，不算进化路径）
TRACKED_PHASES = ("code", "distill", "tune_cmaes", "tune")

# 账本里的 mutation_type 与守护周期报告里的阶段键不是一一对应，必须显式映射，
# 否则激活检查永远取不到值、误报"一次都没运行"
PHASE_TO_CYCLE_KEY = {
    "code": "gp",
    "distill": "selfplay_train_gate",
    "tune_cmaes": "cmaes",
    "tune": "tune",
}

# 判定为「基础设施故障」的拒绝原因前缀：这些不是"搜索没找到更好的解"，
# 而是"这条进化路径根本没跑起来"，必须当成故障处理。
INFRA_ERROR_PREFIXES = (
    "SANDBOX_", "SANDBOX_TIMEOUT", "WORKER_ERROR", "POOL_ERROR",
    "TIMEOUT", "NO_OUTPUT", "MISSING",
)

PHASE_DEAD_STREAK = int(os.environ.get("RSI_HEALTH_DEAD_STREAK") or 5)
PHASE_SILENT_HOURS = float(os.environ.get("RSI_HEALTH_SILENT_HOURS") or 3.0)
HEARTBEAT_STALE_MIN = float(os.environ.get("RSI_HEALTH_HEARTBEAT_MIN") or 15.0)
NO_PROMOTION_WINDOW = int(os.environ.get("RSI_HEALTH_PROMO_WINDOW") or 40)
# 连续多少代 GP 候选全无效就判定代码进化已失效（2 代即确认，无需等账本积累）
GP_INVALID_STREAK = int(os.environ.get("RSI_HEALTH_GP_INVALID_STREAK") or 2)
LOOKBACK_ROWS = 400


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(raw: Any) -> Optional[datetime]:
    """把账本里的 ISO8601（形如 2026-12-11T21:08:34Z）解析成 aware datetime。"""
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_infra_failure(reject_reason: Any) -> bool:
    """判断一条未晋升记录是否属于「基础设施故障」而非「搜索无进展」。

    空字符串代表晋升成功，不算故障。
    """
    text = str(reject_reason or "").strip()
    if not text:
        return False
    return any(text.startswith(prefix) for prefix in INFRA_ERROR_PREFIXES)


def _phase_report(rows: List[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    """单个进化阶段的健康画像（rows 已按时间倒序）。"""
    attempts = len(rows)
    promotions = sum(1 for r in rows if r.get("promoted"))
    infra = [r for r in rows if not r.get("promoted") and is_infra_failure(r.get("reject_reason"))]

    # 连续基础设施失败次数（从最新一条往前数，遇到成功或有意义的否决就停）
    dead_streak = 0
    for r in rows:
        if r.get("promoted"):
            break
        if not is_infra_failure(r.get("reject_reason")):
            break
        dead_streak += 1

    last_seen = _parse_ts(rows[0].get("created_at")) if rows else None
    silent_hours = round((now - last_seen).total_seconds() / 3600.0, 2) if last_seen else None
    return {
        "attempts": attempts,
        "promotions": promotions,
        "infra_failures": len(infra),
        "infra_fail_streak": dead_streak,
        "last_seen_at": rows[0].get("created_at") if rows else None,
        "silent_hours": silent_hours,
    }


def _gp_artifact_report(data_dir: Optional[Path], limit: int = 6) -> Dict[str, Any]:
    """读最近 N 个 GP 产物，判断代码进化是否"每次都在跑但结果全无效"。

    为什么需要它：GP 候选全灭时 `gp_evolver` 不会调用 `evaluate_and_submit`，
    因此**账本里一条记录都不会留**（2026-12-12 的事故就是这样静默了 6 小时）。
    产物文件每代都写，`invalid_ratio` 是唯一能直接看到"全灭"的地方。
    """
    result: Dict[str, Any] = {"available": False, "samples": [], "all_invalid_streak": 0}
    if data_dir is None:
        return result
    gp_dir = Path(data_dir) / "gp"
    if not gp_dir.exists():
        return result
    try:
        files = sorted(gp_dir.glob("gp_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    except Exception:
        return result
    if not files:
        return result
    result["available"] = True
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        history = data.get("history") or []
        last = history[-1] if history else {}
        ratio = last.get("invalid_ratio")
        result["samples"].append({
            "name": path.name,
            "invalid_ratio": ratio,
            "best_score": data.get("best_score"),
            "mtime": path.stat().st_mtime,
        })
    streak = 0
    for sample in result["samples"]:
        ratio = sample.get("invalid_ratio")
        if ratio is not None and float(ratio) >= 1.0:
            streak += 1
        else:
            break
    result["all_invalid_streak"] = streak
    return result


def _activation_report(data_dir: Optional[Path], now: datetime, cycles: int = 40) -> Dict[str, Any]:
    """从守护进程的逐周期报告判断「每个阶段是否真的跑过」。

    为什么不能只看账本：`code` 只在提交晋升时记账，长期零提交是正常现象；
    冷却跳过也是合规策略。用账本行数当"是否在跑"会刷出大量假告警
    （2026-12-13 就误报了 code/distill/tune_cmaes 三个阶段）。
    """
    if data_dir is None:
        return {"available": False}
    path = Path(data_dir) / "daemon" / "state.json"
    if not path.exists():
        return {"available": False}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"available": False}
    rows = list(state.get("cycles") or [])[-max(1, cycles):]
    if not rows:
        return {"available": False}

    out: Dict[str, Dict[str, Any]] = {}
    for phase in TRACKED_PHASES:
        key = PHASE_TO_CYCLE_KEY.get(phase, phase)
        ran = 0
        last_ts: Optional[str] = None
        for row in rows:
            seconds = float((row.get("phase_s") or {}).get(key) or 0.0)
            if seconds > 0.5:
                ran += 1
                last_ts = str(row.get("finished_at") or row.get("created_at") or last_ts or "")
        silent_h = None
        if last_ts:
            parsed = _parse_ts(last_ts)
            if parsed is not None:
                silent_h = round((now - parsed).total_seconds() / 3600.0, 2)
        out[phase] = {
            "cycles": len(rows),
            "ran": ran,
            "skip_ratio": round(1.0 - ran / len(rows), 3),
            "last_run_at": last_ts or None,
            "silent_hours": silent_h,
        }
    return {"available": True, "cycles": len(rows), "phases": out}


def _heartbeat_report(data_dir: Optional[Path], now: datetime) -> Dict[str, Any]:
    """守护心跳新鲜度：练功房整体是否还在跑。"""
    if data_dir is None:
        return {"available": False}
    path = Path(data_dir) / "daemon" / "live.json"
    if not path.exists():
        return {"available": False}
    try:
        live = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"available": False}
    updated = _parse_ts(live.get("updated_at"))
    age_min = round((now - updated).total_seconds() / 60.0, 2) if updated else None
    return {
        "available": True,
        "status": live.get("status"),
        "phase": live.get("phase"),
        "cycle": live.get("cycle"),
        "niche": live.get("niche"),
        "updated_at": live.get("updated_at"),
        "age_minutes": age_min,
    }


def build_health_report(
    ledger: Any,
    data_dir: Optional[Path] = None,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """汇总所有健康检查，返回可直接渲染的告警列表。

    status 取值：
    - `critical`：有阶段 100% 无效，或守护心跳停止 —— 训练在空转，必须人工介入；
    - `warn`：有阶段长时间没跑，或长期零晋升 —— 值得看一眼但不一定坏了；
    - `ok`：一切正常。
    """
    moment = now or _now_utc()
    alerts: List[Dict[str, Any]] = []

    try:
        rows = ledger.list_generations(limit=LOOKBACK_ROWS)
    except Exception as exc:  # noqa: BLE001 - 巡检自身绝不能把接口打挂
        return {"status": "warn", "alerts": [{
            "code": "LEDGER_UNREADABLE", "level": "warn",
            "message": f"读取进化账本失败：{type(exc).__name__}: {exc}",
        }], "phases": {}, "heartbeat": {"available": False}, "generated_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ")}

    activation = _activation_report(data_dir, moment)
    phases: Dict[str, Dict[str, Any]] = {}
    for phase in TRACKED_PHASES:
        phase_rows = [r for r in rows if str(r.get("mutation_type")) == phase]
        if not phase_rows:
            phases[phase] = {"attempts": 0, "promotions": 0, "infra_failures": 0,
                             "infra_fail_streak": 0, "last_seen_at": None, "silent_hours": None}
            continue
        rep = _phase_report(phase_rows, moment)
        phases[phase] = rep

        # 检查 1：连续基础设施失败 —— 这条路径已经彻底跑不起来
        if rep["infra_fail_streak"] >= PHASE_DEAD_STREAK:
            alerts.append({
                "code": "PHASE_DEAD", "level": "critical", "phase": phase,
                "message": (f"「{phase}」连续 {rep['infra_fail_streak']} 次全部是基础设施错误"
                            f"（最近一次：{phase_rows[0].get('reject_reason')}），这条进化路径已经失效"),
            })
        # 检查 2：阶段长时间**没有真正运行**（用守护逐周期报告，不看账本行数）
        act = (activation.get("phases") or {}).get(phase) or {}
        if act.get("ran") == 0 and activation.get("available"):
            alerts.append({
                "code": "PHASE_NOT_RUNNING", "level": "warn", "phase": phase,
                "message": (f"「{phase}」最近 {act.get('cycles')} 个周期一次都没运行"
                            f"（被冷却或调度跳过），检查是否已永久冷却"),
            })
        elif act.get("silent_hours") is not None and act["silent_hours"] >= PHASE_SILENT_HOURS:
            alerts.append({
                "code": "PHASE_STARVED", "level": "warn", "phase": phase,
                "message": (f"「{phase}」已经 {act['silent_hours']:.1f} 小时没有真正运行"
                            f"（最近 {act.get('cycles')} 个周期里只跑了 {act.get('ran')} 次）"),
            })

        # 检查 2b：阶段确实在跑，但长时间没有任何候选进入门禁（零记账）。
        # 这是"基线与候选不同口径"这类隐性故障的典型症状；
        # 若为 W6.1 主动暂停蒸馏（selfplay_train_niches.json 中 niches == []），则不算故障。
        distill_paused = False
        if phase == "distill" and data_dir is not None:
            try:
                sp_path = Path(data_dir) / "selfplay_train_niches.json"
                if sp_path.exists():
                    sp_cfg = json.loads(sp_path.read_text(encoding="utf-8"))
                    if sp_cfg.get("niches") == []:
                        distill_paused = True
            except Exception:
                pass
        if (not distill_paused and activation.get("available") and act.get("ran", 0) >= 20
                and rep["attempts"] > 0 and rep["silent_hours"] is not None
                and rep["silent_hours"] >= PHASE_SILENT_HOURS):
            alerts.append({
                "code": "PHASE_NO_GATE_ENTRY", "level": "warn", "phase": phase,
                "message": (f"「{phase}」一直在跑（最近 {act['cycles']} 个周期跑了 {act['ran']} 次），"
                            f"但已经 {rep['silent_hours']:.1f} 小时没有任何候选进入门禁"
                            f"（可能被冷却跳过，也可能是基线与候选口径不一致）"),
            })

        # 检查 3：长期零晋升 —— 搜索饱和，正常但值得关注
        window = min(NO_PROMOTION_WINDOW, rep["attempts"])
        if window >= NO_PROMOTION_WINDOW and rep["promotions"] == 0 and rep["infra_fail_streak"] < PHASE_DEAD_STREAK:
            alerts.append({
                "code": "NO_PROMOTION", "level": "warn", "phase": phase,
                "message": (f"「{phase}」最近 {window} 次尝试零晋升（搜索饱和），"
                            f"如长期如此考虑加难例或调搜索强度"),
            })

    heartbeat = _heartbeat_report(data_dir, moment)
    gp = _gp_artifact_report(data_dir)
    if gp["all_invalid_streak"] >= GP_INVALID_STREAK:
        alerts.append({
            "code": "GP_ALL_INVALID", "level": "critical", "phase": "code",
            "message": (f"代码进化连续 {gp['all_invalid_streak']} 代候选 100% 无效"
                        f"（invalid_ratio=1.0，最近产物 {gp['samples'][0]['name']}），"
                        f"沙盒或算子编译已失效"),
        })
    if heartbeat.get("available"):
        age = heartbeat.get("age_minutes")
        if age is not None and age >= HEARTBEAT_STALE_MIN:
            alerts.append({
                "code": "HEARTBEAT_STALE", "level": "critical",
                "message": (f"守护心跳已 {age:.0f} 分钟未更新（最后 {heartbeat.get('updated_at')}，"
                            f"阶段 {heartbeat.get('phase')} 周期 {heartbeat.get('cycle')}），训练可能已停止"),
            })
    else:
        alerts.append({
            "code": "HEARTBEAT_MISSING", "level": "warn",
            "message": "读不到守护心跳文件，无法确认练功房是否在运行",
        })

    levels = {a["level"] for a in alerts}
    status = "critical" if "critical" in levels else ("warn" if levels else "ok")
    return {
        "status": status,
        "alerts": alerts,
        "phases": phases,
        "heartbeat": heartbeat,
        "gp_artifacts": gp,
        "activation": activation,
        "generated_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
