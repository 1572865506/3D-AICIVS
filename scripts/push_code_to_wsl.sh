#!/usr/bin/env bash
# 把 Mac 工作区代码增量同步到 WSL2 练功房（rsync over SSH）。
#
# 用途：
# - 首次布署 + 日常改代码后的增量推送，一律用同一套排除规则，避免把 Mac 的缓存、
#   虚拟环境、运行态数据、密钥、以及被 .gitignore 的真实客户货单带上练功房；
# - 默认**不删除**远端文件、**不覆盖**远端 `data/rsi`（快照/算子/模型/账本归练功房所有）。
#
# 用法：
#   bash scripts/push_code_to_wsl.sh                                  # 推到 anthony_wlsuser@192.168.5.13:2222:~/aicivs
#   bash scripts/push_code_to_wsl.sh --dry-run                        # 只看会传什么
#   bash scripts/push_code_to_wsl.sh --lite                           # 排除 38MB 的 frontend/assets
#   bash scripts/push_code_to_wsl.sh --remote aicivs-pc --port 2222 --dest ~/aicivs --delete
#   bash scripts/push_code_to_wsl.sh --verify                          # 传完在远端跑 RSI 自检
#
# 前置：Mac 上 `ssh aicivs-pc` 免密可用（见 docs/offline_lab/WSL2_DEPLOY.md §6）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="anthony_wlsuser@192.168.5.13"
DEST="~/aicivs"
PORT="2222"
MODE="standard"      # standard | lite
DELETE=0
DRY_RUN=0
VERIFY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --remote) REMOTE="${2:-}"; shift 2 ;;
    --port) PORT="${2:-2222}"; shift 2 ;;
    --dest) DEST="${2:-}"; shift 2 ;;
    --lite) MODE="lite"; shift ;;
    --full) MODE="standard"; shift ;;
    --delete) DELETE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --verify) VERIFY=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "[push] 未知参数: $1" >&2; exit 2 ;;
  esac
done

EXCLUDES=(
  # 本机虚拟环境 / 缓存 / 编辑器产物
  --exclude '.venv/' --exclude 'venv/' --exclude 'env/'
  --exclude '__pycache__/' --exclude '*.py[co]'
  --exclude '.pytest_cache/' --exclude '.mypy_cache/' --exclude '.ruff_cache/'
  --exclude '.DS_Store' --exclude 'Thumbs.db'
  --exclude '.vscode/' --exclude '.idea/'
  --exclude '.tmp*' --exclude '*.orig'
  # 运行态与密钥：练功房自己产生，Mac 的不要覆盖过去
  --exclude 'data/rsi/'
  --exclude 'data/rsi_lab_mirror/'
  --exclude 'data/*.db' --exclude 'data/*.db-shm' --exclude 'data/*.db-wal'
  --exclude 'data/selfplay/' --exclude 'data/bundles/'
  --exclude '.secrets/' --exclude 'rsi_sync_key'
  # 本机日志 / 截图 / 真实客户货单（本地验收，不入库）
  --exclude 'logs/' --exclude 'gui-test-screenshots/'
  --exclude 'tests/fixtures/real_manifests/'
  # 构建产物
  --exclude 'native/target/' --exclude '*.so' --exclude '*.dylib' --exclude '*.pyd'
  --exclude 'node_modules/'
  # 大体积 3D 资产（练功房不做前端联调时可 --lite 排除）
  --exclude 'artifacts/*.jpg' --exclude 'artifacts/*.png' --exclude 'artifacts/*.db*'
)
if [ "$MODE" = "lite" ]; then
  EXCLUDES+=(--exclude 'frontend/assets/')
fi

RSYNC_OPTS=(-az --human-readable --partial)
[ "$DELETE" -eq 1 ] && RSYNC_OPTS+=(--delete)
[ "$DRY_RUN" -eq 1 ] && RSYNC_OPTS+=(--dry-run --itemize-changes)
SSH_CMD="ssh -p ${PORT} -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30"

TARGET="${REMOTE:+$REMOTE:}$DEST"
echo "[push] $ROOT/  ->  $TARGET   (port=$PORT mode=$MODE delete=$DELETE dry_run=$DRY_RUN)"
if [ -z "${REMOTE}" ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "[push] 警告：未指定 --remote，将直接写入本地路径 $DEST" >&2
fi

rsync "${RSYNC_OPTS[@]}" -e "$SSH_CMD" "${EXCLUDES[@]}" "$ROOT/" "$TARGET/"

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[push] dry-run 结束，未写入任何文件"
  exit 0
fi

echo "[push] 传输完成。远端随后执行："
echo "        ssh -p ${PORT} ${REMOTE:-localhost} 'cd ${DEST} && source .venv/bin/activate && export PYTHONPATH=\$PWD && python scripts/rsi_cli.py status'"

if [ "$VERIFY" -eq 1 ]; then
  [ -z "$REMOTE" ] && { echo "[push] --verify 需要 --remote" >&2; exit 2; }
  echo "[push] 在远端运行 RSI 自检 ..."
  ssh -p "$PORT" -o BatchMode=yes -o ConnectTimeout=15 "$REMOTE" \
    "cd $DEST && source .venv/bin/activate && export PYTHONPATH=\$PWD && \
     python -m pytest -q tests/test_rsi_parallel_determinism.py tests/test_rsi_cmaes_gp.py \
       tests/test_rsi_daemon.py tests/test_accel_parity.py && python scripts/rsi_cli.py status"
fi
