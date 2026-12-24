#!/usr/bin/env python3
"""
发布级 RSI Bundle 制品化与版本同步工具（导出 / 验包 / 解包导入 / 自检）。

用途：
- 打包最小自包含发布制品：`active_champion.json`（含 `global_champion` 与 `elites`）+
  精确引用的 `operators/<type>/<id>.py` + `models/<id>.json` / `.npz`（自动清洗跨机绝对路径
  `npz_path`，仅保留相对文件名并补齐 `npz_file`）+ `budget_calibration.json` +
  `routing_overrides.json`；与离线练功房历史快照/账本/题池完全解耦。
- 支持目录与 `.tar.gz` 两种形态，导入/解包后执行零 `MODEL_NOT_FOUND` 完整性自检。

输入/输出：
- 输入：`data_dir`、输出路径、bundle 路径
- 输出：制品路径或结构化 JSON 体检/导入报告

被谁调用：
- 新机器/Docker 部署一键同步流程、`tests/test_rsi_sync_bundle.py`
"""
from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.constitution import verify_constitution_integrity, verify_operator_ast  # noqa: E402
from backend.solver_v2.rsi.genome import SolverGenome  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.nn_infer import load_policy_hook_with_status, sha256_file  # noqa: E402
from backend.solver_v2.rsi.pruner_models import load_pruner_hook_from_dir  # noqa: E402
from backend.solver_v2.rsi.registry import BUILTIN_OPERATOR_IDS, EXPECTED_ENTRYPOINTS, OperatorRegistry  # noqa: E402

RELEASE_BUNDLE_VERSION = 1
MANIFEST_NAME = "release_manifest.json"
_OP_FIELDS = ("block_op_id", "scorer_op_id", "lns_op_id")
_MODEL_FIELDS = ("value_pruner_id", "policy_id")
_CONFIG_FILES = ("budget_calibration.json", "routing_overrides.json")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _iter_snapshot_genomes(snapshot: Dict[str, Any]) -> List[Tuple[str, SolverGenome]]:
    out: List[Tuple[str, SolverGenome]] = []
    for niche, entry in (snapshot.get("elites") or {}).items():
        g_dict = (entry or {}).get("genome")
        if isinstance(g_dict, dict) and g_dict:
            out.append((f"elite:{niche}", SolverGenome.from_dict(g_dict)))
    gc = snapshot.get("global_champion")
    if isinstance(gc, dict) and gc:
        out.append(("global_champion", SolverGenome.from_dict(gc)))
    return out


def _sanitize_model_meta(meta: Dict[str, Any], models_dir: Path) -> Dict[str, Any]:
    """清洗模型元数据中的跨机绝对路径，仅保留相对文件名并核验权重。"""
    cleaned = dict(meta)
    raw_ref = str(cleaned.get("npz_file") or cleaned.get("npz_path") or "").strip()
    if raw_ref:
        npz_name = Path(raw_ref).name
        npz_file = models_dir / npz_name
        if not npz_file.exists():
            raise FileNotFoundError(f"模型权重缺失: {npz_file}")
        actual_sha = sha256_file(npz_file)
        if cleaned.get("npz_sha256") and str(cleaned["npz_sha256"]) != actual_sha:
            raise ValueError(f"模型权重 SHA-256 不匹配: {npz_name}")
        cleaned.update({"npz_file": npz_name, "npz_path": npz_name, "npz_sha256": actual_sha})
    return cleaned


def _collect_release_assets(
    data_dir: Path, snapshot: Dict[str, Any]
) -> Tuple[Dict[str, Path], Dict[str, Dict[str, Any]], Dict[str, Path]]:
    """从 active_champion.json 反查精确引用的算子源码、模型元数据与权重。"""
    op_files: Dict[str, Path] = {}
    model_metas: Dict[str, Dict[str, Any]] = {}
    model_npz: Dict[str, Path] = {}
    missing: List[str] = []
    for label, genome in _iter_snapshot_genomes(snapshot):
        ops = genome.operators
        for field in _OP_FIELDS:
            op_type, op_id = field.split("_")[0], getattr(ops, field, None)
            if not op_id or op_id == BUILTIN_OPERATOR_IDS.get(op_type):
                continue
            rel = f"operators/{op_type}/{op_id}.py"
            if (data_dir / rel).exists():
                op_files[rel] = data_dir / rel
            else:
                missing.append(f"{label}:{rel}")
        for field in _MODEL_FIELDS:
            model_id = getattr(ops, field, None)
            if not model_id or str(model_id).startswith("builtin"):
                continue
            meta_rel = f"models/{model_id}.json"
            if not (data_dir / meta_rel).exists():
                missing.append(f"{label}:{meta_rel}")
                continue
            if meta_rel not in model_metas:
                cleaned = _sanitize_model_meta(
                    json.loads((data_dir / meta_rel).read_text(encoding="utf-8")), data_dir / "models"
                )
                model_metas[meta_rel] = cleaned
                if cleaned.get("npz_file"):
                    npz_name = cleaned["npz_file"]
                    model_npz[f"models/{npz_name}"] = data_dir / "models" / npz_name
    if missing:
        raise FileNotFoundError(f"导出中止，缺失引用资产: {', '.join(sorted(set(missing)))}")
    return op_files, model_metas, model_npz


