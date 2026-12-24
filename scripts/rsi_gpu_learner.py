"""
GPU 常驻训练器（Actor-Learner 异步解耦，练功房 RTX 3070 Ti 专用）。

用途：
- 监听 `data/rsi/selfplay/` 新增分片数，每累计 N 个新分片（默认 10）即调用
  `training.rsi_torch.train` 子进程训练 `pv_net_v4`（默认 epochs=40 / batch=512）；
- 训练完成后对比 `policy_acc`（升）与 `value_mae`（降）：优于上一代才把导出模型
  原子投递到 `data/rsi/pending_models/<model_id>.json`，由 CPU Actor（RSIDaemon）
  在周期末尾走 `gates.gate_decision()` 三道盲测门禁验收，天然与进化主流程解耦；
- SIGINT/SIGTERM 优雅退出；所有状态文件均为 `.tmp` + `os.replace` 原子写，
  任意时刻杀掉进程都不会留下半成品文件。

输入/输出：
- 输入：环境变量 `RSI_DATA_DIR` / `RSI_GPU_LEARNER_INTERVAL`（默认 60s）/
  `RSI_GPU_LEARNER_SHARDS`（默认 10）/ `RSI_GPU_LEARNER_EPOCHS`（默认 40）/
  `RSI_GPU_LEARNER_BATCH`（默认 512）/ `RSI_PV_MODEL_TYPE`（默认 pv_net_v4）
- 输出：`models/<id>.npz|.json`、`pending_models/<id>.json`、
  `reports/gpu_learner_state.json`、`reports/gpu_learner.log`

被谁调用：
- systemd / 手工常驻：`python -m scripts.rsi_gpu_learner`（`--once` 供单轮调试）
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_STOP = False


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return int(default)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _count_shards(selfplay_dir: Path, niches=None) -> int:
    if not selfplay_dir.exists():
        return 0
    allowed = {str(n) for n in niches} if niches else None
    shards = list(selfplay_dir.rglob("*.npz"))
    if allowed is None:
        return len(shards)
    return sum(1 for p in shards if p.parent.name in allowed)


def _read_train_niches(data_dir: Path):
    """读取 daemon 下发的训练白名单；文件缺失返回 None（不限制）。"""
    try:
        payload = _read_json(data_dir / "selfplay_train_niches.json")
    except Exception:  # noqa: BLE001
        return None
    niches = payload.get("niches")
    if niches is None:
        return None
    return [str(n) for n in niches if str(n).strip()]


def _count_samples(selfplay_dir: Path, niches=None) -> int:
    """累计样本数（按分片 npz 的 states 维度），用于 W6.1 样本门槛。"""
    import numpy as np

    allowed = {str(n) for n in niches} if niches else None
    total = 0
    for path in selfplay_dir.rglob("*.npz"):
        if allowed is not None and path.parent.name not in allowed:
            continue
        try:
            with np.load(path) as data:
                if "states" in data.files:
                    total += int(data["states"].shape[0])
        except Exception:  # noqa: BLE001 - 坏分片不计
            continue
    return total


def _avg_candidates(selfplay_dir: Path, niches=None, limit: int = 20):
    """最近分片的平均候选数（用于均匀猜测基线）。"""
    import numpy as np

    allowed = {str(n) for n in niches} if niches else None
    shards = [p for p in sorted(selfplay_dir.rglob("*.npz"))[-int(limit):]
              if allowed is None or p.parent.name in allowed]
    values = []
    for path in shards:
        try:
            with np.load(path) as data:
                if "mask" in data.files and len(data["mask"]):
                    values.append(float(data["mask"].sum(axis=1).mean()))
        except Exception:  # noqa: BLE001
            continue
    return (sum(values) / len(values)) if values else 1.0


def _collect_niches(selfplay_dir: Path) -> list:
    """从最近 10 个 gen 目录收集本批分片覆盖的 Niche（供门禁限定场景）。"""
    try:
        from backend.solver_v2.rsi.genome import NICHES

        gens = sorted(p for p in selfplay_dir.iterdir() if p.is_dir())[-10:]
        found = {child.name for gen in gens for child in gen.iterdir() if child.is_dir()}
        return [n for n in NICHES if n in found]
    except Exception:  # noqa: BLE001 - 仅影响门禁场景筛选，不阻断训练
        return []


def _improved(state: Dict[str, Any], acc: Optional[float], mae: Optional[float],
              uniform_baseline: Optional[float] = None) -> bool:
    best = state.get("best") or {}
    # W6.1：必须超过「均匀猜测基线 × RSI_PV_UNIFORM_MULT」才允许进入门禁
    if acc is not None and uniform_baseline is not None:
        mult = _env_int("RSI_PV_UNIFORM_MULT", 2)
        if float(acc) < float(uniform_baseline) * max(1, mult):
            return False
    if not best or best.get("policy_acc") is None:
        return acc is not None
    if acc is not None and float(acc) > float(best["policy_acc"]) + 1e-6:
        return True
    if mae is not None and best.get("value_mae") is not None and float(mae) < float(best["value_mae"]) - 1e-6:
        return True
    return False


def _log(log_path: Path, message: str) -> None:
    line = f"[{_utc_now()}] {message}"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def _train_once(data_dir: Path, model_id: str, args: argparse.Namespace, niches=None) -> int:
    """同步跑一次训练子进程（GPU 训练本身不阻塞 CPU daemon）。"""
    progress = data_dir / "reports" / "train_progress.json"
    log_path = data_dir / "reports" / "gpu_learner_train.log"
    cmd = [
        sys.executable, "-m", "training.rsi_torch.train",
        "--data", str(data_dir / "selfplay"), "--out", str(data_dir / "models"),
        "--epochs", str(int(args.epochs)), "--batch", str(int(args.batch)),
        "--model-type", str(args.model_type), "--model-id", model_id,
        "--progress", str(progress),
        "--replay-generations", str(int(args.replay)),
    ]
    if niches:
        cmd += ["--niches", ",".join(str(n) for n in niches)]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n=== {_utc_now()} {' '.join(cmd)}\n")
        proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), stdout=fh,
                              stderr=subprocess.STDOUT, text=True)
    return int(proc.returncode)


def run(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    selfplay_dir = data_dir / "selfplay"
    models_dir = data_dir / "models"
    pending_dir = data_dir / "pending_models"
    reports = data_dir / "reports"
    state_path = reports / "gpu_learner_state.json"
    log_path = reports / "gpu_learner.log"
    state = _read_json(state_path)
    if "last_shard_count" not in state:
        state["last_shard_count"] = _count_shards(selfplay_dir)
        _atomic_write_json(state_path, state)
    _log(log_path, f"GPU learner 启动 pid={os.getpid()} data={data_dir} "
                   f"已见分片={state['last_shard_count']}")

    while not _STOP:
        niches = _read_train_niches(data_dir)
        if niches is not None and not niches:
            _log(log_path, "训练白名单为空（W6.1：只采样不训练），等待配置")
            if args.once:
                break
            _STOP_WAIT(args.interval)
            continue
        count = _count_shards(selfplay_dir, niches)
        new_shards = int(count) - int(state.get("last_shard_count") or 0)
        if new_shards < int(args.shards):
            if args.once:
                break
            _STOP_WAIT(args.interval)
            continue
        min_samples = _env_int("RSI_PV_MIN_SAMPLES", 20000)
        total_samples = _count_samples(selfplay_dir, niches)
        if total_samples < min_samples:
            _log(log_path, f"样本数 {total_samples} < 门槛 {min_samples}，暂不训练（继续采样）")
            state["last_shard_count"] = count
            state["updated_at"] = _utc_now()
            _atomic_write_json(state_path, state)
            if args.once:
                break
            _STOP_WAIT(args.interval)
            continue
        model_id = f"{args.model_type}_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        _log(log_path, f"检测到 {new_shards} 个新分片、样本 {total_samples}，开始训练 {model_id}")
        rc = _train_once(data_dir, model_id, args, niches)
        progress = _read_json(reports / "train_progress.json")
        if rc != 0 or str(progress.get("status")) != "done":
            _log(log_path, f"训练失败 rc={rc}，保留分片计数下轮重试")
            if args.once:
                break
            _STOP_WAIT(args.interval)
            continue
        metrics = {k: progress.get(k) for k in ("policy_acc", "value_mae", "val_loss", "samples")}
        exported = _read_json(models_dir / f"{model_id}.json")
        npz_path = Path(str(exported.get("npz_path") or ""))
        if not exported or not npz_path.exists():
            _log(log_path, f"导出缺失（{model_id}），跳过投递")
        elif _improved(state, metrics.get("policy_acc"), metrics.get("value_mae"),
                       uniform_baseline=(1.0 / max(2.0, _avg_candidates(selfplay_dir, niches)))):
            payload = dict(exported)
            payload.update({
                "metrics": metrics,
                "source": "gpu_learner",
                "requested_at": _utc_now(),
                "niches": _collect_niches(selfplay_dir),
            })
            _atomic_write_json(pending_dir / f"{model_id}.json", payload)
            state["best"] = {"policy_acc": metrics.get("policy_acc"),
                             "value_mae": metrics.get("value_mae")}
            state["last_model_id"] = model_id
            _log(log_path, f"指标提升，已投递 pending_models/{model_id}.json")
        else:
            _log(log_path, f"指标未提升（acc={metrics.get('policy_acc')} "
                           f"mae={metrics.get('value_mae')}），跳过投递")
        state["last_shard_count"] = count
        state["updated_at"] = _utc_now()
        _atomic_write_json(state_path, state)
        if args.once:
            break
    _log(log_path, "GPU learner 退出")
    return 0


def _STOP_WAIT(seconds: int) -> None:  # noqa: N802 - 与停止标志同族命名
    """分段睡眠，保证 SIGTERM 能在 1s 内响应。"""
    deadline = time.time() + max(1, int(seconds))
    while not _STOP and time.time() < deadline:
        time.sleep(1.0)


def _install_signal_handlers() -> None:
    def _handler(signum, frame):  # noqa: ANN001, ARG001
        global _STOP
        _STOP = True
        print(f"收到信号 {signum}，准备优雅退出", flush=True)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="RSI GPU 常驻训练器（Actor-Learner）")
    parser.add_argument("--data-dir", default=os.environ.get("RSI_DATA_DIR")
                        or str(PROJECT_ROOT / "data" / "rsi"))
    parser.add_argument("--interval", type=int, default=_env_int("RSI_GPU_LEARNER_INTERVAL", 60))
    parser.add_argument("--shards", type=int, default=_env_int("RSI_GPU_LEARNER_SHARDS", 10))
    parser.add_argument("--epochs", type=int, default=_env_int("RSI_GPU_LEARNER_EPOCHS", 40))
    parser.add_argument("--batch", type=int, default=_env_int("RSI_GPU_LEARNER_BATCH", 512))
    parser.add_argument("--replay", type=int, default=_env_int("RSI_PV_REPLAY_SHARDS", 3))
    parser.add_argument("--model-type", default=os.environ.get("RSI_PV_MODEL_TYPE", "pv_net_v4"),
                        choices=("pv_net_v3", "pv_net_v4"))
    parser.add_argument("--once", action="store_true", help="训练一轮后退出（调试用）")
    args = parser.parse_args(argv)
    _install_signal_handlers()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
