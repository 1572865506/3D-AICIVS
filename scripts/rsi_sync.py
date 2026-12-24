#!/usr/bin/env python3
"""
双机签名 Bundle 同步 CLI（PC 练功房 → Mac 生产，rsync over SSH）。

用途：
- `export`  在 PC 上把激活快照 + 算子 + 模型 + 账本增量打包签名（HMAC-SHA256）；
- `verify`  在任意机器上验签 + 逐文件哈希 + 宪法/引擎指纹对比；
- `import`  在 Mac 上导入：验签 → AST 复审 → 本地重跑三道门禁 → 合并快照（可选激活）；
- `push`    export 后 rsync 推到远端目录（PC 主动推）；
- `pull`    rsync 从远端**拉取**最新 Bundle，再 verify + import（Mac 主动拉，推荐）。

被谁调用：
- 开发者终端 / WSL2 systemd timer / Mac 定时任务
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.bundle_import import import_bundle  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.offline_config import OfflineConfig  # noqa: E402
from backend.solver_v2.rsi.registry import OperatorRegistry  # noqa: E402
from backend.solver_v2.rsi.sync_bundle import MANIFEST_NAME, export_bundle, verify_bundle  # noqa: E402

# 兼容 macOS 自带 openrsync（不支持 --chmod 等 GNU 扩展）
# 兼容 macOS 自带 openrsync（不支持 --chmod 等 GNU 扩展）
RSYNC_OPTS = ["-avz", "--partial", "--human-readable"]
SSH_PORT = "2222"
SSH_CMD = f"ssh -p {SSH_PORT} -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30"


def _make_ctx(config: OfflineConfig):
    ledger = RSILedger(config.data_dir / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=config.data_dir)
    archive = MAPElitesArchive(data_dir=config.data_dir, ledger=ledger)
    return archive, registry, ledger


def _latest_bundle(root: Path) -> Optional[Path]:
    """在目录中挑选最新 Bundle（优先 manifest.created_at，其次目录名）。"""
    candidates: List[tuple] = []
    for child in Path(root).iterdir() if Path(root).exists() else []:
        manifest = child / MANIFEST_NAME
        if child.is_dir() and manifest.exists():
            try:
                created = json.loads(manifest.read_text(encoding="utf-8")).get("created_at") or ""
            except Exception:
                created = ""
            candidates.append((str(created), child.name, child))
    if not candidates:
        return None
    candidates.sort()
    return candidates[-1][2]


def _set_port(port: str) -> None:
    """统一设置 rsync 走的 SSH 端口（WSL2 通过 Windows portproxy 暴露 2222）。"""
    global SSH_PORT, SSH_CMD
    SSH_PORT = str(port or "2222")
    SSH_CMD = f"ssh -p {SSH_PORT} -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30"


def _rsync(src: str, dst: str, dry_run: bool = False) -> Dict[str, Any]:
    cmd = ["rsync"] + RSYNC_OPTS + (["--dry-run"] if dry_run else []) + ["-e", SSH_CMD, src, dst]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return {"cmd": " ".join(cmd), "returncode": proc.returncode,
            "stdout": proc.stdout[-2000:], "stderr": proc.stderr[-2000:]}


def cmd_export(args) -> int:
    config = OfflineConfig.from_env()
    out_root = Path(args.out) if args.out else config.data_dir / "bundles"
    out_root.mkdir(parents=True, exist_ok=True)
    ledger = RSILedger(config.data_dir / "rsi_ledger.db")
    path = export_bundle(config.data_dir, out_root, notes=args.notes, ledger=ledger)
    manifest = json.loads((path / MANIFEST_NAME).read_text(encoding="utf-8"))
    print(json.dumps({"bundle_dir": str(path), "bundle_id": manifest["bundle_id"],
                      "counts": manifest["counts"], "snapshot_id": manifest.get("snapshot_id")},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_verify(args) -> int:
    report = verify_bundle(Path(args.bundle_dir))
    printable = {k: v for k, v in report.items() if k != "manifest"}
    printable["bundle_id"] = (report.get("manifest") or {}).get("bundle_id")
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if (report["signature_ok"] and report["files_ok"] and report["constitution_match"]) else 1


def cmd_import(args) -> int:
    config = OfflineConfig.from_env()
    archive, registry, ledger = _make_ctx(config)
    report = import_bundle(
        Path(args.bundle_dir), data_dir=config.data_dir, registry=registry, archive=archive,
        ledger=ledger, activate=args.activate, max_steps=args.max_steps,
        workers=args.workers, run_gates=not args.no_gate,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("imported") else 1


def cmd_push(args) -> int:
    config = OfflineConfig.from_env()
    out_root = config.data_dir / "bundles"
    ledger = RSILedger(config.data_dir / "rsi_ledger.db")
    bundle = export_bundle(config.data_dir, out_root, notes=args.notes, ledger=ledger)
    res = _rsync(str(bundle) + "/", args.remote, dry_run=args.dry_run)
    print(json.dumps({"bundle_dir": str(bundle), "push": res}, ensure_ascii=False, indent=2))
    return 0 if res["returncode"] == 0 else 1


def cmd_pull(args) -> int:
    config = OfflineConfig.from_env()
    local_root = Path(args.local) if args.local else config.data_dir / "bundles"
    local_root.mkdir(parents=True, exist_ok=True)
    res = _rsync(args.remote, str(local_root) + "/", dry_run=args.dry_run)
    if res["returncode"] != 0 or args.dry_run:
        print(json.dumps({"rsync": res}, ensure_ascii=False, indent=2))
        return 0 if res["returncode"] == 0 else 1
    bundle = _latest_bundle(local_root)
    if bundle is None:
        print(json.dumps({"error": "NO_BUNDLE_FOUND", "local": str(local_root)}, ensure_ascii=False, indent=2))
        return 1
    archive, registry, ledger = _make_ctx(config)
    report = import_bundle(
        bundle, data_dir=config.data_dir, registry=registry, archive=archive, ledger=ledger,
        activate=args.activate, max_steps=args.max_steps, workers=args.workers,
        run_gates=not args.no_gate,
    )
    report["rsync_bytes"] = res["stdout"].strip().splitlines()[-1:] if res["stdout"] else []
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("imported") else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="3D-AICIVS 双机签名 Bundle 同步")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="导出并签名当前激活快照")
    p_exp.add_argument("--out", default=None)
    p_exp.add_argument("--notes", default="")
    p_exp.set_defaults(func=cmd_export)

    p_ver = sub.add_parser("verify", help="验签 + 哈希 + 指纹对比")
    p_ver.add_argument("bundle_dir")
    p_ver.set_defaults(func=cmd_verify)

    p_imp = sub.add_parser("import", help="导入（本地重跑三道门禁）")
    p_imp.add_argument("bundle_dir")
    p_imp.add_argument("--activate", action="store_true")
    p_imp.add_argument("--no-gate", action="store_true", help="危险：跳过本地门禁复算")
    p_imp.add_argument("--max-steps", type=int, default=12000)
    p_imp.add_argument("--workers", type=int, default=0)
    p_imp.set_defaults(func=cmd_import)

    p_push = sub.add_parser("push", help="export 后 rsync 推送到远端")
    p_push.add_argument("--remote", required=True, help="user@host:/path/to/bundles/")
    p_push.add_argument("--notes", default="")
    p_push.add_argument("--dry-run", action="store_true")
    p_push.set_defaults(func=cmd_push)

    p_pull = sub.add_parser("pull", help="从远端 rsync 拉取最新 Bundle 并导入")
    p_pull.add_argument("--remote", required=True, help="user@host:/path/to/bundles/")
    p_pull.add_argument("--local", default=None)
    p_pull.add_argument("--activate", action="store_true")
    p_pull.add_argument("--no-gate", action="store_true")
    p_pull.add_argument("--dry-run", action="store_true")
    p_pull.add_argument("--max-steps", type=int, default=12000)
    p_pull.add_argument("--workers", type=int, default=0)
    p_pull.set_defaults(func=cmd_pull)

    parser.add_argument("--port", default="2222", help="rsync over SSH 端口（默认 2222）")
    args = parser.parse_args(argv)
    _set_port(getattr(args, "port", "2222"))
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