def _copy_to_bundle_dir(data_dir: Path, bundle_dir: Path, snapshot: Dict[str, Any], notes: str) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(bundle_dir / "active_champion.json", snapshot)
    op_files, model_metas, model_npz = _collect_release_assets(data_dir, snapshot)
    for rel, src in {**op_files, **model_npz}.items():
        dst = bundle_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for rel, meta in model_metas.items():
        _atomic_write_json(bundle_dir / rel, meta)
    configs = [c for c in _CONFIG_FILES if (data_dir / c).exists() and shutil.copy2(data_dir / c, bundle_dir / c)]
    files = sorted(p for p in bundle_dir.rglob("*") if p.is_file() and p.name != MANIFEST_NAME)
    manifest = {
        "bundle_version": RELEASE_BUNDLE_VERSION, "bundle_id": bundle_dir.name, "notes": notes,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshot_id": snapshot.get("active_snapshot_id"),
        "generation_num": int(snapshot.get("generation_num", 0)),
        "has_global_champion": isinstance(snapshot.get("global_champion"), dict),
        "elites_count": len(snapshot.get("elites") or {}),
        "constitution": dict(verify_constitution_integrity()["fingerprints"]),
        "configs": configs,
        "assets": {"operators": sorted(op_files), "models": sorted(model_metas)},
        "files": [{"path": p.relative_to(bundle_dir).as_posix(), "sha256": sha256_file(p), "size": p.stat().st_size} for p in files],
    }
    _atomic_write_json(bundle_dir / MANIFEST_NAME, manifest)
    return bundle_dir


def export_release_bundle(data_dir: Path, out_path: Path, *, archive: bool = False, notes: str = "") -> Path:
    """导出当前通过门禁的 active_champion 最小发布制品（目录或 .tar.gz）。"""
    data_dir, out_path = Path(data_dir), Path(out_path)
    active_path = data_dir / "active_champion.json"
    if not active_path.exists():
        raise FileNotFoundError(f"未找到 active_champion.json: {active_path}")
    snapshot = json.loads(active_path.read_text(encoding="utf-8"))
    bundle_id = f"rsi_release_gen{int(snapshot.get('generation_num', 0))}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if archive or out_path.name.endswith((".tar.gz", ".tgz")):
        tar_path = out_path if out_path.name.endswith((".tar.gz", ".tgz")) else out_path / f"{bundle_id}.tar.gz"
        tar_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            stage = _copy_to_bundle_dir(data_dir, Path(tmp) / bundle_id, snapshot, notes)
            with tarfile.open(tar_path, "w:gz") as tf:
                tf.add(stage, arcname=bundle_id)
        return tar_path
    bundle_dir = out_path / bundle_id
    if bundle_dir.exists():
        bundle_dir = out_path / f"{bundle_id}_{len(list(out_path.glob(bundle_id + '*')))}"
    return _copy_to_bundle_dir(data_dir, bundle_dir, snapshot, notes)


def _safe_extract_tar(tar_path: Path, dst_dir: Path) -> Path:
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            p = Path(member.name)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError(f"TAR_PATH_TRAVERSAL:{member.name}")
        tf.extractall(dst_dir)
    if (dst_dir / MANIFEST_NAME).exists():
        return dst_dir
    subdirs = [d for d in dst_dir.iterdir() if d.is_dir() and (d / MANIFEST_NAME).exists()]
    if len(subdirs) == 1:
        return subdirs[0]
    raise FileNotFoundError(f"归档中未找到 {MANIFEST_NAME}: {tar_path}")


