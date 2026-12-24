"""
后台测试驱动器管理器（把练功房测试实时暴露到 admin 后台）。

用途：
- 在后台线程里以子进程方式运行 `scripts/rsi_test_driver.py`，边跑边解析它的进度输出，
  让运营后台「算法进化舱」能实时看到：当前阶段 / 进度百分比 / 控制台日志 / 最终结果；
- 同一时刻只允许一个测试进程（与既有 RSI 后台任务同一约束），支持主动停止；
- 汇总 `data/rsi/reports/<run_id>/summary.json` 供历史列表与详情回看。

输入/输出：
- 输入：profile(smoke/standard/full)、skip、max_steps、niche
- 运行位置：`RSI_TEST_TARGET=local`（默认，本机）/ `ssh`（WSL2 练功房，跑完自动 rsync 拉回报告）
  配合 `RSI_TEST_SSH_HOST` / `RSI_TEST_SSH_PORT` / `RSI_TEST_SSH_DEST` 指定远端
- 输出：运行中的 `status()` 字典、历史 `list_runs()`、单次详情 `get_run(run_id)`

被谁调用：
- backend/api/rsi_admin_api.py（admin 后台 HTTP 路由）、tests/test_rsi_admin_api.py
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Deque, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "rsi"
DRIVER = PROJECT_ROOT / "scripts" / "rsi_test_driver.py"

_RE_PLAN = re.compile(r"\[plan\]\s*共\s*(\d+)\s*个阶段")
_RE_STAGE_BEGIN = re.compile(r"\[(\d+)/(\d+)\]\s*▶\s*(.+?)\s*\.\.\.")
_RE_STAGE_END = re.compile(r"\[(\d+)/(\d+)\]\s*(✅|❌|⏭)\s*(\S+)\s+([\d.]+)s")
_RE_INNER = re.compile(r"^\s{4}\S+\s+([\d.]+)%")
_RE_DONE = re.compile(r"\[done\]\s*(\d+)\s*passed\s*/\s*(\d+)\s*failed")

_STATUS_ICON = {"✅": "PASS", "❌": "FAIL", "⏭": "SKIP"}


class TestRunManager:
    """单实例测试进程管理器（线程安全、内存态 + 磁盘报告双写）。"""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        env_dir = os.environ.get("RSI_DATA_DIR")
        self.data_dir = Path(data_dir) if data_dir is not None else Path(env_dir or DEFAULT_DATA_DIR)
        self.reports_dir = self.data_dir / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._lines: Deque[str] = deque(maxlen=800)
        self._state: Dict[str, Any] = self._idle_state()
        self._summary_cache: Dict[str, tuple] = {}
        self.target = str(os.environ.get("RSI_TEST_TARGET") or "local").strip().lower()
        self.ssh_host = os.environ.get("RSI_TEST_SSH_HOST") or "anthony_wlsuser@192.168.5.13"
        self.ssh_port = str(os.environ.get("RSI_TEST_SSH_PORT") or "2222")
        self.ssh_dest = os.environ.get("RSI_TEST_SSH_DEST") or "~/aicivs"

    # ---------------- 内部工具 ----------------
    @staticmethod
    def _idle_state() -> Dict[str, Any]:
        return {
            "running": False, "run_id": None, "profile": None, "status": "idle",
            "stage": "", "stage_index": 0, "total_stages": 0, "pct": 0.0,
            "started_at": None, "elapsed_s": 0.0, "summary": None, "target": "local",
            "returncode": None,
        }

    def _append(self, line: str) -> None:
        self._lines.append(line)
        run_id = self._state.get("run_id")
        if not run_id:
            return
        try:
            with (self.reports_dir / str(run_id) / "console.log").open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass

    def _parse(self, line: str) -> None:
        """把驱动输出解析成结构化进度（与 driver 的打印格式一一对应）。"""
        st = self._state
        m = _RE_PLAN.search(line)
        if m:
            st["total_stages"] = int(m.group(1))
            return
        m = _RE_STAGE_BEGIN.search(line)
        if m:
            idx, total, name = int(m.group(1)), int(m.group(2)), m.group(3)
            st.update(stage=name, stage_index=idx, total_stages=total,
                      pct=round((idx - 1) / max(1, total) * 100.0, 1))
            return
        m = _RE_STAGE_END.search(line)
        if m:
            idx, total = int(m.group(1)), int(m.group(2))
            st.update(stage_index=idx, total_stages=total,
                      pct=round(idx / max(1, total) * 100.0, 1))
            return
        m = _RE_INNER.match(line)
        if m and st.get("total_stages"):
            frac = min(1.0, max(0.0, float(m.group(1)) / 100.0))
            total = max(1, int(st["total_stages"]))
            st["pct"] = round((int(st.get("stage_index", 1)) - 1 + frac) / total * 100.0, 1)
            return
        m = _RE_DONE.search(line)
        if m:
            st["pct"] = 100.0
            return

    # ---------------- 生命周期 ----------------
    def start(
        self,
        profile: str = "smoke",
        *,
        skip: str = "",
        max_steps: Optional[int] = None,
        niche: Optional[str] = None,
    ) -> Dict[str, Any]:
        """启动一轮测试（已存在运行中任务时抛 JOB_ALREADY_RUNNING）。"""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise RuntimeError("JOB_ALREADY_RUNNING")
            run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
            run_dir = self.reports_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            driver_args = ["--profile", profile, "--run-id", run_id]
            if skip:
                driver_args += ["--skip", skip]
            if max_steps:
                driver_args += ["--max-steps", str(int(max_steps))]
            if niche:
                driver_args += ["--niche", niche]
            use_ssh = self.target == "ssh"
            if use_ssh:
                remote_cmd = (
                    f"cd {self.ssh_dest} && source .venv/bin/activate && export PYTHONPATH=$PWD && "
                    f"python scripts/rsi_test_driver.py {' '.join(driver_args)}"
                )
                cmd = ["ssh", "-p", self.ssh_port, "-o", "BatchMode=yes",
                       "-o", "ConnectTimeout=15", self.ssh_host, remote_cmd]
            else:
                cmd = [sys.executable, str(DRIVER), *driver_args]
            env = dict(os.environ)
            env.setdefault("PYTHONPATH", str(PROJECT_ROOT))
            env.setdefault("PYTHONUNBUFFERED", "1")
            self._lines.clear()
            self._state = {
                **self._idle_state(),
                "running": True, "run_id": run_id, "profile": profile,
                "status": "running", "started_at": datetime.now(timezone.utc).isoformat(),
                "stage": "启动中", "target": "ssh" if use_ssh else "local",
                "target_label": (f"WSL2 练功房 ({self.ssh_host})" if use_ssh else "本机 admin 所在机器"),
                "command": " ".join(cmd),
            }
            self._append(f"$ {' '.join(cmd)}")
            self._proc = subprocess.Popen(
                cmd, cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1, env=env,
            )
            self._thread = threading.Thread(target=self._pump, name=f"rsi-test-{run_id}", daemon=True)
            self._thread.start()
            return {"run_id": run_id, "profile": profile, "status": "running"}

    def _pump(self) -> None:
        """读取子进程输出直到结束，实时更新进度并落盘 summary。"""
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        t0 = time.time()
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                with self._lock:
                    self._append(line)
                    self._parse(line)
                    self._state["elapsed_s"] = round(time.time() - t0, 1)
        finally:
            rc = proc.wait()
            if self.target == "ssh" and self._state.get("run_id"):
                self._pull_remote_reports(str(self._state["run_id"]))
            with self._lock:
                self._state.update(running=False, returncode=rc,
                                   elapsed_s=round(time.time() - t0, 1),
                                   status="passed" if rc == 0 else "failed")
                run_id = self._state.get("run_id")
                summary = None
                if run_id:
                    path = self.reports_dir / str(run_id) / "summary.json"
                    if path.exists():
                        try:
                            summary = json.loads(path.read_text(encoding="utf-8"))
                        except Exception:
                            summary = None
                self._state["summary"] = summary
                if summary:
                    self._state["pct"] = 100.0
                    self._state["passed"] = summary.get("passed")
                    self._state["failed"] = summary.get("failed")
                self._append(f"[manager] 测试进程结束 returncode={rc}")

    def _pull_remote_reports(self, run_id: str) -> None:
        """ssh 模式下把远端 run 目录 rsync 回本地，供后台详情/HTML 报告直接查看。"""
        src = f"{self.ssh_host}:{self.ssh_dest}/data/rsi/reports/{run_id}/"
        dst = str(self.reports_dir / run_id) + "/"
        cmd = ["rsync", "-az", "-e", f"ssh -p {self.ssh_port} -o BatchMode=yes", src, dst]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                self._append(f"[manager] 报告回传失败 rc={proc.returncode}: {proc.stderr[-300:]}")
        except Exception as exc:  # noqa: BLE001
            self._append(f"[manager] 报告回传异常: {type(exc).__name__}: {exc}")

    def stop(self) -> Dict[str, Any]:
        """终止当前测试进程（先 SIGTERM，5 秒后仍未退出则 kill）。"""
        with self._lock:
            proc, run_id = self._proc, self._state.get("run_id")
            if proc is None or proc.poll() is not None:
                return {"stopped": False, "reason": "NOT_RUNNING"}
            proc.terminate()
            self._state["status"] = "stopping"
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        with self._lock:
            self._state.update(running=False, status="stopped", pct=self._state.get("pct", 0.0))
            self._append("[manager] 已按请求停止测试")
        return {"stopped": True, "run_id": run_id}

    # ---------------- 查询 ----------------
    def status(self) -> Dict[str, Any]:
        """返回运行中/最近一次测试的实时状态（供 dashboard 轮询）。"""
        with self._lock:
            st = dict(self._state)
            st["lines"] = list(self._lines)[-40:]
            if st.get("run_id"):
                st["report_url"] = f"/api/v1/admin/rsi/tests/{st['run_id']}/report.html"
            return st

    def list_runs(self, limit: int = 8) -> List[Dict[str, Any]]:
        """列出最近的测试运行（读各 run 目录的 summary.json，按 mtime 缓存）。"""
        out: List[Dict[str, Any]] = []
        dirs = sorted([d for d in self.reports_dir.iterdir() if d.is_dir()],
                      key=lambda d: d.stat().st_mtime, reverse=True)[: max(1, int(limit))]
        for d in dirs:
            path = d / "summary.json"
            if not path.exists():
                continue
            try:
                mtime = path.stat().st_mtime
                cached = self._summary_cache.get(str(path))
                if cached is None or cached[0] != mtime:
                    self._summary_cache[str(path)] = (mtime, json.loads(path.read_text(encoding="utf-8")))
                s = self._summary_cache[str(path)][1]
            except Exception:
                continue
            out.append({
                "run_id": s.get("run_id") or d.name,
                "profile": s.get("profile"),
                "passed": s.get("passed"), "failed": s.get("failed"), "skipped": s.get("skipped"),
                "seconds": s.get("seconds"),
                "status": "passed" if not s.get("failed") else "failed",
                "host": s.get("host"),
                "report_url": f"/api/v1/admin/rsi/tests/{s.get('run_id') or d.name}/report.html",
            })
        return out

    def get_run(self, run_id: str) -> Dict[str, Any]:
        """读取单次运行的完整摘要、阶段明细与控制台尾部。"""
        run_dir = self.reports_dir / Path(run_id).name
        summary_path = run_dir / "summary.json"
        if not summary_path.exists():
            raise FileNotFoundError(run_id)
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        console = run_dir / "console.log"
        tail = console.read_text(encoding="utf-8").splitlines()[-200:] if console.exists() else []
        summary["console_tail"] = tail
        summary["report_url"] = f"/api/v1/admin/rsi/tests/{run_id}/report.html"
        return summary

    def report_path(self, run_id: str) -> Optional[Path]:
        """返回该次运行的 HTML 报告路径（不存在则 None）。"""
        path = self.reports_dir / Path(run_id).name / "report.html"
        return path if path.exists() else None


_MANAGER: Optional[TestRunManager] = None
_MANAGER_LOCK = threading.Lock()


def get_manager(data_dir: Optional[Path] = None) -> TestRunManager:
    """获取进程级单例（admin 后台跨请求共享同一运行状态）。"""
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None or (data_dir is not None and Path(data_dir) != _MANAGER.data_dir):
            _MANAGER = TestRunManager(data_dir=data_dir)
        return _MANAGER
