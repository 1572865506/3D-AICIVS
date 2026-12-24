"""RSI 进化健康巡检测试：静默失效必须在第一时间被识别成 critical 告警。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json

from backend.solver_v2.rsi.health import (
    build_health_report,
    is_infra_failure,
)
from backend.solver_v2.rsi.ledger import RSILedger

NOW = datetime(2026, 12, 12, 2, 0, 0, tzinfo=timezone.utc)


def _ts(minutes_ago: int) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(ledger: RSILedger, *, phase: str, promoted: bool, reason: str = "", minutes_ago: int = 1) -> None:
    """直接落库并指定 created_at —— record_generation 内部固定写当前时间，无法造历史样本。"""
    import sqlite3

    conn = sqlite3.connect(str(ledger.db_path))
    try:
        with conn:
            conn.execute(
                "INSERT INTO generations (gen_uid, niche, mutation_type, promoted, reject_reason, "
                "dev_util, created_at) VALUES (?,?,?,?,?,?,?)",
                (f"g_{phase}_{minutes_ago}_{int(promoted)}", "general_standard", phase,
                 1 if promoted else 0, reason, 80.0, _ts(minutes_ago)),
            )
    finally:
        conn.close()


def test_is_infra_failure_classification():
    assert is_infra_failure("SANDBOX_NO_OUTPUT(rc=1): Traceback") is True
    assert is_infra_failure("SANDBOX_TIMEOUT") is True
    assert is_infra_failure("WORKER_ERROR:NameError") is True
    # 这些是正常的搜索结论，不是故障
    assert is_infra_failure("") is False
    assert is_infra_failure("NO_DEV_IMPROVEMENT") is False
    assert is_infra_failure("BELOW_MIN_GAIN") is False
    assert is_infra_failure("GENERALIZATION_GUARD_FAIL") is False


def test_phase_dead_is_critical(tmp_path: Path):
    """回归：沙盒全灭（连续基础设施错误）必须报 critical，而不是被当成正常零晋升。"""
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    for i in range(6):
        _record(ledger, phase="code", promoted=False, reason="SANDBOX_NO_OUTPUT(rc=1)", minutes_ago=30 - i)
    # 其它阶段健康，避免误判
    for i in range(6):
        _record(ledger, phase="tune_cmaes", promoted=(i == 0), reason="" if i == 0 else "BELOW_MIN_GAIN",
                minutes_ago=20 - i)
    report = build_health_report(ledger, tmp_path, now=NOW)
    dead = [a for a in report["alerts"] if a["code"] == "PHASE_DEAD"]
    assert report["status"] == "critical"
    assert len(dead) == 1 and dead[0]["phase"] == "code"
    assert report["phases"]["code"]["infra_fail_streak"] >= 5
    ledger.close()


def test_healthy_ledger_reports_ok(tmp_path: Path):
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    for i in range(6):
        _record(ledger, phase="code", promoted=(i == 0), reason="" if i == 0 else "BELOW_MIN_GAIN",
                minutes_ago=20 - i)
    (tmp_path / "daemon").mkdir()
    (tmp_path / "daemon" / "live.json").write_text(
        json.dumps({"status": "running", "phase": "gp", "cycle": 700, "niche": "general_standard",
                    "updated_at": _ts(1)}), encoding="utf-8")
    report = build_health_report(ledger, tmp_path, now=NOW)
    assert report["status"] == "ok", report["alerts"]
    assert report["heartbeat"]["available"] is True
    ledger.close()


def test_stale_heartbeat_is_critical(tmp_path: Path):
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    _record(ledger, phase="code", promoted=True, minutes_ago=5)
    (tmp_path / "daemon").mkdir()
    (tmp_path / "daemon" / "live.json").write_text(
        json.dumps({"status": "running", "phase": "gp", "cycle": 700, "updated_at": _ts(90)}),
        encoding="utf-8")
    report = build_health_report(ledger, tmp_path, now=NOW)
    codes = [a["code"] for a in report["alerts"]]
    assert "HEARTBEAT_STALE" in codes
    assert report["status"] == "critical"
    ledger.close()


def test_no_promotion_is_warn_not_critical(tmp_path: Path):
    """搜索饱和（正常零晋升）只应给 warn，不能和故障混淆刷屏。"""
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    for i in range(45):
        _record(ledger, phase="distill", promoted=False, reason="NO_DEV_IMPROVEMENT", minutes_ago=60 - i)
    report = build_health_report(ledger, tmp_path, now=NOW)
    codes = {a["code"] for a in report["alerts"]}
    assert "NO_PROMOTION" in codes
    assert "PHASE_DEAD" not in codes
    assert report["status"] == "warn"
    ledger.close()


def _write_state(data_dir: Path, cycles: list) -> None:
    (data_dir / "daemon").mkdir(exist_ok=True)
    (data_dir / "daemon" / "state.json").write_text(
        json.dumps({"cycles": cycles}), encoding="utf-8")


def test_starved_phase_is_warn(tmp_path: Path):
    """回归：阶段被冷却永久跳过（一次都没真正跑）必须告警。

    判断依据是守护进程的逐周期报告，不是账本行数——账本对 `code` 只在提交时记账，
    用账本行数会刷出大量假告警。
    """
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    _record(ledger, phase="code", promoted=True, minutes_ago=5)
    _record(ledger, phase="tune_cmaes", promoted=False, reason="NO_DEV_IMPROVEMENT", minutes_ago=360)
    # code 每周期都在跑；tune_cmaes 一次没跑
    _write_state(tmp_path, [
        {"cycle": 100 + i, "phase_s": {"gp": 60.0, "cmaes": 0.0, "selfplay_train_gate": 5.0}}
        for i in range(25)
    ])
    report = build_health_report(ledger, tmp_path, now=NOW)
    codes = {a["code"] for a in report["alerts"]}
    assert "PHASE_NOT_RUNNING" in codes
    starved = [a for a in report["alerts"] if a["code"] == "PHASE_NOT_RUNNING"]
    assert any(a["phase"] == "tune_cmaes" for a in starved)
    ledger.close()


def test_running_but_no_gate_entry_is_warn(tmp_path: Path):
    """回归 2026-12-13：GP 每周期都在跑却 8 小时零提交（基线口径不一致）。"""
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    # code 最后一次记账是 8 小时前
    _record(ledger, phase="code", promoted=False, reason="NO_DEV_IMPROVEMENT", minutes_ago=480)
    _write_state(tmp_path, [
        {"cycle": 200 + i, "phase_s": {"gp": 60.0, "cmaes": 0.0, "selfplay_train_gate": 5.0}}
        for i in range(25)
    ])
    report = build_health_report(ledger, tmp_path, now=NOW)
    hits = [a for a in report["alerts"] if a["code"] == "PHASE_NO_GATE_ENTRY"]
    assert any(a["phase"] == "code" for a in hits), report["alerts"]
    ledger.close()


def _write_gp(data_dir: Path, name: str, invalid_ratio: float, age_s: int = 0) -> None:
    """age_s 越大越旧：显式设置 mtime，避免同秒写入导致排序不确定。"""
    import os

    gp = data_dir / "gp"
    gp.mkdir(parents=True, exist_ok=True)
    path = gp / name
    path.write_text(json.dumps({
        "niche": "general_standard", "kind": "scorer",
        "best_score": None if invalid_ratio >= 1.0 else 1000309236711.0,
        "history": [{"generation": 1, "invalid_ratio": invalid_ratio}],
    }), encoding="utf-8")
    stamp = 1_800_000_000 - int(age_s)
    os.utime(path, (stamp, stamp))


def test_gp_all_invalid_detected_from_artifacts(tmp_path: Path):
    """回归 2026-12-12 事故：GP 候选全灭时账本一行都不写，只能靠产物 invalid_ratio 发现。"""
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    # 账本看起来完全健康（有成功记录）
    _record(ledger, phase="code", promoted=True, minutes_ago=5)
    _write_gp(tmp_path, "gp_a_lns_g1.json", 1.0, age_s=120)
    _write_gp(tmp_path, "gp_b_scorer_g1.json", 1.0, age_s=60)
    report = build_health_report(ledger, tmp_path, now=NOW)
    codes = [a["code"] for a in report["alerts"]]
    assert "GP_ALL_INVALID" in codes, report["alerts"]
    assert report["status"] == "critical"
    assert report["gp_artifacts"]["all_invalid_streak"] == 2
    ledger.close()


def test_gp_healthy_after_fix(tmp_path: Path):
    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    _write_gp(tmp_path, "gp_a_lns_g1.json", 1.0, age_s=120)     # 旧的坏产物
    _write_gp(tmp_path, "gp_b_scorer_g1.json", 0.0, age_s=60)   # 最新已恢复
    report = build_health_report(ledger, tmp_path, now=NOW)
    assert "GP_ALL_INVALID" not in [a["code"] for a in report["alerts"]]
    assert report["gp_artifacts"]["all_invalid_streak"] == 0
    ledger.close()