def self_check_data_dir(data_dir: Path, *, check_archive: bool = True) -> Dict[str, Any]:
    """对目标 data_dir 执行全量加载自检，确保零 MODEL_NOT_FOUND 与算子可用。"""
    data_dir = Path(data_dir)
    active_path = data_dir / "active_champion.json"
    errors, loaded_models, loaded_operators = [], [], []
    if not active_path.exists():
        return {"ok": False, "errors": [f"MISSING_ACTIVE_CHAMPION:{active_path}"], "loaded_models": [], "loaded_operators": []}
    snapshot = json.loads(active_path.read_text(encoding="utf-8"))
    registry = OperatorRegistry(data_dir=data_dir)
    checked_ops, checked_models = set(), set()

    for label, genome in _iter_snapshot_genomes(snapshot):
        ops = genome.operators
        for field in _OP_FIELDS:
            op_type, op_id = field.split("_")[0], getattr(ops, field, None)
            if not op_id or op_id == BUILTIN_OPERATOR_IDS.get(op_type) or (op_type, op_id) in checked_ops:
                continue
            checked_ops.add((op_type, op_id))
            if registry.load_callable(op_type, op_id) is None:
                errors.append(f"OP_LOAD_FAILED:{label}:{op_type}:{op_id}")
            else:
                loaded_operators.append(f"{op_type}:{op_id}")
        for field in _MODEL_FIELDS:
            model_id = getattr(ops, field, None)
            if not model_id or str(model_id).startswith("builtin") or (field, model_id) in checked_models:
                continue
            checked_models.add((field, model_id))
            meta_path = data_dir / "models" / f"{model_id}.json"
            if not meta_path.exists():
                errors.append(f"MODEL_NOT_FOUND:{label}:{field}:{model_id}")
                continue
            raw_npz_path = str(json.loads(meta_path.read_text(encoding="utf-8")).get("npz_path") or "")
            if raw_npz_path and Path(raw_npz_path).is_absolute():
                errors.append(f"ABSOLUTE_NPZ_PATH:{model_id}:{raw_npz_path}")
            if field == "policy_id":
                hook, err = load_policy_hook_with_status(data_dir, model_id)
                errors.append(f"POLICY_LOAD_FAILED:{label}:{model_id}:{err}") if (hook is None or err) else loaded_models.append(f"policy:{model_id}")
            else:
                hook = load_pruner_hook_from_dir(data_dir, model_id)
                errors.append(f"PRUNER_LOAD_FAILED:{label}:{model_id}") if hook is None else loaded_models.append(f"pruner:{model_id}")

    has_global, snap_id = bool(snapshot.get("global_champion")), snapshot.get("active_snapshot_id")
    if check_archive:
        state = MAPElitesArchive(data_dir=data_dir, ledger=RSILedger(data_dir / "rsi_ledger.db")).get_active_state()
        has_global, snap_id = bool(state.get("global_champion")), state.get("active_snapshot_id")
        if snapshot.get("global_champion") and not state.get("global_champion"):
            errors.append("GLOBAL_CHAMPION_MISSING_IN_ARCHIVE")
    return {"ok": not errors, "errors": errors, "loaded_models": sorted(loaded_models),
            "loaded_operators": sorted(loaded_operators), "has_global_champion": has_global, "active_snapshot_id": snap_id}


def _verify_extracted_dir(bundle_dir: Path, *, check_constitution: bool) -> Dict[str, Any]:
    manifest_path = bundle_dir / MANIFEST_NAME
    if not manifest_path.exists():
        return {"ok": False, "errors": ["MANIFEST_MISSING"], "manifest": None}
    manifest, errors, listed = json.loads(manifest_path.read_text(encoding="utf-8")), [], set()
    for item in manifest.get("files") or []:
        rel = str(item.get("path") or "")
        if rel.startswith("/") or ".." in Path(rel).parts:
            errors.append(f"PATH_TRAVERSAL:{rel}")
            continue
        listed.add(rel)
        target = bundle_dir / rel
        if not target.exists():
            errors.append(f"MISSING_FILE:{rel}")
        elif sha256_file(target) != str(item.get("sha256") or ""):
            errors.append(f"TAMPERED_FILE:{rel}")
    actual = {p.relative_to(bundle_dir).as_posix() for p in bundle_dir.rglob("*") if p.is_file()}
    errors.extend(f"UNEXPECTED_FILE:{u}" for u in sorted(actual - listed - {MANIFEST_NAME}))
    if check_constitution and dict(manifest.get("constitution") or {}) != dict(verify_constitution_integrity()["fingerprints"]):
        errors.append("CONSTITUTION_MISMATCH")
    for op_path in sorted((bundle_dir / "operators").rglob("*.py")) if (bundle_dir / "operators").exists() else []:
        op_type = op_path.parent.name
        entry = EXPECTED_ENTRYPOINTS.get(op_type)
        if not entry:
            errors.append(f"UNKNOWN_OP_TYPE:{op_type}")
            continue
        ok, reasons = verify_operator_ast(op_path.read_text(encoding="utf-8"), entry)
        if not ok:
            errors.append(f"AST_REJECT:{op_type}:{op_path.stem}:{';'.join(reasons)}")
    check = self_check_data_dir(bundle_dir, check_archive=False) if not errors else {"ok": False, "errors": []}
    errors.extend(check["errors"])
    return {"ok": not errors, "errors": errors, "manifest": manifest, "self_check": check}


