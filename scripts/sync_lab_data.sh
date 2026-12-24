#!/usr/bin/env bash
# 把 WSL2 练功房的 RSI 运行态增量镜像到 Mac（供 admin 后台实时展示）。
#
# 为什么需要：后台服务跑在 Mac，而训练跑在 WSL2。若不镜像，后台读的是 Mac 本机
# 那份早已冻结的 data/rsi（本次排查发现它停在 Gen-7 两天），页面自然"怎么都不动"。
#
# 用法：
#   bash scripts/sync_lab_data.sh                 # 同步一次
#   bash scripts/sync_lab_data.sh --loop 5        # 每 5 秒同步（后台常驻）
#   bash scripts/sync_lab_data.sh --watch         # 前台看每次同步日志
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="${REMOTE:-anthony_wlsuser@192.168.5.13}"
PORT="${PORT:-2222}"
DEST="${DEST:-~/aicivs}"
MIRROR="${MIRROR:-$ROOT/data/rsi_lab_mirror}"
LOOP=0
INTERVAL=5
VERBOSE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --loop) LOOP=1; INTERVAL="${2:-5}"; shift 2 ;;
    --interval) INTERVAL="${2:-5}"; shift 2 ;;
    --mirror) MIRROR="${2:-}"; shift 2 ;;
    --watch) VERBOSE=1; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "[sync] 未知参数: $1" >&2; exit 2 ;;
  esac
done

SSH_CMD="ssh -p $PORT -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=30"

sync_once() {
  local rc=0
  mkdir -p "$MIRROR"/{snapshots,operators,models,daemon,reports}
  # 账本：先让练功房做一致性快照，再拉到镜像（避免拷贝 WAL 半状态）
  $SSH_CMD "$REMOTE" "cd $DEST && (.venv/bin/python scripts/rsi_ledger_snapshot.py >/dev/null 2>&1 || python3 scripts/rsi_ledger_snapshot.py >/dev/null 2>&1)" >/dev/null 2>&1

  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/active_champion.json" "$MIRROR/" 2>/dev/null || rc=1
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/daemon/live.json" "$MIRROR/daemon/" 2>/dev/null
  # 逐周期报告：健康巡检靠它判断"某阶段是否真的跑过"，账本行数不能替代
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/daemon/state.json" "$MIRROR/daemon/" 2>/dev/null
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/reports/train_progress.json" "$MIRROR/reports/" 2>/dev/null
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/reports/champion_board.json" "$MIRROR/reports/" 2>/dev/null
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/snapshots/" "$MIRROR/snapshots/" 2>/dev/null
  # 虚拟货单池（考题目录）：训练工作台要展示"我们有哪些考题"
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/virtual_orders/" "$MIRROR/virtual_orders/" 2>/dev/null
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/operators/" "$MIRROR/operators/" 2>/dev/null
  rsync -az -e "$SSH_CMD" "$REMOTE:$DEST/data/rsi/models/" "$MIRROR/models/" 2>/dev/null
  # GP 产物只同步最近几十个：健康巡检靠它判断"代码进化是否 100% 无效"，
  # 全量同步会随世代无限增长（练功房已累积上千个 gp_*.json）
  rsync -az -e "$SSH_CMD" --include='gp_*.json' --exclude='*' \
    "$REMOTE:$DEST/data/rsi/gp/" "$MIRROR/gp/" 2>/dev/null
  # 必须清掉本地旧 WAL/SHM 再覆盖主库：残留的 -wal 会被 SQLite 回放，
  # 导致新库被旧事务覆盖，表现为「文件有 4.6MB 但查出来 0 行」的假空库
  rm -f "$MIRROR/rsi_ledger.db-wal" "$MIRROR/rsi_ledger.db-shm"
  rsync -az -e "$SSH_CMD" "$REMOTE:/tmp/rsi_ledger_snapshot.db" "$MIRROR/rsi_ledger.db" 2>/dev/null
  rm -f "$MIRROR/rsi_ledger.db-wal" "$MIRROR/rsi_ledger.db-shm"
  date -u +%Y-%m-%dT%H:%M:%SZ > "$MIRROR/.last_sync"
  return $rc
  if [ "$VERBOSE" -eq 1 ]; then
    echo "[sync] $(date +%H:%M:%S) -> $MIRROR"
  fi
}

if [ "$LOOP" -eq 0 ]; then
  sync_once
  echo "[sync] 完成: $MIRROR ($(cat "$MIRROR/.last_sync" 2>/dev/null))"
  exit 0
fi

echo "[sync] 常驻镜像中：每 ${INTERVAL}s -> ${MIRROR}（Ctrl+C 停止）"
while true; do
  sync_once
  sleep "$INTERVAL"
done
