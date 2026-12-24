#!/usr/bin/env bash
# 3D-AICIVS 离线 RSI daemon 启动包装脚本（WSL2 / Linux systemd 与手工试跑共用）。
#
# 用途：固定仓库根目录、注入 PYTHONPATH、激活 venv 后前台运行 daemon；
#      systemd 以 Type=simple 方式托管本脚本，SIGTERM 由 daemon 自行优雅落盘。
# 可用环境变量：
#   RSI_DAEMON_CYCLES  跑多少个周期后退出（0=无限，默认 0）
#   RSI_DAEMON_SLEEP   周期之间的休眠秒数（默认 30）
#   RSI_DAEMON_MAX_STEPS  单周期评测步数预算（默认读 RSI_OFFLINE_MAX_STEPS 或 12000）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="${PYTHONPATH:-$ROOT}"

if [ -f "$ROOT/.venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  source "$ROOT/.venv/bin/activate"
fi

CYCLES="${RSI_DAEMON_CYCLES:-0}"
SLEEP="${RSI_DAEMON_SLEEP:-30}"
MAX_STEPS="${RSI_DAEMON_MAX_STEPS:-${RSI_OFFLINE_MAX_STEPS:-12000}}"

echo "[rsi_daemon] root=$ROOT cycles=$CYCLES sleep=$SLEEP max_steps=$MAX_STEPS"
exec python3 scripts/rsi_offline_cli.py daemon start --cycles "$CYCLES" --sleep "$SLEEP" --max-steps "$MAX_STEPS"