def verify_release_bundle(bundle_path: Path, *, check_constitution: bool = True) -> Dict[str, Any]:
    """校验发布级 Bundle（目录或 .tar.gz）的哈希、宪法、AST 与模型可加载性。"""
    bundle_path = Path(bundle_path)
    if bundle_path.is_file() and bundle_path.name.endswith((".tar.gz", ".tgz")):
        with tempfile.TemporaryDirectory() as tmp:
            return _verify_extracted_dir(_safe_extract_tar(bundle_path, Path(tmp)), check_constitution=check_constitution)
    return _verify_extracted_dir(bundle_path, check_constitution=check_constitution)


def import_release_bundle(bundle_path: Path, target_data_dir: Path, *, check_constitution: bool = True) -> Dict[str, Any]:
    """将发布级 Bundle 解包/导入到目标 data_dir，并执行落地后零 MODEL_NOT_FOUND 自检。"""
    bundle_path, target_data_dir = Path(bundle_path), Path(target_data_dir)
    with tempfile.TemporaryDirectory() as tmp:
        is_tar = bundle_path.is_file() and bundle_path.name.endswith((".tar.gz", ".tgz"))
        src_dir = _safe_extract_tar(bundle_path, Path(tmp)) if is_tar else bundle_path
        ver = _verify_extracted_dir(src_dir, check_constitution=check_constitution)
        if not ver["ok"]:
            return {"ok": False, "imported": False, "errors": ver["errors"], "target_data_dir": str(target_data_dir)}
        target_data_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("operators", "models"):
            if (src_dir / sub).exists():
                shutil.copytree(src_dir / sub, target_data_dir / sub, dirs_exist_ok=True)
        for cfg in _CONFIG_FILES:
            if (src_dir / cfg).exists():
                shutil.copy2(src_dir / cfg, target_data_dir / cfg)
        snapshot = json.loads((src_dir / "active_champion.json").read_text(encoding="utf-8"))
        _atomic_write_json(target_data_dir / "active_champion.json", snapshot)
        _atomic_write_json(target_data_dir / "snapshots" / f"{snapshot.get('active_snapshot_id') or 'snap_release'}.json", snapshot)
        post = self_check_data_dir(target_data_dir, check_archive=True)
        manifest = ver.get("manifest") or {}
        return {"ok": post["ok"], "imported": post["ok"], "target_data_dir": str(target_data_dir),
                "bundle_id": manifest.get("bundle_id"), "configs": manifest.get("configs", []), **post}


def main(argv: Optional[List[str]] = None) -> int:
    default_data = str(Path(os.environ.get("RSI_DATA_DIR") or (PROJECT_ROOT / "data" / "rsi")))
    parser = argparse.ArgumentParser(description="发布级 RSI Bundle 制品化与同步工具")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_exp = sub.add_parser("export", help="导出当前 active_champion 最小发布制品")
    p_exp.add_argument("--data-dir", default=default_data)
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--archive", action="store_true")
    p_exp.add_argument("--notes", default="")
    p_ver = sub.add_parser("verify", help="校验发布级 Bundle 完整性")
    p_ver.add_argument("bundle_path")
    p_ver.add_argument("--no-constitution", action="store_true")
    p_imp = sub.add_parser("import", help="解包导入到目标 data_dir 并自检")
    p_imp.add_argument("bundle_path")
    p_imp.add_argument("--data-dir", default=default_data)
    p_imp.add_argument("--no-constitution", action="store_true")
    p_chk = sub.add_parser("check", help="对指定 data_dir 执行零 MODEL_NOT_FOUND 自检")
    p_chk.add_argument("--data-dir", default=default_data)

    args = parser.parse_args(argv)
    if args.cmd == "export":
        out = export_release_bundle(Path(args.data_dir), Path(args.out), archive=args.archive, notes=args.notes)
        print(json.dumps({"ok": True, "bundle_path": str(out)}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "verify":
        rep = verify_release_bundle(Path(args.bundle_path), check_constitution=not args.no_constitution)
    elif args.cmd == "import":
        rep = import_release_bundle(Path(args.bundle_path), Path(args.data_dir), check_constitution=not args.no_constitution)
    else:
        rep = self_check_data_dir(Path(args.data_dir))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
