"""
自博弈 → 训练 → 导出 → 三道门禁 → 晋升 的闭环编排（Expert Iteration）。

用途：
- 单场景闭环：CPU 教师自博弈采样 → （有 GPU 时）子进程训练 PolicyValueNet →
  导出 `.npz`（含 SHA-256）→ 以 `policy_id` 绑定基因组跑 dev/val/frozen_v2 门禁 →
  通过则晋升快照，下一代网络即新教师；
- 无 torch / 无 CUDA 时自动降级：只采样 + 报告，不训练不晋升（Mac 端安全默认）；
- 供 7×24 daemon 每周期调用，故障不中断挂机。

输入/输出：
- 输入：archive / registry / ledger、niche、采样与训练预算
- 输出：闭环战报（采样统计、训练结果、导出模型 ID、门禁明细、晋升快照）

被谁调用：
- backend/solver_v2/rsi/daemon.py、scripts/rsi_offline_cli.py、tests/
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, Optional, Sequence

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import PROJECT_ROOT, verify_constitution_integrity
from backend.solver_v2.rsi.curriculum import load_cases_for_niche
from backend.solver_v2.rsi.scheduler_stats import should_skip_phase
from backend.solver_v2.rsi.daemon_live import read_train_progress, write_live, write_train_progress
from backend.solver_v2.rsi.distiller import ValueDistiller
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.offline_config import OfflineConfig
from datetime import datetime, timezone
import shutil

from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.selfplay import SelfPlaySampler
from backend.solver_v2.rsi.pending_accept import (  # noqa: F401 - 兼容历史导入路径
    _load_prev_gated,
    _model_improved,
    accept_pending_models,
)


def _torch_available() -> bool:
    try:
        return importlib.util.find_spec("torch") is not None
    except Exception:
        return False


def _prune_old_models(models_dir: Path, keep: int = 20) -> None:
    """只保留最近 N 份 pv_net 权重（T9）。

    保护集合 = 当前激活冠军引用 + 最近 10 个快照引用（不再把最近 300 条账本的 op_id 全保护）；
    被清理的文件先移到 `models/_trash/`，3 天后再删，便于回滚。
    """
    import shutil
    import time as _time
    try:
        data_dir = models_dir.parent
        protected = set()
        refs = [data_dir / "active_champion.json"]
        snaps = sorted((data_dir / "snapshots").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:10]
        refs.extend(snaps)
        for path in refs:
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for elite in (state.get("elites") or {}).values():
                ops = (elite.get("genome") or {}).get("operators") or {}
                for key in ("policy_id", "value_pruner_id"):
                    if ops.get(key):
                        protected.add(str(ops[key]))
        trash = models_dir / "_trash"
        trash.mkdir(parents=True, exist_ok=True)
        stems = sorted({p.stem for p in models_dir.glob("pv_net_v[34]_20[0-9][0-9][0-9][0-9][0-9][0-9]_*")
                        if p.suffix == ".npz"},
                       key=lambda s: (models_dir / f"{s}.npz").stat().st_mtime, reverse=True)
        for stem in stems[keep:]:
            if stem in protected:
                continue
            for ext in (".npz", ".json", ".pt"):
                src = models_dir / f"{stem}{ext}"
                if src.exists():
                    shutil.move(str(src), str(trash / src.name))
        cutoff = _time.time() - 3 * 86400
        for old in trash.glob("*"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _latest_policy_model(models_dir: Path) -> Optional[str]:
    """在导出目录中挑选最新的 pv_net_v3/v4 模型 ID。"""
    candidates = []
    for path in Path(models_dir).glob("pv_net_v*.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if str(meta.get("model_type")) in ("pv_net_v3", "pv_net_v4"):
            candidates.append((str(meta.get("created_at") or ""), path.stem))
    if not candidates:
        return None
    candidates.sort()
    return candidates[-1][1]


def write_train_niches(data_dir: Path, niches: Optional[Sequence[str]]) -> Path:
    """原子写入训练白名单控制文件；None 表示不限制（兼容旧行为）。"""
    path = Path(data_dir) / "selfplay_train_niches.json"
    payload = {"niches": list(niches) if niches is not None else None,
               "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _selfplay_sample_stats(selfplay_dir: Path, niches: Optional[Sequence[str]] = None) -> tuple[int, Optional[float]]:
    """统计指定场景分片的总样本数与平均候选动作数（用于 W6.1 门控）。"""
    import numpy as np

    allowed = set(niches) if niches is not None else None
    total_samples = 0
    cand_counts: List[float] = []
    for path in Path(selfplay_dir).rglob("*.npz"):
        if allowed is not None and path.parent.name not in allowed:
            continue
        try:
            with np.load(path) as data:
                if "labels" in data:
                    total_samples += int(len(data["labels"]))
                if "mask" in data and len(data["mask"]):
                    cand_counts.append(float(data["mask"].sum(axis=1).mean()))
        except Exception:
            continue
    avg_cands = (sum(cand_counts) / len(cand_counts)) if cand_counts else None
    return total_samples, avg_cands


def run_selfplay_cycle(
    archive: MAPElitesArchive,
    registry: OperatorRegistry,
    ledger: RSILedger,
    *,
    niche: str,
    niches: Optional[Sequence[str]] = None,
    max_steps: int = 12000,
    cases: int = 1,
    enable_training: bool = True,
    temperature: float = 0.5,
    max_samples: int = 64,
    epochs: int = 6,
    sample_round: Optional[int] = None,
    train_every: int = 0,
    workers: Optional[int] = None,
    train_timeout_s: float = 1800.0,
    auto_promote: bool = True,
    async_train: bool = False,
    train_niches: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """执行一次完整闭环；任何阶段失败都返回结构化原因而不抛异常。

    async_train=True 时本函数只负责 CPU 采样落盘，训练由 `scripts/rsi_gpu_learner.py`
    异步完成，周期末尾由 daemon 调 `accept_pending_models()` 走门禁验收。
    """
    verify_constitution_integrity()
    data_dir = Path(registry.data_dir)
    models_dir = data_dir / "models"
    targets = [n for n in (niches or [niche]) if n]
    report: Dict[str, Any] = {"niche": targets[0], "niches": targets, "training": None, "promotion": None}
    # W6.1：训练白名单写入控制文件（GPU learner 读取）；空列表或无命中场景 = 只采样不训练
    write_train_niches(data_dir, train_niches)
    train_targets = list(targets)
    if train_niches is not None:
        allowed_set = set(train_niches)
        train_targets = [t for t in targets if t in allowed_set]
        if not train_targets:
            enable_training = False

    sampler = SelfPlaySampler(OfflineConfig(data_dir=data_dir), workers=workers)
    per_niche: Dict[str, Any] = {}
    total_targets = max(1, len(targets))
    for t_idx, target in enumerate(targets, 1):
        genome = archive.get_genome_for_niche(target)
        cases_list = load_cases_for_niche("dev", target, limit=max(1, int(cases)), ledger=ledger)
        per_niche[target] = sampler.sample(
            target, cases_list, genome,
            max_steps=max_steps, temperature=temperature, max_samples=max_samples,
            generation_tag=genome.generation + 1, shard_tag=sample_round,
            seed=42 + (sample_round or genome.generation),
            progress_cb=lambda frac, msg, i=t_idx: write_live(
                data_dir, phase="selfplay", frac=((i - 1) + frac) / total_targets,
                niche=target, detail={"msg": msg},
            ),
        )
    report["per_niche"] = per_niche
    report["sampling"] = per_niche[targets[0]]
    report["sampling"]["total_samples"] = sum(int(v.get("samples") or 0) for v in per_niche.values())
    if report["sampling"]["total_samples"] <= 0:
        report["reason"] = "NO_SAMPLES"
        return report

    if async_train:
        report["training"] = {"skipped": "ASYNC_LEARNER"}
        write_live(data_dir, phase="selfplay", frac=1.0, niche=targets[0],
                   detail={"msg": "异步训练模式：样本已落盘，等待 GPU learner 投递模型"})
        return report

    if not enable_training:
        report["training"] = {"skipped": "TRAINING_DISABLED"}
        return report
    if not _torch_available():
        report["training"] = {"skipped": "TORCH_NOT_INSTALLED"}
        return report

    min_samples = int(os.environ.get("RSI_PV_MIN_SAMPLES") or 20000)
    total_samples, avg_cands = _selfplay_sample_stats(data_dir / "selfplay", train_targets)
    if total_samples < min_samples:
        report["training"] = {
            "skipped": "MIN_SAMPLES_NOT_MET",
            "samples": total_samples,
            "min_samples": min_samples,
        }
        return report

    # 批量训练：默认每 5 个周期训一次，用累积回放样本一次性喂饱 GPU
    every = int(train_every or os.environ.get("RSI_TRAIN_EVERY_N_CYCLES") or 1)
    if sample_round is not None and every > 1 and int(sample_round) % every != 0:
        wait_cycles = every - (int(sample_round) % every)
        write_live(data_dir, phase="train", frac=1.0, niche=targets[0],
                   detail={"msg": f"样本累积中：每 {every} 周期训练一次，还有 {wait_cycles} 个周期"})
        prev = read_train_progress(data_dir) or {}
        write_train_progress(
            data_dir, status="waiting", msg=f"样本累积中（每 {every} 周期批量训练一次）",
            epoch=prev.get("epoch"), epochs=prev.get("epochs"),
            samples=prev.get("samples"), shards=prev.get("shards"),
            val_loss=prev.get("val_loss"), policy_acc=prev.get("policy_acc"),
            device=prev.get("device"), history=prev.get("history"),
        )
        report["training"] = {"skipped": "BATCH_WAIT", "every": every, "wait_cycles": wait_cycles}
        return report

    model_type = str(os.environ.get("RSI_PV_MODEL_TYPE") or "pv_net_v4")
    model_id = f"{model_type}_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    progress_file = data_dir / "reports" / "train_progress.json"
    log_file = data_dir / "reports" / "train_console.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "training.rsi_torch.train",
        "--data", str(data_dir / "selfplay"), "--out", str(models_dir),
        "--epochs", str(int(os.environ.get("RSI_TRAIN_EPOCHS") or max(epochs, 20))),
        "--batch", str(int(os.environ.get("RSI_TRAIN_BATCH") or 256)),
        "--patience", str(int(os.environ.get("RSI_TRAIN_PATIENCE") or 4)),
        "--seed", "42", "--progress", str(progress_file),
        "--model-type", model_type,
        "--replay-generations", str(int(os.environ.get("RSI_PV_REPLAY_SHARDS")
                                        or os.environ.get("RSI_TRAIN_REPLAY_GENERATIONS") or 500)),
        "--model-id", model_id,
    ]
    write_live(data_dir, phase="train", frac=0.0, niche=targets[0], detail={"msg": "训练启动"})
    try:
        with log_file.open("a", encoding="utf-8") as log_fh:
            proc = subprocess.Popen(cmd, cwd=str(PROJECT_ROOT), stdout=log_fh,
                                    stderr=subprocess.STDOUT, text=True)
            deadline = time.time() + float(train_timeout_s)
            while proc.poll() is None:
                tp = read_train_progress(data_dir) or {}
                if tp.get("epochs"):
                    write_live(data_dir, phase="train",
                               frac=float(tp.get("epoch", 0)) / max(1, int(tp["epochs"])),
                               niche=targets[0],
                               detail={"epoch": tp.get("epoch"), "epochs": tp.get("epochs"),
                                       "val_loss": tp.get("val_loss"),
                                       "policy_acc": tp.get("policy_acc"),
                                       "device": tp.get("device")})
                if time.time() > deadline:
                    proc.kill()
                    report["training"] = {"ok": False, "error": "TRAIN_TIMEOUT"}
                    return report
                time.sleep(1.5)
            rc = proc.returncode
    except Exception as exc:  # noqa: BLE001
        report["training"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return report
    if rc != 0:
        tail = log_file.read_text(encoding="utf-8", errors="ignore")[-2000:] if log_file.exists() else ""
        report["training"] = {"ok": False, "error": tail or "TRAIN_FAILED"}
        return report
    exported = _latest_policy_model(models_dir)
    model_id = exported or model_id
    report["training"] = {"ok": True, "model_id": model_id}
    _prune_old_models(models_dir, keep=20)
    if not model_id:
        report["reason"] = "NO_EXPORTED_MODEL"
        return report

    if not auto_promote:
        report["promotion"] = {"skipped": "AUTO_PROMOTE_DISABLED"}
        return report
    # T8：过拟合与"无进步模型"直接跳过门禁，省算力
    final = read_train_progress(data_dir) or {}
    val_gap = float(final.get("train_val_gap") or 0.0)
    max_gap = float(os.environ.get("RSI_TRAIN_VAL_GAP_MAX") or 15.0)
    prev_path = data_dir / "reports" / "last_gated_model.json"
    prev = _load_prev_gated(prev_path)
    acc, mae = final.get("policy_acc"), final.get("value_mae")
    if acc is not None and avg_cands is not None:
        uniform_baseline = 1.0 / max(2.0, float(avg_cands))
        mult = max(1, int(os.environ.get("RSI_PV_UNIFORM_MULT") or 2))
        if float(acc) < uniform_baseline * mult:
            report["promotion"] = {
                "skipped": "BELOW_UNIFORM_BASELINE",
                "policy_acc": acc,
                "uniform_baseline": round(uniform_baseline, 6),
                "mult": mult,
            }
            return report
    improved = _model_improved(prev, acc, mae)
    if val_gap > max_gap:
        report["promotion"] = {"skipped": "OVERFIT_SKIP", "train_val_gap": val_gap}
        write_live(data_dir, phase="gate", frac=1.0, niche=targets[0],
                   detail={"msg": f"跳过门禁：train/val gap {val_gap:.1f} > {max_gap:.0f}"})
        return report
    if prev.get("model_id") and not improved:
        report["promotion"] = {"skipped": "NO_MODEL_GAIN", "prev": prev.get("model_id")}
        write_live(data_dir, phase="gate", frac=1.0, niche=targets[0],
                   detail={"msg": "跳过门禁：模型指标未超过上一个已评测模型"})
        return report
    write_live(data_dir, phase="gate", frac=0.0, niche=targets[0], detail={"msg": "三道盲测门禁"})
    distiller = ValueDistiller(archive, registry, ledger, data_dir=data_dir)
    if should_skip_phase(ledger, targets[0], "distill"):
        report["promotion"] = {"skipped": "COOLDOWN"}
        return report
    report["promotion"] = distiller.evaluate_and_promote_pruner(
        model_id,
        niches=tuple(targets),
        max_steps=max_steps,
        bind_field="policy_id",
    )
    return report
