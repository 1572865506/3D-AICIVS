"""
练功房实时遥测（daemon / 自博弈 / 训练 的「非黑盒」心跳）。

用途：
- 把「现在在干什么、干到哪一步」写成 `data/rsi/daemon/live.json`，供 admin 后台 2 秒轮询；
- 覆盖整条流水线：挖题 → CMA-ES（逐代）→ GP（逐代）→ 自博弈采样（逐题）→ GPU 训练（逐 epoch）
  → 三门禁 → 旗舰审计；
- 训练侧单独写 `data/rsi/reports/train_progress.json`（由 train.py 直接落盘，父进程不再截胡 stdout）。

输入/输出：
- 输入：`data_dir`、阶段名、进度百分比、任意明细字典
- 输出：原子写入的 JSON 文件（读方永远不会读到半个文件）

被谁调用：
- backend/solver_v2/rsi/daemon.py、selfplay_loop.py、training/rsi_torch/train.py、rsi_admin_api.py
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

PHASES = ("mine", "cmaes", "gp", "selfplay", "train", "gate", "audit")
PHASE_LABELS = {
    "idle": "空闲",
    "mine": "对抗挖题",
    "cmaes": "CMA-ES 参数进化",
    "gp": "策略积木 GP",
    "selfplay": "自博弈采样",
    "train": "Policy-Value 训练",
    "gate": "三道盲测门禁",
    "audit": "旗舰审计",
    "cycle_done": "周期完成",
}
# 阶段在整个周期里的起止百分比（用于总进度条）
PHASE_SPAN = {
    "mine": (0.0, 15.0),
    "cmaes": (15.0, 40.0),
    "gp": (40.0, 62.0),
    "selfplay": (62.0, 80.0),
    "train": (80.0, 93.0),
    "gate": (93.0, 98.0),
    "audit": (98.0, 100.0),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def live_path(data_dir: Path) -> Path:
    return Path(data_dir) / "daemon" / "live.json"


def train_progress_path(data_dir: Path) -> Path:
    return Path(data_dir) / "reports" / "train_progress.json"


def _atomic_write(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def span_pct(phase: str, frac: float = 0.0) -> float:
    """把「阶段内百分比」换算成「整周期百分比」。"""
    lo, hi = PHASE_SPAN.get(phase, (0.0, 100.0))
    frac = max(0.0, min(1.0, float(frac)))
    return round(lo + (hi - lo) * frac, 1)


def write_live(
    data_dir: Path,
    *,
    phase: str,
    frac: float = 0.0,
    cycle: Optional[int] = None,
    niche: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    status: str = "running",
) -> Dict[str, Any]:
    """写入一次心跳（合并已有字段，避免丢 cycle/niche）。"""
    path = live_path(data_dir)
    prev: Dict[str, Any] = {}
    if path.exists():
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    payload = {
        "status": status,
        "phase": phase,
        "phase_label": PHASE_LABELS.get(phase, phase),
        "phase_pct": round(max(0.0, min(1.0, float(frac))) * 100.0, 1),
        "pct": span_pct(phase, frac),
        "cycle": int(cycle if cycle is not None else prev.get("cycle", 0)),
        "niche": niche if niche is not None else prev.get("niche"),
        "detail": detail or {},
        "pid": os.getpid(),
        "updated_at": _now(),
        "phase_started_at": prev.get("phase_started_at") if prev.get("phase") == phase else _now(),
    }
    if prev.get("cycle") != payload["cycle"] or prev.get("phase") != phase:
        payload["cycle_started_at"] = prev.get("cycle_started_at") if prev.get("cycle") == payload["cycle"] else _now()
        payload["phase_started_at"] = _now()
    else:
        payload["cycle_started_at"] = prev.get("cycle_started_at") or _now()
    _atomic_write(path, payload)
    return payload


def read_live(data_dir: Path) -> Dict[str, Any]:
    """读取当前心跳；文件缺失或损坏时返回 idle 结构。"""
    path = live_path(data_dir)
    if not path.exists():
        return {"status": "idle", "phase": "idle", "phase_label": PHASE_LABELS["idle"], "pct": 0.0,
                "cycle": 0, "niche": None, "detail": {}, "updated_at": None}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"status": "unknown", "phase": "unknown", "phase_label": "读取失败", "pct": 0.0,
                "cycle": 0, "niche": None, "detail": {}, "updated_at": None}


def write_train_progress(data_dir: Path, **payload: Any) -> None:
    """训练侧逐 epoch 心跳（train.py 直接调用）。"""
    _atomic_write(train_progress_path(data_dir), {"updated_at": _now(), **payload})


def read_train_progress(data_dir: Path) -> Optional[Dict[str, Any]]:
    path = train_progress_path(data_dir)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
