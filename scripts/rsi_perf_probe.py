#!/usr/bin/env python3
"""
练功房实时性能探针（供 admin 后台轮询，也可单独 `--watch` 观察）。

用途：
- 采集 WSL2/Linux 目标机的实时负载：总 CPU% + 每核 CPU%、内存、GPU（利用率/显存/温度/功耗，
  优先走 `/usr/lib/wsl/lib/nvidia-smi`）、磁盘水位、load average、进程数；
- 附带 RSI 运行态：daemon 心跳（周期/状态）、历史报告数、最近一次测试结果、算子/快照数量；
- 支持 `--json`（一次性，供后端 ssh 调用）与 `--watch`（NDJSON 流，供终端直接看）。

输入/输出：
- 输入：`--json` / `--watch --interval N` / `--data-dir`
- 输出：单行 JSON 指标（一次性）或逐行 JSON（流式）

被谁调用：
- backend/solver_v2/rsi/perf_probe.py（admin `/rsi/perf` 接口，ssh 到练功房执行）
- 手工：`python scripts/rsi_perf_probe.py --watch`
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NVIDIA_CANDIDATES = ("/usr/lib/wsl/lib/nvidia-smi", "/usr/bin/nvidia-smi", "nvidia-smi")


def _read_cpu_times() -> Dict[str, List[int]]:
    """读取 /proc/stat 的 CPU 累计时间片（total/各核）。"""
    out: Dict[str, List[int]] = {}
    try:
        with open("/proc/stat", encoding="utf-8") as fh:
            for line in fh:
                if not line.startswith("cpu"):
                    continue
                parts = line.split()
                key = parts[0]
                if not (key == "cpu" or key[3:].isdigit()):
                    continue
                fields = [int(x) for x in parts[1:]]
                idle = fields[3] + (fields[4] if len(fields) > 4 else 0)  # idle + iowait
                total = sum(fields)
                out[key] = [total, idle]
    except Exception:
        pass
    return out


def _cpu_delta(prev: Dict[str, List[int]], cur: Dict[str, List[int]]) -> Dict[str, Any]:
    """用两次采样求 CPU 利用率（总 + 每核）。"""
    cores: List[float] = []
    total_pct = 0.0
    for key, (total, idle) in cur.items():
        if key not in prev:
            continue
        d_total = total - prev[key][0]
        d_idle = idle - prev[key][1]
        pct = 0.0 if d_total <= 0 else max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))
        if key == "cpu":
            total_pct = round(pct, 1)
        else:
            cores.append(round(pct, 1))
    return {"total_pct": total_pct, "cores": cores}


def _memory() -> Dict[str, Any]:
    """读取 /proc/meminfo 计算内存占用。"""
    info: Dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1])
    except Exception:
        return {"total_gb": 0.0, "used_gb": 0.0, "used_pct": 0.0}
    total = info.get("MemTotal", 0) / 1024.0 / 1024.0
    avail = info.get("MemAvailable", info.get("MemFree", 0)) / 1024.0 / 1024.0
    used = max(0.0, total - avail)
    return {
        "total_gb": round(total, 2),
        "used_gb": round(used, 2),
        "used_pct": round(used / total * 100.0, 1) if total > 0 else 0.0,
    }


def _gpu() -> Optional[Dict[str, Any]]:
    """通过 nvidia-smi 读取 GPU 实时指标；无 GPU/驱动时返回 None。"""
    query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit"
    for candidate in NVIDIA_CANDIDATES:
        try:
            proc = subprocess.run(
                [candidate, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=6,
            )
        except Exception:
            continue
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        first = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        if len(parts) < 5:
            continue

        def _num(idx: int) -> Optional[float]:
            try:
                return float(parts[idx])
            except (ValueError, IndexError):
                return None

        return {
            "name": parts[0],
            "util_pct": _num(1),
            "mem_used_mb": _num(2),
            "mem_total_mb": _num(3),
            "temp_c": _num(4),
            "power_w": _num(5),
            "power_limit_w": _num(6),
        }
    return None


def _rsi_state(data_dir: Path) -> Dict[str, Any]:
    """汇总 RSI 运行态（daemon 心跳 / 报告数 / 最近结果 / 算子与快照数）。"""
    out: Dict[str, Any] = {"daemon": None, "reports": 0, "last_run": None,
                           "operators": 0, "snapshots": 0}
    try:
        state_path = data_dir / "daemon" / "state.json"
        if state_path.exists():
            st = json.loads(state_path.read_text(encoding="utf-8"))
            out["daemon"] = {
                "cycle": st.get("cycle", 0),
                "status": st.get("status"),
                "last_niche": st.get("last_niche"),
                "updated_at": st.get("updated_at"),
            }
        reports_dir = data_dir / "reports"
        if reports_dir.exists():
            runs = sorted([d for d in reports_dir.iterdir() if d.is_dir()],
                          key=lambda d: d.stat().st_mtime, reverse=True)
            out["reports"] = len(runs)
            if runs:
                summary = runs[0] / "summary.json"
                if summary.exists():
                    s = json.loads(summary.read_text(encoding="utf-8"))
                    out["last_run"] = {
                        "run_id": s.get("run_id") or runs[0].name,
                        "profile": s.get("profile"),
                        "passed": s.get("passed"), "failed": s.get("failed"),
                        "seconds": s.get("seconds"),
                    }
        ops = data_dir / "operators"
        if ops.exists():
            out["operators"] = len(list(ops.rglob("*.py")))
        snaps = data_dir / "snapshots"
        if snaps.exists():
            out["snapshots"] = len(list(snaps.glob("*.json")))
    except Exception:
        pass
    return out


def sample(data_dir: Path, interval_s: float = 0.25) -> Dict[str, Any]:
    """采样一次完整指标（CPU 需两次采样求差，故内部 sleep interval_s）。"""
    prev = _read_cpu_times()
    time.sleep(max(0.05, float(interval_s)))
    cur = _read_cpu_times()
    cpu = _cpu_delta(prev, cur)
    cpu["count"] = len(cpu["cores"]) or (os.cpu_count() or 1)
    try:
        cpu["load"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        cpu["load"] = [0.0, 0.0, 0.0]
    try:
        procs = len([p for p in os.listdir("/proc") if p.isdigit()])
    except Exception:
        procs = 0
    disk = {"free_gb": 0.0, "total_gb": 0.0, "used_pct": 0.0}
    try:
        usage = shutil.disk_usage(str(data_dir if data_dir.exists() else Path("/")))
        disk = {
            "free_gb": round(usage.free / 1024 ** 3, 1),
            "total_gb": round(usage.total / 1024 ** 3, 1),
            "used_pct": round(usage.used / usage.total * 100.0, 1),
        }
    except Exception:
        pass
    return {
        "ok": True,
        "host": os.uname().nodename if hasattr(os, "uname") else "unknown",
        "ts": datetime.now(timezone.utc).isoformat(),
        "cpu": cpu,
        "mem": _memory(),
        "gpu": _gpu(),
        "disk": disk,
        "procs": procs,
        "rsi": _rsi_state(data_dir),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="练功房实时性能探针")
    parser.add_argument("--json", action="store_true", help="输出单行 JSON 后退出")
    parser.add_argument("--watch", action="store_true", help="持续输出 NDJSON")
    parser.add_argument("--interval", type=float, default=2.0, help="watch 采样间隔秒")
    parser.add_argument("--data-dir", default=os.environ.get("RSI_DATA_DIR") or str(PROJECT_ROOT / "data" / "rsi"))
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    if args.watch:
        try:
            while True:
                print(json.dumps(sample(data_dir), ensure_ascii=False), flush=True)
                time.sleep(max(0.5, args.interval))
        except KeyboardInterrupt:
            return 0
    print(json.dumps(sample(data_dir), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
