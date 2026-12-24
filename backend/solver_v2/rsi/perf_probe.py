"""
练功房性能采集器（admin `/rsi/perf` 接口的后端实现）。

用途：
- 按 `RSI_TEST_TARGET` 决定采集位置：`local` 直接在本机跑探针脚本，
  `ssh` 则通过 ssh 在 WSL2 练功房执行 `scripts/rsi_perf_probe.py --json` 并解析回传；
- 内置 2 秒 TTL 缓存 + 单飞锁，避免后台每 2.5 秒轮询时把 ssh 打爆；
- 任何失败都降级为 `ok: false` + 错误原因，绝不抛出到 HTTP 层。

输入/输出：
- 输入：无（可选 `force=True` 跳过缓存）
- 输出：`{"ok","source","label","metrics":{cpu,mem,gpu,disk,rsi,...},"error"}`

被谁调用：
- backend/api/rsi_admin_api.py（GET /api/v1/admin/rsi/perf）、tests/test_rsi_admin_api.py
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PROBE = PROJECT_ROOT / "scripts" / "rsi_perf_probe.py"


class PerfCollector:
    """带 TTL 缓存的性能采集器（单实例跨请求共享）。"""

    def __init__(self, ttl_s: float = 2.0) -> None:
        self.ttl_s = float(ttl_s)
        self.target = str(os.environ.get("RSI_TEST_TARGET") or "local").strip().lower()
        self.ssh_host = os.environ.get("RSI_TEST_SSH_HOST") or "anthony_wlsuser@192.168.5.13"
        self.ssh_port = str(os.environ.get("RSI_TEST_SSH_PORT") or "2222")
        self.ssh_dest = os.environ.get("RSI_TEST_SSH_DEST") or "~/aicivs"
        self._lock = threading.Lock()
        self._cache: Optional[Dict[str, Any]] = None
        self._cached_at = 0.0

    @property
    def source(self) -> str:
        return "wsl2" if self.target == "ssh" else "local"

    @property
    def label(self) -> str:
        return f"WSL2 练功房（{self.ssh_host}:{self.ssh_port}）" if self.target == "ssh" else "本机 admin 所在机器"

    def _command(self) -> list:
        if self.target == "ssh":
            remote = (f"cd {self.ssh_dest} && "
                      f".venv/bin/python scripts/rsi_perf_probe.py --json")
            return ["ssh", "-p", self.ssh_port, "-o", "BatchMode=yes",
                    "-o", "ConnectTimeout=6", self.ssh_host, remote]
        return [sys.executable, str(PROBE), "--json"]

    def _sample(self) -> Dict[str, Any]:
        try:
            proc = subprocess.run(self._command(), capture_output=True, text=True, timeout=12)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "PERF_PROBE_TIMEOUT"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or proc.stdout or "PROBE_FAILED").strip()[-300:]}
        lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
        for line in reversed(lines):
            try:
                metrics = json.loads(line)
            except json.JSONDecodeError:
                continue
            return {"ok": True, "metrics": metrics}
        return {"ok": False, "error": "PROBE_NO_JSON"}

    def collect(self, force: bool = False) -> Dict[str, Any]:
        """返回最新性能快照（TTL 内直接复用缓存）。"""
        with self._lock:
            now = time.time()
            if not force and self._cache is not None and (now - self._cached_at) < self.ttl_s:
                return self._cache
            payload = self._sample()
            result = {
                "source": self.source,
                "label": self.label,
                "sampled_at": datetime.now(timezone.utc).isoformat(),
                **payload,
            }
            self._cache, self._cached_at = result, now
            return result


_COLLECTOR: Optional[PerfCollector] = None
_COLLECTOR_LOCK = threading.Lock()


def get_collector() -> PerfCollector:
    """进程级单例（保证 TTL 缓存跨请求有效）。"""
    global _COLLECTOR
    with _COLLECTOR_LOCK:
        if _COLLECTOR is None:
            _COLLECTOR = PerfCollector()
        return _COLLECTOR
