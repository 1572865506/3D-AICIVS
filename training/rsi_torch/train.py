"""
Policy-Value 网络训练脚本（CUDA + AMP，PC 练功房专用）。

用途：
- 读取 `data/rsi/selfplay/gen_*` 分片，训练 `PolicyValueNet`：
  损失 = 策略交叉熵（含 mask）+ λ·价值 MSE + L2 正则；
- 8GB 显存下自适应 batch（OOM 自动减半）、早停、固定种子可复现；
- 训练完成后调用 `export.py` 导出 `.npz` + `.json`（含 SHA-256）供 Mac 端 NumPy 推理。

输入/输出：
- 输入：selfplay 目录、训练超参
- 输出：`models/pv_net_v3_gen{N}.pt` 检查点 + `.npz` / `.json` 导出物 + 指标 JSON

被谁调用：
- backend/solver_v2/rsi/selfplay_loop.py（子进程调用）、手工命令行
"""
import argparse
import json
import math
import os
from pathlib import Path
import sys
from typing import Dict, Optional

import numpy as np
import torch
import torch.nn.functional as F

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from training.rsi_torch.dataset import (  # noqa: E402
    compute_normalization, iterate_batches, list_shards, load_shards, split_indices,
)
from training.rsi_torch.model import PolicyValueNet  # noqa: E402
from backend.solver_v2.rsi.features_v2 import STATE_DIM, STATE_DIM_V4  # noqa: E402


