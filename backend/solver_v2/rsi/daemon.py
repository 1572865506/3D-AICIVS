"""
RSI 7×24 无人值守进化调度器（Offline Daemon）。

用途：
- 在 WSL2 练功房长期挂机：按「离紧上界差距 × 停滞代数」加权轮转 6 大场景，
  每周期执行「对抗挖题 → CMA-ES 参数进化 → GP 策略积木进化 → 自博弈闭环」；
- 心跳文件 `data/rsi/daemon/state.json` 记录完整断点状态，进程重启后自动续跑；
- SIGINT/SIGTERM 优雅退出、日志按大小轮转、内存/磁盘水位保护、每 N 周期跑
  `flagship-audit` 防退化。

输入/输出：
- 输入：`OfflineConfig`（进程数/步数/预算/水位）、轮转与周期参数
- 输出：心跳状态字典、每周期战报、追加式运行日志

被谁调用：
- scripts/rsi_offline_cli.py、scripts/rsi_daemon.sh、systemd unit
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.champion_rebaseline import safe_rebaseline
from backend.solver_v2.rsi.curriculum import mine_adversarial_cases
from backend.solver_v2.rsi.daemon_live import write_live
from backend.solver_v2.rsi.genome import NICHES
from backend.solver_v2.rsi.gp_evolver import GPEvolver
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.offline_config import OfflineConfig
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.scheduler_stats import niche_progress_factor
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.tuner import HyperParamTuner

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _async_train_enabled() -> bool:
    """Actor-Learner 异步训练开关（GPU learner 独立常驻进程）。"""
    raw = os.environ.get("RSI_DAEMON_ASYNC_TRAIN", "")
    return str(raw).strip().lower() in ("1", "true", "yes", "on")

def _rss_gb() -> float:
    """读取当前进程峰值常驻内存（GB，跨平台换算）。"""
    try:
        import resource

        usage = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        # Linux 单位 KB；macOS 单位 byte
        div = 1024.0 ** 3 if os.uname().sysname == "Darwin" else 1024.0 ** 2
        return usage / div
    except Exception:
        return 0.0

class RSIDaemon:
    """离线练功房 7×24 调度器（单进程串行编排，内部各阶段自带并行评测）。"""

    def __init__(
        self,
        config: Optional[OfflineConfig] = None,
        *,
        audit_every_cycles: int = 20,
        min_free_disk_gb: float = 2.0,
        gp_workers: Optional[int] = None,
    ) -> None:
        self.config = config or OfflineConfig.from_env()
        # GP 每个体一个独立沙盒子进程；并发默认 = 评测进程数（原写死 3）
        gp_workers = gp_workers or int(os.environ.get("RSI_DAEMON_GP_WORKERS") or self.config.resolved_workers())
        self.data_dir = Path(self.config.data_dir)
        self.daemon_dir = self.data_dir / "daemon"
        self.daemon_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.daemon_dir / "state.json"
        self.log_path = self.daemon_dir / "daemon.log"
        self.stop_flag = self.daemon_dir / "stop.flag"
        self.audit_every_cycles = max(1, int(audit_every_cycles))
        self.min_free_disk_gb = float(min_free_disk_gb)

        self.ledger = RSILedger(self.data_dir / "rsi_ledger.db")
        self.registry = OperatorRegistry(data_dir=self.data_dir)
        self.archive = MAPElitesArchive(data_dir=self.data_dir, ledger=self.ledger)
        self.tuner = HyperParamTuner(self.archive, self.registry, self.ledger)
        self.gp = GPEvolver(
            self.archive, self.registry, self.ledger,
            data_dir=self.data_dir, workers=gp_workers,
        )
        self._stop_event = threading.Event()
        self._evaluator: Optional[ParallelEvaluator] = None
        self._evaluator_cycle = 0
        self.state = self._load_state()

    # ---------------- 心跳状态 ----------------
    def _default_state(self) -> Dict[str, Any]:
        return {
            "status": "idle",
            "pid": os.getpid(),
            "started_at": _utc_now(),
            "updated_at": _utc_now(),
            "cycle": 0,
            "last_niche": "",
            "last_audit_cycle": 0,
            "config": self.config.to_dict(),
            "per_niche": {
                n: {"gap": 0.0, "stall": 0, "last_cycle": 0, "cmaes_promotions": 0, "gp_promotions": 0}
                for n in NICHES
            },
            "cycles": [],
        }

    def _load_state(self) -> Dict[str, Any]:
        if self.state_path.exists():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                state.setdefault("per_niche", self._default_state()["per_niche"])
                state["status"] = "resuming"
                return state
            except Exception:
                pass
        return self._default_state()

    def _save_state(self, **updates: Any) -> None:
        self.state.update(updates)
        self.state["updated_at"] = _utc_now()
        self.state["pid"] = os.getpid()
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _log(self, message: str) -> None:
        """追加一行带时间戳的日志；超过轮转阈值时切分为 .1 备份。"""
        line = f"[{_utc_now()}] {message}"
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > self.config.log_rotate_mb * 1024 * 1024:
                os.replace(self.log_path, self.log_path.with_suffix(".log.1"))
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass
        print(line, flush=True)

    # ---------------- 资源与场景调度 ----------------
    def _resources_ok(self) -> tuple[bool, str]:
        """内存/磁盘水位保护：超限时本周期跳过重活，避免 OOM 与磁盘打满。"""
        if self.config.max_rss_gb > 0 and _rss_gb() > self.config.max_rss_gb:
            return False, f"RSS {_rss_gb():.2f}GB > {self.config.max_rss_gb:.2f}GB"
        try:
            free_gb = shutil.disk_usage(self.data_dir).free / (1024.0 ** 3)
        except Exception:
            return True, ""
        if free_gb < self.min_free_disk_gb:
            return False, f"可用磁盘 {free_gb:.2f}GB < {self.min_free_disk_gb:.2f}GB"
        return True, ""

    def _refresh_gaps(self) -> None:
        """从档案刷新各场景离上界差距，作为轮转权重输入。"""
        for niche in NICHES:
            fit = self.archive.get_elite_record(niche).get("fitness") or {}
            entry = self.state["per_niche"][niche]
            entry["gap"] = round(float(fit.get("avg_gap_to_ub_pct", 25.0)), 4)

    # ---------------- 常驻评测进程池 ----------------
    def _get_evaluator(self, max_steps: int, cycle: int) -> ParallelEvaluator:
        """获取（或按 TTL / 内存水位重建）跨周期复用的评测进程池。"""
        ttl = max(1, int(os.environ.get("RSI_EVALUATOR_TTL_CYCLES") or 50))
        over_ttl = (int(cycle) - int(self._evaluator_cycle)) >= ttl
        over_rss = (self.config.max_rss_gb > 0
                    and _rss_gb() > 0.8 * float(self.config.max_rss_gb))
        stale = (self._evaluator is not None
                 and (int(self._evaluator.max_steps) != int(max_steps) or over_ttl or over_rss))
        if stale:
            self._close_evaluator()
        if self._evaluator is None:
            self._evaluator = ParallelEvaluator(
                config=self.config, registry=self.registry,
                workers=self.config.resolved_workers(), deterministic=True,
                max_steps=int(max_steps), budget_s=self.config.budget_s,
                seed=self.config.seed, case_timeout_s=self.config.case_timeout_s,
            )
            self._evaluator_cycle = int(cycle)
            self._log(f"评测进程池创建 workers={self._evaluator.workers} max_steps={max_steps}")
        return self._evaluator

    def _close_evaluator(self) -> None:
        """关闭常驻评测进程池（幂等，daemon 退出时必调）。"""
        if self._evaluator is not None:
            try:
                self._evaluator.close()
            finally:
                self._evaluator = None

    def pick_niche(self, cycle: int) -> str:
        """按「差距 × 停滞代数」加权确定性抽取下一个场景。"""
        weights: List[float] = []
        for niche in NICHES:
            entry = self.state["per_niche"][niche]
            stall = max(1, int(cycle) - int(entry.get("last_cycle", 0)))
            weights.append((float(entry.get("gap", 0.0)) + 1.0) * min(stall, 50)
                           * niche_progress_factor(self.ledger, niche))
        rng = random.Random(int(cycle) * 7919 + 17)
        total = sum(weights)
        point = rng.random() * total
        acc = 0.0
        for niche, weight in zip(NICHES, weights):
            acc += weight
            if point <= acc:
                return niche
        return NICHES[-1]

    def _maybe_audit(self, cycle: int) -> Optional[Dict[str, Any]]:
        """每 N 周期跑一次旗舰对决审计，防止长期进化导致退化。"""
        last = int(self.state.get("last_audit_cycle", 0))
        if cycle - last < self.audit_every_cycles:
            return None
        try:
            from backend.solver_v2.rsi.flagship_audit import run_flagship_parity_audit

            res = run_flagship_parity_audit(archive=self.archive, budget_s=3.0, seed=42)
            self._save_state(last_audit_cycle=cycle, last_audit=res)
            self._log(f"周期 {cycle} 旗舰审计完成 pure_rsi_ready={res.get('pure_rsi_ready_to_retire_legacy')}")
            return res
        except Exception as exc:  # noqa: BLE001 - 审计失败不得中断挂机
            self._log(f"周期 {cycle} 旗舰审计失败: {type(exc).__name__}: {exc}")
            return None

    def _selfplay(self, niche: str, cycle: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """P2 自博弈闭环（未安装 torch 或缺少模块时自动跳过）。"""
        try:
            from backend.solver_v2.rsi.selfplay_loop import run_selfplay_cycle

            raw_niches = os.environ.get("RSI_SELFPLAY_NICHES")
            train_niches = ([n.strip() for n in str(raw_niches).split(",") if n.strip()]
                            if raw_niches is not None else [])
            return run_selfplay_cycle(
                self.archive, self.registry, self.ledger,
                niche=niche, max_steps=self.config.max_steps,
                enable_training=bool(self.config.enable_gpu),
                sample_round=cycle,
                cases=int(os.environ.get("RSI_DAEMON_SELFPLAY_CASES") or 4),
                async_train=_async_train_enabled(),
                train_niches=train_niches,
            )
        except Exception as exc:  # noqa: BLE001 - 自博弈故障不得中断挂机
            self._log(f"自博弈阶段跳过: {type(exc).__name__}: {exc}")
            return None

    def _maybe_north_star(self, cycle: int) -> Optional[Dict[str, Any]]:
        """每 N 周期在后台跑一次北极星评测（默认关闭；不阻塞进化周期）。"""
        every = int(os.environ.get("RSI_NORTH_STAR_EVERY_CYCLES") or 0)
        if every <= 0 or int(cycle) % every != 0:
            return None
        try:
            from backend.solver_v2.rsi.constitution import PROJECT_ROOT

            log_path = self.daemon_dir / "north_star.log"
            with log_path.open("a", encoding="utf-8") as fh:
                proc = subprocess.Popen(
                    [sys.executable, str(PROJECT_ROOT / "scripts" / "rsi_north_star.py"),
                     "--data-dir", str(self.data_dir)],
                    cwd=str(PROJECT_ROOT), stdout=fh, stderr=subprocess.STDOUT,
                )
            self._log(f"北极星评测已后台启动 pid={proc.pid}")
            return {"started": True, "pid": proc.pid, "log": str(log_path)}
        except Exception as exc:  # noqa: BLE001 - 评测失败不得中断挂机
            self._log(f"北极星评测启动失败: {type(exc).__name__}: {exc}")
            return {"started": False, "error": f"{type(exc).__name__}: {exc}"}

    def _accept_pending_models(self, max_steps: int) -> Dict[str, Any]:
        """异步模式下验收 GPU learner 投递的模型（复用三道门禁晋升链路）。"""
        try:
            from backend.solver_v2.rsi.pending_accept import accept_pending_models

            return accept_pending_models(
                self.archive, self.registry, self.ledger,
                niches=NICHES, max_steps=max_steps, limit=1)
        except Exception as exc:  # noqa: BLE001 - 验收故障不得中断挂机
            self._log(f"pending_models 验收失败: {type(exc).__name__}: {exc}")
            return {"error": f"{type(exc).__name__}: {exc}"}

    # ---------------- 单周期 ----------------
    def run_cycle(self, *, mine_count: Optional[int] = None, gp_population: Optional[int] = None,
                  cmaes_population: Optional[int] = None, max_steps: Optional[int] = None) -> Dict[str, Any]:
        scale = self.config.daemon_populations()
        mine_count = scale["mine_count"] if mine_count is None else mine_count
        gp_population = scale["gp_population"] if gp_population is None else gp_population
        cmaes_population = scale["cmaes_population"] if cmaes_population is None else cmaes_population
        """执行一个完整进化周期，返回战报（并写入心跳）。"""
        cycle = int(self.state.get("cycle", 0)) + 1
        self._refresh_gaps()
        niche = self.pick_niche(cycle)
        steps = int(max_steps if max_steps is not None else self.config.max_steps)
        ok, reason = self._resources_ok()
        report: Dict[str, Any] = {"cycle": cycle, "niche": niche, "resources_ok": ok, "resource_note": reason}
        if not ok:
            self._log(f"周期 {cycle} 资源水位告警，跳过重活: {reason}")
            self._save_state(cycle=cycle, last_niche=niche, status="throttled")
            return report

        t0 = time.perf_counter(); phase_seconds: Dict[str, float] = {}

        def _live(phase: str, frac: float = 0.0, **detail) -> None:
            """把当前阶段写进心跳，让 admin 工作台实时可见。"""
            write_live(self.data_dir, phase=phase, frac=frac, cycle=cycle, niche=niche, detail=detail)

        _live("mine")
        try:
            report["mine"] = mine_adversarial_cases(
                self.archive, self.registry, self.ledger,
                count=int(mine_count), seed=2000 + cycle * 13, max_steps=steps,
                progress_cb=lambda pct, msg: _live("mine", pct / 100.0, msg=msg),
            )
        except Exception as exc:  # noqa: BLE001
            report["mine_error"] = f"{type(exc).__name__}: {exc}"
        t_phase = time.perf_counter()

        _live("cmaes")
        try:
            report["cmaes"] = self.tuner.tune_niche_cmaes(
                niche, generations=1, population=int(cmaes_population),
                seed=42 + cycle, max_steps=steps, workers=self.config.resolved_workers(),
                progress_cb=lambda pct, msg: _live("cmaes", pct / 100.0, msg=msg),
                evaluator=self._get_evaluator(steps, cycle),
            )
        except Exception as exc:  # noqa: BLE001
            report["cmaes_error"] = f"{type(exc).__name__}: {exc}"
        phase_seconds["cmaes"] = round(time.perf_counter() - t_phase, 2); t_phase = time.perf_counter()

        _live("gp")
        try:
            kind = "scorer" if cycle % 2 == 1 else "lns"
            report["gp"] = self.gp.evolve(
                niche, kind=kind, generations=1, population=int(gp_population),
                max_steps=steps, seed=97 + cycle,
                progress_cb=lambda pct, msg: _live("gp", pct / 100.0, msg=msg),
            )
        except Exception as exc:  # noqa: BLE001
            report["gp_error"] = f"{type(exc).__name__}: {exc}"
        phase_seconds["gp"] = round(time.perf_counter() - t_phase, 2); t_phase = time.perf_counter()

        _live("selfplay")
        report["selfplay"] = self._selfplay(niche, cycle=cycle)
        phase_seconds["selfplay_train_gate"] = round(time.perf_counter() - t_phase, 2); t_phase = time.perf_counter()
        if _async_train_enabled():
            _live("gate", 0.0, msg="验收 pending_models")
            report["pending_models"] = self._accept_pending_models(steps)
        _live("audit", 0.0)
        report["audit"] = self._maybe_audit(cycle)
        report["north_star"] = self._maybe_north_star(cycle)
        phase_seconds["audit"] = round(time.perf_counter() - t_phase, 2)
        report["rebaseline"] = safe_rebaseline(self, cycle, max_steps=steps)
        _live("cycle_done", 1.0, elapsed_s=round(time.perf_counter() - t0, 1))
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        report["phase_seconds"] = phase_seconds

        entry = self.state["per_niche"][niche]
        entry["last_cycle"] = cycle
        entry["cmaes_promotions"] = int(entry.get("cmaes_promotions", 0)) + len((report.get("cmaes") or {}).get("promotions") or [])
        entry["gp_promotions"] = int(entry.get("gp_promotions", 0)) + (
            1 if ((report.get("gp") or {}).get("promotion") or {}).get("promoted") else 0
        )
        self.state.setdefault("cycles", []).append({
            "cycle": cycle, "niche": niche, "elapsed_s": report["elapsed_s"],
            "finished_at": _utc_now(),   # 健康巡检用它判断"某阶段多久没真正跑过"
            "phase_s": report.get("phase_seconds"),
            "cmaes_promotions": len((report.get("cmaes") or {}).get("promotions") or []),
            "gp_promoted": bool(((report.get("gp") or {}).get("promotion") or {}).get("promoted")),
        })
        self.state["cycles"] = self.state["cycles"][-200:]
        self._save_state(cycle=cycle, last_niche=niche, status="running", last_report=report)
        self._log(
            f"周期 {cycle} 场景 {niche} 完成 {report['elapsed_s']}s "
            f"cmaes晋升={len((report.get('cmaes') or {}).get('promotions') or [])} "
            f"gp晋升={bool(((report.get('gp') or {}).get('promotion') or {}).get('promoted'))}"
        )
        return report

    # ---------------- 长跑主循环 ----------------
    def run(self, *, cycles: Optional[int] = None, sleep_s: float = 30.0,
            max_steps: Optional[int] = None) -> Dict[str, Any]:
        """断点续跑主循环；`cycles=None` 表示无限挂机，直到收到停止信号。"""
        done = 0
        self._save_state(status="running", pid=os.getpid())
        self._log(f"daemon 启动 pid={os.getpid()} workers={self.config.resolved_workers()} 断点周期={self.state.get('cycle', 0)}")
        try:
            while not self._stop_event.is_set():
                if self.stop_flag.exists():
                    self._log("检测到 stop.flag，优雅退出")
                    break
                self.run_cycle(max_steps=max_steps)
                done += 1
                if cycles is not None and done >= int(cycles):
                    break
                self._stop_event.wait(max(0.1, float(sleep_s)))
        finally:
            self._close_evaluator()
        status = "stopped" if self._stop_event.is_set() or self.stop_flag.exists() else "finished"
        self._save_state(status=status)
        self._log(f"daemon 退出 status={status} 本进程完成 {done} 个周期")
        return {"cycles_run": done, "status": status, "state_path": str(self.state_path)}

    def request_stop(self) -> None:
        """请求优雅停止（供信号处理器/测试调用）。"""
        self._stop_event.set()

def read_daemon_status(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """读取心跳文件并判断进程是否仍在运行（daemon status 子命令使用）。"""
    base = Path(data_dir) if data_dir is not None else OfflineConfig.from_env().data_dir
    state_path = Path(base) / "daemon" / "state.json"
    if not state_path.exists():
        return {"running": False, "reason": "NO_STATE_FILE", "state_path": str(state_path)}
    state = json.loads(state_path.read_text(encoding="utf-8"))
    pid = int(state.get("pid") or 0)
    alive = False
    if pid > 0:
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
    return {"running": alive, "pid": pid, "state": state, "state_path": str(state_path)}

def install_signal_handlers(daemon: RSIDaemon) -> None:
    """注册 SIGINT/SIGTERM 优雅退出（systemd stop / Ctrl+C 均可安全打断）。"""
    def _handler(signum, frame):  # noqa: ANN001, ARG001
        daemon._log(f"收到信号 {signum}，准备优雅退出")  # noqa: SLF001
        daemon.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass
