"""
双机签名 Bundle 导出 / 验签 / 导入（PC 练功房 → Mac 生产）。

用途：
- **导出**：把激活快照 + 其引用的算子源码 + 模型权重 + 账本增量（generations / hard_cases
  → JSONL）+ 逐文件 SHA-256、宪法指纹、引擎代码指纹、git commit、源机器信息汇总为
  `manifest.json`，并用 `HMAC-SHA256`（密钥 `RSI_SYNC_KEY` / `RSI_SYNC_KEY_FILE`）签名；
- **验签**：常量时间比对 HMAC，逐文件复核 SHA-256，拒绝路径穿越与多余文件；
- **导入**：验签 → 宪法指纹必须一致 → 引擎指纹不一致则只入库不激活 → 算子重跑 AST 审计 →
  **本地重跑 dev_select/dev_confirm/val_v3/frozen_v3 四套件统计门禁**（兜底跨平台浮点差异）→
  快照 ID 不覆盖合并 → 原子切换激活指针（受 W0 冻结约束）。

输入/输出：
- 输入：`data_dir`、导出目录、HMAC 密钥、bundle 目录
- 输出：bundle 路径 / 验签报告 / 导入报告（含各场景门禁明细与快照 ID）

被谁调用：
- scripts/rsi_sync.py、tests/test_rsi_sync_bundle.py
"""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import (
    PROJECT_ROOT,
    verify_constitution_integrity,
    verify_operator_ast,
)
from backend.solver_v2.rsi.curriculum import load_cases_for_niche
from backend.solver_v2.rsi.genome import OperatorBindings, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.ledger_incremental import (
    append_generation_row,
    append_hard_case_row,
    fetch_generations_since,
    fetch_hard_cases_since,
)
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.registry import EXPECTED_ENTRYPOINTS, OperatorRegistry

BUNDLE_VERSION = 1
MANIFEST_NAME = "manifest.json"
WATERMARK_NAME = ".export_watermark.json"
ENGINE_DIR = PROJECT_ROOT / "backend" / "solver_v2" / "engine"
from backend.solver_v2.rsi.gates import GATE_V3_SUITE_LIMITS as GATE_LIMITS  # 统一 v3 门禁题集（W3.4）
GATE_TOLERANCE = 0.3
_OP_FIELDS = ("block_op_id", "scorer_op_id", "lns_op_id")
_MODEL_FIELDS = ("value_pruner_id", "policy_id")


# ---------------------------------------------------------------- 基础工具
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def load_sync_key(key: Optional[str] = None) -> bytes:
    """解析 HMAC 密钥：显式参数 > RSI_SYNC_KEY > RSI_SYNC_KEY_FILE。"""
    raw = key or os.environ.get("RSI_SYNC_KEY") or ""
    if not raw:
        key_file = os.environ.get("RSI_SYNC_KEY_FILE") or ""
        if key_file and Path(key_file).exists():
            raw = Path(key_file).read_text(encoding="utf-8").strip()
    if len(raw) < 16:
        raise RuntimeError("缺少同步签名密钥：请设置 RSI_SYNC_KEY 或 RSI_SYNC_KEY_FILE（>=16 字符）")
    return raw.encode("utf-8")


def _sign(key: bytes, manifest: Dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return hmac.new(key, _canonical(body), hashlib.sha256).hexdigest()


def engine_fingerprint() -> Dict[str, str]:
    """对 engine/*.py 逐文件做 SHA-256，形成「引擎代码指纹」。"""
    return {
        p.name: _sha256_file(p)
        for p in sorted(ENGINE_DIR.glob("*.py"))
        if p.is_file()
    }


def constitution_fingerprints() -> Dict[str, str]:
    """读取不可变宪法三件套 + 冻结盲测集指纹（被篡改时直接抛错）。"""
    return dict(verify_constitution_integrity()["fingerprints"])


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=10,
        )
        return out.stdout.strip() if out.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------- 导出
def _collect_assets(data_dir: Path, snapshot: Dict[str, Any]) -> Dict[str, List[Path]]:
    """从快照基因组（含 elites 与 global_champion）反查需要打包的算子源码与模型文件。"""
    operators: Dict[str, Path] = {}
    models: Dict[str, Path] = {}
    genomes: List[Dict[str, Any]] = [
        entry.get("genome") or {}
        for entry in (snapshot.get("elites") or {}).values()
    ]
    if isinstance(snapshot.get("global_champion"), dict):
        genomes.append(snapshot["global_champion"])
    for genome in genomes:
        ops = genome.get("operators") or {}
        for field in _OP_FIELDS:
            op_id = ops.get(field)
            if not op_id:
                continue
            op_type = field.split("_")[0]
            path = data_dir / "operators" / op_type / f"{op_id}.py"
            if path.exists():
                operators[f"operators/{op_type}/{op_id}.py"] = path
        for field in _MODEL_FIELDS:
            model_id = ops.get(field)
            if not model_id:
                continue
            for suffix in (".json", ".npz"):
                path = data_dir / "models" / f"{model_id}{suffix}"
                if path.exists():
                    models[f"models/{model_id}{suffix}"] = path
    return {"operators": operators, "models": models}


def export_bundle(
    data_dir: Path,
    out_root: Path,
    *,
    key: Optional[str] = None,
    notes: str = "",
    ledger: Optional[RSILedger] = None,
) -> Path:
    """导出当前激活快照为已签名 Bundle，返回 bundle 目录路径。"""
    data_dir, out_root = Path(data_dir), Path(out_root)
    sync_key = load_sync_key(key)
    active_path = data_dir / "active_champion.json"
    if not active_path.exists():
        raise FileNotFoundError(f"未找到激活快照: {active_path}")
    snapshot = json.loads(active_path.read_text(encoding="utf-8"))
    constitution = constitution_fingerprints()

    gen = int(snapshot.get("generation_num", 0))
    bundle_id = f"bundle_gen{gen}_{_utc_stamp()}"
    bundle_dir = out_root / bundle_id
    if bundle_dir.exists():
        bundle_dir = out_root / f"{bundle_id}_{len(list(out_root.glob(bundle_id + '*'))) }"
    bundle_dir.mkdir(parents=True, exist_ok=False)

    (bundle_dir / "snapshot.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    assets = _collect_assets(data_dir, snapshot)
    for rel, src in {**assets["operators"], **assets["models"]}.items():
        target = bundle_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    watermark_path = out_root / WATERMARK_NAME
    watermark = json.loads(watermark_path.read_text(encoding="utf-8")) if watermark_path.exists() else {}
    book = ledger or RSILedger(data_dir / "rsi_ledger.db")
    gens = fetch_generations_since(book, int(watermark.get("generations_max_id", 0)))
    hards = fetch_hard_cases_since(book, str(watermark.get("hard_cases_created_after", "")))
    ledger_dir = bundle_dir / "ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    (ledger_dir / "generations.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in gens) + ("\n" if gens else ""),
        encoding="utf-8",
    )
    (ledger_dir / "hard_cases.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in hards) + ("\n" if hards else ""),
        encoding="utf-8",
    )

    files = sorted(p for p in bundle_dir.rglob("*") if p.is_file())
    manifest: Dict[str, Any] = {
        "bundle_version": BUNDLE_VERSION,
        "bundle_id": bundle_id,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "notes": notes,
        "source": {
            "host": platform.node(),
            "platform": f"{platform.system()}-{platform.machine()}",
            "python": platform.python_version(),
            "git_commit": git_commit(),
            "engine_fingerprint": engine_fingerprint(),
        },
        "constitution": constitution,
        "snapshot_id": snapshot.get("active_snapshot_id"),
        "generation_num": gen,
        "counts": {
            "operators": len(assets["operators"]),
            "models": len(assets["models"]),
            "generations": len(gens),
            "hard_cases": len(hards),
        },
        "files": [
            {"path": p.relative_to(bundle_dir).as_posix(), "sha256": _sha256_file(p), "size": p.stat().st_size}
            for p in files
        ],
    }
    manifest["signature"] = {"alg": "HMAC-SHA256", "value": _sign(sync_key, manifest)}
    (bundle_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )

    watermark_path.parent.mkdir(parents=True, exist_ok=True)
    watermark_path.write_text(json.dumps({
        "generations_max_id": max([int(g["id"]) for g in gens], default=int(watermark.get("generations_max_id", 0))),
        "hard_cases_created_after": max(
            [str(h.get("created_at") or "") for h in hards],
            default=str(watermark.get("hard_cases_created_after", "")),
        ),
        "last_bundle_id": bundle_id,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return bundle_dir


# ---------------------------------------------------------------- 验签
def verify_bundle(bundle_dir: Path, *, key: Optional[str] = None, strict: bool = True) -> Dict[str, Any]:
    """验签 + 逐文件哈希 + 宪法/引擎指纹对比，返回结构化体检报告。"""
    bundle_dir = Path(bundle_dir)
    report: Dict[str, Any] = {
        "bundle_dir": str(bundle_dir), "signature_ok": False, "files_ok": False,
        "constitution_match": False, "engine_match": False, "errors": [], "manifest": None,
    }
    manifest_path = bundle_dir / MANIFEST_NAME
    if not manifest_path.exists():
        report["errors"].append("MANIFEST_MISSING")
        return report
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    report["manifest"] = manifest
    try:
        expected = _sign(load_sync_key(key), manifest)
        report["signature_ok"] = hmac.compare_digest(expected, str((manifest.get("signature") or {}).get("value") or ""))
    except Exception as exc:  # noqa: BLE001 - 密钥缺失也归入验签失败
        report["errors"].append(f"KEY_ERROR:{exc}")
    if not report["signature_ok"]:
        report["errors"].append("SIGNATURE_INVALID")

    listed = {str(f["path"]) for f in manifest.get("files") or []}
    missing, tampered = [], []
    for item in manifest.get("files") or []:
        rel = str(item.get("path") or "")
        if rel.startswith("/") or ".." in Path(rel).parts:
            report["errors"].append(f"PATH_TRAVERSAL:{rel}")
            continue
        target = bundle_dir / rel
        if not target.exists():
            missing.append(rel)
        elif _sha256_file(target) != str(item.get("sha256") or ""):
            tampered.append(rel)
    actual = {p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*") if p.is_file()}
    unexpected = sorted(actual - listed - {MANIFEST_NAME})
    report["files_ok"] = not missing and not tampered and not (strict and unexpected)
    report["errors"] += [f"MISSING_FILE:{m}" for m in missing]
    report["errors"] += [f"TAMPERED_FILE:{t}" for t in tampered]
    report["errors"] += [f"UNEXPECTED_FILE:{u}" for u in unexpected]

    try:
        report["constitution_match"] = dict(manifest.get("constitution") or {}) == constitution_fingerprints()
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"LOCAL_CONSTITUTION_ERROR:{exc}")
    if not report["constitution_match"]:
        report["errors"].append("CONSTITUTION_MISMATCH")
    report["engine_match"] = dict((manifest.get("source") or {}).get("engine_fingerprint") or {}) == engine_fingerprint()
    if not report["engine_match"]:
        report["errors"].append("ENGINE_FINGERPRINT_MISMATCH")
    return report
