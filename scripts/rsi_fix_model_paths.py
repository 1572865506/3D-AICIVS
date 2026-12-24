"""
W1.1 模型元数据迁移：为 `data/rsi/models/*.json` 补齐 `npz_file` 相对文件名字段。

用途：
- 历史模型元数据里的 `npz_path` 是练功房绝对路径（换机即失效）；本脚本把
  `npz_file`（仅文件名）写入元数据，加载端优先按 `data_dir/models/<npz_file>` 解析；
- 写入使用 `.tmp` + `os.replace` 原子替换，可重复执行（幂等），不会改动已存在的 npz_file。

输入/输出：
- 输入：`--data-dir`（默认 RSI_DATA_DIR 或 data/rsi）、`--dry-run`
- 输出：迁移统计（扫描/补齐/跳过/缺权重）+ 逐条日志

被谁调用：
- 运维手工执行一次；CI/部署脚本可在推送后调用
"""
import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def migrate(data_dir: Path, *, dry_run: bool = False) -> Dict[str, int]:
    """扫描并补齐 npz_file 字段，返回统计。"""
    models_dir = Path(data_dir) / "models"
    stats = {"scanned": 0, "patched": 0, "already": 0, "no_npz": 0, "missing_file": 0}
    if not models_dir.exists():
        return stats
    for meta_path in sorted(models_dir.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        stats["scanned"] += 1
        npz_path = str(meta.get("npz_path") or "").strip()
        if not npz_path:
            stats["no_npz"] += 1
            continue
        if meta.get("npz_file"):
            stats["already"] += 1
            continue
        npz_file = Path(npz_path).name
        if not (models_dir / npz_file).exists():
            stats["missing_file"] += 1
        meta["npz_file"] = npz_file
        if not dry_run:
            _atomic_write_json(meta_path, meta)
        stats["patched"] += 1
        print(f"[migrate] {meta_path.name} -> npz_file={npz_file}")
    return stats


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W1.1 模型元数据 npz_file 迁移")
    parser.add_argument("--data-dir", default=str(Path(os.environ.get("RSI_DATA_DIR") or (PROJECT_ROOT / "data" / "rsi"))))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    stats = migrate(Path(args.data_dir), dry_run=args.dry_run)
    print(json.dumps({"data_dir": args.data_dir, **stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
