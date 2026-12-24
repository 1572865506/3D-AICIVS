"""
Policy-Value 网络导出：PyTorch 检查点 → `.npz` 权重 + `.json` 元数据（含 SHA-256）。

用途：
- 把训练好的网络逐层导出为与 `backend/solver_v2/rsi/nn_infer.py` 完全同构的 npz 键；
- 支持 `pv_net_v3`（68 维状态）与 `pv_net_v4`（74 维 = 68 + Niche One-Hot），
  网络结构从检查点里的 `arch` 读取，导出元数据记录结构、特征版本、维度、权重指纹；
- 生产端加载前先校验 `npz_sha256`，杜绝半拷/篡改文件被静默使用；
- 生产路径（`backend/`）**不导入 torch**，只消费这里的纯数据产物。

输入/输出：
- 输入：`.pt` 检查点路径、输出目录、可选代号
- 输出：`models/<model_type>_gen{N}.npz` + `.json`

被谁调用：
- training/rsi_torch/train.py、backend/solver_v2/rsi/selfplay_loop.py（子进程）
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Dict, Optional

import numpy as np
import torch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.features_v2 import (  # noqa: E402
    ACTION_DIM,
    FEATURE_VERSION,
    FEATURE_VERSION_V4,
    STATE_DIM,
)
from training.rsi_torch.model import (  # noqa: E402
    CONV_KERNEL,
    CONV_OUT,
    GRID_X,
    GRID_Y,
    HIDDEN,
    VALUE_HIDDEN,
    PolicyValueNet,
)

WEIGHT_KEYS = (
    "conv_w", "conv_b", "w_h", "b_h", "w_r", "b_r", "w_a", "b_a",
    "w_j", "b_j", "w_l", "b_l", "w_v", "b_v", "w_out", "b_out",
    "means_s", "stds_s", "means_a", "stds_a",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract(model: PolicyValueNet) -> Dict[str, np.ndarray]:
    """把模块参数与缓冲区映射为 nn_infer 期望的 npz 键。"""
    sd = {k: v.detach().cpu().numpy() for k, v in model.state_dict().items()}
    return {
        "conv_w": sd["conv.weight"],
        "conv_b": sd["conv.bias"],
        "w_h": sd["w_h.weight"],
        "b_h": sd["w_h.bias"],
        "w_r": sd["w_r.weight"],
        "b_r": sd["w_r.bias"],
        "w_a": sd["w_a.weight"],
        "b_a": sd["w_a.bias"],
        "w_j": sd["w_j.weight"],
        "b_j": sd["w_j.bias"],
        "w_l": sd["w_l.weight"].reshape(-1),
        "b_l": sd["w_l.bias"].reshape(-1),
        "w_v": sd["w_v.weight"],
        "b_v": sd["w_v.bias"],
        "w_out": sd["w_out.weight"].reshape(-1),
        "b_out": sd["w_out.bias"].reshape(-1),
        "means_s": sd["means_s"].reshape(-1),
        "stds_s": sd["stds_s"].reshape(-1),
        "means_a": sd["means_a"].reshape(-1),
        "stds_a": sd["stds_a"].reshape(-1),
    }


def export_checkpoint(ckpt_path: Path, out_dir: Path, *, model_id: Optional[str] = None,
                      extra: Optional[Dict[str, Any]] = None,
                      model_type: Optional[str] = None) -> Dict[str, Any]:
    """加载检查点并导出 npz + json，返回导出报告。"""
    ckpt_path, out_dir = Path(ckpt_path), Path(out_dir)
    payload = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    arch = dict(payload.get("arch") or {})
    state_dim = int(arch.get("state_dim") or STATE_DIM)
    hidden = int(arch.get("hidden") or HIDDEN)
    value_hidden = int(arch.get("value_hidden") or VALUE_HIDDEN)
    mtype = str(model_type or payload.get("model_type")
                or ("pv_net_v4" if state_dim != STATE_DIM else "pv_net_v3"))
    model = PolicyValueNet(hidden=hidden, value_hidden=value_hidden, state_dim=state_dim)
    model.load_state_dict(payload["state_dict"])
    model.eval()
    weights = _extract(model)
    missing = [k for k in WEIGHT_KEYS if k not in weights]
    if missing:
        raise RuntimeError(f"导出权重缺少键: {missing}")

    out_dir.mkdir(parents=True, exist_ok=True)
    if model_id is None:
        prefix = mtype
        model_id = ckpt_path.stem if ckpt_path.stem.startswith(prefix) else f"{prefix}_{ckpt_path.stem}"
    npz_path = out_dir / f"{model_id}.npz"
    np.savez_compressed(npz_path, **{k: weights[k].astype(np.float32) for k in WEIGHT_KEYS})
    digest = _sha256(npz_path)

    meta = {
        "model_type": mtype,
        "model_id": model_id,
        "feature_version": FEATURE_VERSION_V4 if mtype == "pv_net_v4" else FEATURE_VERSION,
        "state_dim": state_dim,
        "action_dim": ACTION_DIM,
        "hidden": hidden,
        "value_hidden": value_hidden,
        "conv_out": CONV_OUT,
        "conv_kernel": CONV_KERNEL,
        "grid_x": GRID_X,
        "grid_y": GRID_Y,
        "npz_file": npz_path.name,
        "npz_path": str(npz_path),
        "npz_sha256": digest,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_checkpoint": str(ckpt_path),
        "training": {
            "history": payload.get("history") or [],
            "shards": payload.get("shards") or [],
        },
        "extra": extra or {},
    }
    json_path = out_dir / f"{model_id}.json"
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "model_id": model_id,
        "npz_path": str(npz_path),
        "json_path": str(json_path),
        "npz_sha256": digest,
        "npz_bytes": npz_path.stat().st_size,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出 pv_net_v3/v4 为纯 NumPy 权重")
    parser.add_argument("--ckpt", default=str(PROJECT_ROOT / "data" / "rsi" / "models" / "pv_net_v4_last.pt"))
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "rsi" / "models"))
    parser.add_argument("--model-id", default=None)
    parser.add_argument("--model-type", default=None, choices=("pv_net_v3", "pv_net_v4"))
    args = parser.parse_args(argv)
    report = export_checkpoint(Path(args.ckpt), Path(args.out), model_id=args.model_id,
                               model_type=args.model_type)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