def _write_progress(path: Path, payload: Dict[str, object]) -> None:
    """原子写训练进度（供 admin 工作台实时读取，父进程也会轮询它转发心跳）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _evaluate(model: PolicyValueNet, batch: Dict[str, np.ndarray], indices: np.ndarray,
              device: str, batch_size: int, value_weight: float) -> Dict[str, float]:
    """在验证集上计算策略准确率、价值 MAE 与总损失。"""
    model.eval()
    total, count = 0.0, 0
    correct, value_abs = 0, 0.0
    with torch.no_grad():
        for chunk in iterate_batches(batch, indices, batch_size, device, shuffle=False):
            logits, value = model(chunk["state"], chunk["actions"], chunk["mask"])
            ce = F.cross_entropy(logits, chunk["labels"])
            mse = F.mse_loss(value, chunk["returns"])
            total += float((ce + value_weight * mse).item()) * len(chunk["labels"])
            count += len(chunk["labels"])
            correct += int((logits.argmax(dim=-1) == chunk["labels"]).sum().item())
            value_abs += float((value - chunk["returns"]).abs().sum().item())
    return {
        "loss": round(total / max(1, count), 6),
        "policy_acc": round(correct / max(1, count), 6),
        "value_mae": round(value_abs / max(1, count), 6),
        "samples": count,
    }


def train(
    data_dir: Path,
    out_dir: Path,
    *,
    epochs: int = 8,
    batch_size: int = 512,
    lr: float = 1e-3,
    value_weight: float = 0.5,
    l2: float = 1e-4,
    val_ratio: float = 0.15,
    patience: int = 2,
    replay_generations: int = 3,
    seed: int = 42,
    device: Optional[str] = None,
    progress_path: Optional[Path] = None,
    model_type: str = "pv_net_v4",
    hidden: int = 64,
    value_hidden: int = 32,
) -> Dict[str, object]:
    """执行完整训练闭环并返回指标；无可用分片时抛出明确错误。"""
    torch.manual_seed(int(seed))
    np.random.seed(int(seed))
    dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
    niches = [n.strip() for n in str(getattr(args, "niches", "") or "").split(",") if n.strip()]
    shards = list_shards(Path(data_dir), replay_generations=replay_generations,
                         niches=niches or None)
    if not shards:
        raise RuntimeError(f"未找到自博弈分片: {data_dir}")
    expected_dim = STATE_DIM_V4 if model_type == "pv_net_v4" else STATE_DIM
    batch = load_shards(shards, state_dim=expected_dim)
    if len(batch["labels"]) == 0:
        raise RuntimeError(
            f"没有与 {model_type} 匹配（{expected_dim} 维）的自博弈分片，"
            f"请先用 v4 特征采样（共扫描 {len(shards)} 个分片）")
    if batch.get("skipped_shards"):
        print(f"[train] 跳过 {batch['skipped_shards']} 个历史维度不匹配分片（目标 {expected_dim} 维）", flush=True)
    state_dim = int(batch["states"].shape[1])
    means_s, stds_s, means_a, stds_a = compute_normalization(batch)
    train_idx, val_idx = split_indices(len(batch["labels"]), val_ratio, seed=seed)
    model = PolicyValueNet(hidden=int(hidden), value_hidden=int(value_hidden),
                           state_dim=state_dim).to(dev)
    model.set_normalization(means_s, stds_s, means_a, stds_a)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=l2)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        optimizer, T_max=max(1, int(epochs)))
    use_amp = dev.startswith("cuda")
    try:  # torch>=2.4 新 API；老版本回退
        scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
        amp_ctx = lambda: torch.amp.autocast("cuda", enabled=use_amp)
    except (AttributeError, TypeError):
        scaler = torch.cuda.amp.GradScaler(enabled=use_amp)
        amp_ctx = lambda: torch.cuda.amp.autocast(enabled=use_amp)

    history = []
    best_loss, best_state, bad_epochs = math.inf, None, 0
    _write_progress(progress_path, {
        "status": "running", "epoch": 0, "epochs": int(epochs), "device": dev,
        "samples": int(len(batch["labels"])), "shards": len(shards), "history": [],
    }) if progress_path else None
    for epoch in range(1, max(1, int(epochs)) + 1):
        model.train()
        running, seen = 0.0, 0
        for chunk in iterate_batches(batch, train_idx, batch_size, dev, seed=seed + epoch):
            optimizer.zero_grad(set_to_none=True)
            with amp_ctx():
                logits, value = model(chunk["state"], chunk["actions"], chunk["mask"])
                w = chunk["weights"]
                ce = F.cross_entropy(logits, chunk["labels"], reduction="none")
                mse = F.mse_loss(value, chunk["returns"], reduction="none")
                loss = (((ce + value_weight * mse) * w).sum() / w.sum().clamp_min(1e-6))
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            running += float(loss.item()) * len(chunk["labels"])
            seen += len(chunk["labels"])
        scheduler.step()
        metrics = _evaluate(model, batch, val_idx, dev, batch_size, value_weight)
        metrics.update({"epoch": epoch, "train_loss": round(running / max(1, seen), 6)})
        history.append(metrics)
        if progress_path:
            _write_progress(progress_path, {
                "status": "running", "epoch": epoch, "epochs": max(1, int(epochs)),
                "device": dev, "samples": int(len(batch["labels"])), "shards": len(shards),
                "train_loss": metrics["train_loss"], "val_loss": metrics["loss"],
                "policy_acc": metrics["policy_acc"], "value_mae": metrics["value_mae"],
                "history": history[-12:],
            })
        print(f"[train] epoch {epoch} train_loss={metrics['train_loss']:.4f} "
              f"val_loss={metrics['loss']:.4f} acc={metrics['policy_acc']:.3f}", flush=True)
        if metrics["loss"] < best_loss - 1e-5:
            best_loss, bad_epochs = metrics["loss"], 0
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        else:
            bad_epochs += 1
            if bad_epochs >= int(patience):
                print("[train] 早停触发", flush=True)
                break

    if best_state is not None:
        model.load_state_dict(best_state)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_dir / f"{model_type}_last.pt"
    torch.save({
        "state_dict": model.state_dict(),
        "normalization": {"means_s": means_s, "stds_s": stds_s, "means_a": means_a, "stds_a": stds_a},
        "history": history,
        "shards": [str(p) for p in shards],
        "model_type": model_type,
        "arch": {"state_dim": state_dim, "hidden": int(hidden),
                 "value_hidden": int(value_hidden)},
    }, ckpt_path)
    if progress_path:
        _write_progress(progress_path, {
            "status": "done", "epoch": len(history), "epochs": max(1, int(epochs)),
            "device": dev, "samples": int(len(batch["labels"])), "shards": len(shards),
            "best_val_loss": round(best_loss, 6),
            "val_loss": history[-1].get("loss") if history else None,
            "train_val_gap": (round(float(history[-1].get("loss", 0.0)) - float(history[-1].get("train_loss", 0.0)), 4)
                              if history else None),
            "policy_acc": history[-1].get("policy_acc") if history else None,
            "value_mae": history[-1].get("value_mae") if history else None,
            "train_loss": history[-1].get("train_loss") if history else None,
            "history": history[-12:],
        })
    return {
        "checkpoint": str(ckpt_path),
        "device": dev,
        "model_type": model_type,
        "state_dim": state_dim,
        "samples": int(len(batch["labels"])),
        "shards": len(shards),
        "best_val_loss": round(best_loss, 6),
        "history": history,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="3D-AICIVS Policy-Value 网络训练")
    parser.add_argument("--data", default=str(PROJECT_ROOT / "data" / "rsi" / "selfplay"))
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "rsi" / "models"))
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--batch", type=int, default=512)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--value-weight", type=float, default=0.5)
    parser.add_argument("--l2", type=float, default=1e-4)
    parser.add_argument("--val-ratio", type=float, default=0.15)
    parser.add_argument("--patience", type=int, default=2)
    parser.add_argument("--replay-generations", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--device", default=None)
    parser.add_argument("--model-type", default="pv_net_v4",
                        choices=("pv_net_v3", "pv_net_v4"))
    parser.add_argument("--hidden", type=int, default=64)
    parser.add_argument("--value-hidden", type=int, default=32)
    parser.add_argument("--export", action="store_true", default=True)
    parser.add_argument("--progress", default=str(PROJECT_ROOT / "data" / "rsi" / "reports" / "train_progress.json"))
    parser.add_argument("--niches", default="", help="训练场景白名单（逗号分隔，空=全部）")
    parser.add_argument("--model-id", default=None, help="导出模型 ID（缺省 <model_type>_last；训练闭环传入唯一 ID 以避免覆盖）")
    args = parser.parse_args(argv)
    result = train(
        Path(args.data), Path(args.out), epochs=args.epochs, batch_size=args.batch,
        lr=args.lr, value_weight=args.value_weight, l2=args.l2, val_ratio=args.val_ratio,
        patience=args.patience, replay_generations=args.replay_generations,
        seed=args.seed, device=args.device, progress_path=Path(args.progress),
        model_type=args.model_type, hidden=args.hidden, value_hidden=args.value_hidden,
    )
    if args.export:
        from training.rsi_torch.export import export_checkpoint

        result["export"] = export_checkpoint(
            Path(result["checkpoint"]), Path(args.out), model_id=args.model_id,
            model_type=args.model_type)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
