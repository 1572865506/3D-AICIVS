"""
异步模型投递队列验收（Actor-Learner 的 CPU Actor 侧）。

用途：
- `scripts/rsi_gpu_learner.py` 训练完成后把导出模型原子投递到
  `data/rsi/pending_models/<model_id>.json`；本模块在 daemon 周期末尾扫描队列：
  校验权重指纹 → 对比上一代指标 → 复用 `ValueDistiller.evaluate_and_promote_pruner()`
  （内部即 `gates.gate_decision()` + `archive.promote_elite()`）跑三道盲测门禁 →
  晋升或拒绝，并把已处理投递移入 `_done/` 保留审计痕迹；
- 评测环境临时故障（异常）时**保留队列**，下一周期自动重试；
  指纹不符/脏 JSON 则直接隔离，绝不带病进入门禁。

输入/输出：
- 输入：archive / registry / ledger、待检 niches、max_steps、单周期最多验收数 limit
- 输出：验收战报（checked / promoted / skipped / errors）

被谁调用：
- backend/solver_v2/rsi/selfplay_loop.py（run_selfplay_cycle 的异步训练分支）
- backend/solver_v2/rsi/daemon.py（周期末尾验收）
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Sequence

from backend.solver_v2.rsi.constitution import verify_constitution_integrity
from backend.solver_v2.rsi.distiller import ValueDistiller


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_prev_gated(path: Path) -> Dict[str, Any]:
    """读取上一个已评测模型的指标（缺失/损坏都返回空字典）。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _model_improved(prev: Dict[str, Any], acc, mae) -> bool:
    """T8：只有 policy_acc 提升或 value_mae 下降的模型才值得再跑门禁。"""
    if not prev or prev.get("policy_acc") is None:
        return True
    if acc is not None and float(acc) > float(prev["policy_acc"]) + 1e-6:
        return True
    if mae is not None and prev.get("value_mae") is not None and float(mae) < float(prev["value_mae"]) - 1e-6:
        return True
    return False


def _quality_floor() -> float:
    """候选模型准入的 policy_acc 下限（默认 0.30，低于下限不浪费算力跑六场景门禁）。"""
    try:
        return float(os.environ.get("RSI_PENDING_MIN_POLICY_ACC") or 0.30)
    except (TypeError, ValueError):
        return 0.30


def _pending_dir(data_dir: Path) -> Path:
    """GPU learner 投递队列目录（原子 JSON 投递，CPU Actor 逐周期验收）。"""
    return Path(data_dir) / "pending_models"


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _finish_pending(path: Path, tag: str) -> None:
    """把已处理/脏投递移入 `_done/`（保留审计痕迹，不阻塞后续队列）。"""
    try:
        done = path.parent / "_done"
        done.mkdir(parents=True, exist_ok=True)
        os.replace(path, done / f"{tag}_{path.name}")
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass


def accept_pending_models(
    archive: Any,
    registry: Any,
    ledger: Any,
    *,
    niches: Sequence[str],
    max_steps: int = 12000,
    limit: int = 1,
) -> Dict[str, Any]:
    """扫描 pending_models 队列并逐条验收（晋升语义与同步闭环 100% 一致）。"""
    verify_constitution_integrity()
    data_dir = Path(registry.data_dir)
    pending = _pending_dir(data_dir)
    report: Dict[str, Any] = {"checked": 0, "promoted": [], "skipped": [], "errors": []}
    if not pending.exists():
        return report
    prev_path = data_dir / "reports" / "last_gated_model.json"
    prev = _load_prev_gated(prev_path)
    distiller = ValueDistiller(archive, registry, ledger, data_dir=data_dir)
    for path in sorted(pending.glob("*.json"))[: max(1, int(limit))]:
        report["checked"] += 1
        try:
            req = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            report["errors"].append({"file": path.name, "error": "BAD_JSON"})
            _finish_pending(path, "bad_json")
            continue
        model_id = str(req.get("model_id") or "")
        npz_path = Path(str(req.get("npz_path") or ""))
        from backend.solver_v2.rsi.nn_infer import sha256_file

        if (not model_id or not npz_path.exists()
                or (req.get("npz_sha256") and sha256_file(npz_path) != str(req.get("npz_sha256")))):
            report["errors"].append({"file": path.name, "error": "MODEL_HASH_MISMATCH"})
            _finish_pending(path, "bad_model")
            continue
        if str(os.environ.get("RSI_PROMOTION_FREEZE") or "0").strip().lower() in ("1", "true", "yes", "on"):
            # W0 冻结期：晋升已被冻结，不再浪费 15~20 分钟跑六场景门禁
            report["skipped"].append({"model_id": model_id, "reason": "PROMOTION_FROZEN"})
            _finish_pending(path, "frozen")
            continue
        metrics = req.get("metrics") or {}
        acc = metrics.get("policy_acc")
        floor = _quality_floor()
        if floor > 0 and acc is not None and float(acc) < floor:
            report["skipped"].append({"model_id": model_id, "reason": "BELOW_QUALITY_FLOOR",
                                      "policy_acc": float(acc)})
            _finish_pending(path, "low_quality")
            continue
        if not _model_improved(prev, metrics.get("policy_acc"), metrics.get("value_mae")):
            report["skipped"].append({"model_id": model_id, "reason": "NO_MODEL_GAIN"})
            _finish_pending(path, "no_gain")
            continue
        targets = tuple(req.get("niches") or niches)
        try:
            promo = distiller.evaluate_and_promote_pruner(
                model_id, niches=targets, max_steps=max_steps, bind_field="policy_id")
        except Exception as exc:  # noqa: BLE001 - 评测故障保留队列下周期重试
            report["errors"].append({"model_id": model_id,
                                     "error": f"{type(exc).__name__}: {exc}"})
            continue
        _atomic_write_json(prev_path, {
            "model_id": model_id,
            "policy_acc": metrics.get("policy_acc"),
            "value_mae": metrics.get("value_mae"),
            "promoted_niches": promo.get("promoted_niches") or [],
            "gated_at": _utc_now(),
        })
        if promo.get("promoted_niches"):
            report["promoted"].append({"model_id": model_id,
                                       "niches": promo["promoted_niches"]})
        else:
            report["skipped"].append({"model_id": model_id, "reason": "GATE_REJECTED"})
        _finish_pending(path, "gated")
    return report
