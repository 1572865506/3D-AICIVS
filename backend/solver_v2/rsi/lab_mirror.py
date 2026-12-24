"""
练功房数据镜像（admin 后台内置后台线程）。

用途：
- 后台服务跑在 Mac，训练跑在 WSL2；若直读本机 `data/rsi`，页面永远停在旧数据。
- 本模块在**第一个 dashboard 请求**时惰性启动一个 daemon 线程，周期性调用
  `scripts/sync_lab_data.sh` 把练功房的 active_champion / live / train / snapshots /
  operators / models / 账本快照 同步到 `data/rsi_lab_mirror/`；
- 同步进程随服务器存活，不依赖外部 nohup，会话结束也不会丢。

输入/输出：
- 输入：环境变量 `RSI_LAB_DATA_DIR`（镜像目录）、`RSI_LAB_MIRROR_INTERVAL`（默认 5s）、
  `RSI_DISABLE_LAB_MIRROR=1`（关闭）
- 输出：镜像目录内容 + `.last_sync` 时间戳；线程内记录最近一次错误供诊断

被谁调用：
- backend/api/rsi_admin_api.py（build_rsi_dashboard 入口）
"""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SYNC_SCRIPT = PROJECT_ROOT / "scripts" / "sync_lab_data.sh"
DEFAULT_MIRROR = PROJECT_ROOT / "data" / "rsi_lab_mirror"

_lock = threading.Lock()
_started = False
_last: Dict[str, Optional[str]] = {"sync_at": None, "error": None}


def mirror_dir() -> Path:
    """镜像目录（与 start_admin.sh / 后台读取口径一致）。"""
    return Path(os.environ.get("RSI_LAB_DATA_DIR") or DEFAULT_MIRROR)


def _sync_once() -> None:
    mirror = mirror_dir()
    mirror.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["bash", str(SYNC_SCRIPT), "--mirror", str(mirror)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode == 0:
            _last["sync_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            _last["error"] = None
        else:
            _last["error"] = (proc.stderr or proc.stdout or "").strip()[-300:] or f"rc={proc.returncode}"
    except Exception as exc:  # noqa: BLE001 - 镜像失败不能影响后台其它功能
        _last["error"] = f"{type(exc).__name__}: {exc}"


def _loop(interval: float) -> None:
    while True:
        _sync_once()
        time.sleep(max(2.0, interval))


def start_if_needed() -> Dict[str, Optional[str]]:
    """幂等启动镜像线程（关闭开关：RSI_DISABLE_LAB_MIRROR=1）。"""
    global _started
    if str(os.environ.get("RSI_DISABLE_LAB_MIRROR") or "").strip().lower() in ("1", "true", "yes", "on"):
        return _last
    with _lock:
        if _started:
            return _last
        _started = True
    try:
        interval = float(os.environ.get("RSI_LAB_MIRROR_INTERVAL") or 5.0)
    except ValueError:
        interval = 5.0
    threading.Thread(target=_loop, args=(interval,), name="lab-mirror", daemon=True).start()
    return _last


def status() -> Dict[str, Optional[str]]:
    """供 /rsi/live 附带诊断：最近同步时间与错误。"""
    stamp = mirror_dir() / ".last_sync"
    file_ts = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else None
    return {"mirror_dir": str(mirror_dir()), "file_sync_at": file_ts, **_last}
