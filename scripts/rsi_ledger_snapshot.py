#!/usr/bin/env python3
"""
在练功房侧对 SQLite 账本做**一致性快照**（供 Mac 后台镜像读取）。

为什么需要：`rsi_ledger.db` 处于 WAL 模式且守护进程持续写入，
直接 rsync 单个 `.db` 文件会拷到「半提交」状态甚至损坏。
本脚本用 sqlite3 的 `backup()` API 生成一份事务一致的副本。

输入/输出：
- 输入：源库路径（默认 data/rsi/rsi_ledger.db）、输出路径（默认 /tmp/rsi_ledger_snapshot.db）
- 输出：一致的快照文件

被谁调用：
- scripts/sync_lab_data.sh（Mac 侧镜像同步）、scripts/rsi_sync.py（导出 Bundle 时可选）
"""
from pathlib import Path
import sqlite3
import sys


def main() -> int:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "data/rsi/rsi_ledger.db")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/rsi_ledger_snapshot.db")
    if not src.exists():
        print(f"源账本不存在: {src}", file=sys.stderr)
        return 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    print(str(dst))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
