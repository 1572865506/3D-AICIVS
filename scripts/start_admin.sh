#!/usr/bin/env bash
# 启动运营后台（含「练功房测试驱动器」的远端目标配置）。
#
# 用途：
# - 固定 8080（或指定端口）后台服务的环境变量，避免每次手敲 RSI_TEST_* 前缀；
# - 默认把测试驱动器指向 WSL2 练功房（RSI_TEST_TARGET=ssh），后台在 Mac 也能看实时进度；
# - 后台方式启动（nohup），日志落 logs/server-<port>.log，退出当前 shell 不影响服务。
#
# 用法：
#   bash scripts/start_admin.sh            # 8080，测试跑在 WSL2
#   bash scripts/start_admin.sh 8081       # 换端口
#   RSI_TEST_TARGET=local bash scripts/start_admin.sh   # 测试就跑本机
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-8080}"
cd "$ROOT"

export RSI_TEST_TARGET="${RSI_TEST_TARGET:-ssh}"
export RSI_TEST_SSH_HOST="${RSI_TEST_SSH_HOST:-anthony_wlsuser@192.168.5.13}"
export RSI_TEST_SSH_PORT="${RSI_TEST_SSH_PORT:-2222}"
export RSI_TEST_SSH_DEST="${RSI_TEST_SSH_DEST:-~/aicivs}"
export AICIVS_SAAS_MODE="${AICIVS_SAAS_MODE:-1}"
# 后台展示读「练功房镜像」；训练在 WSL2，不镜像就只能看到本机冻结的旧数据
export RSI_LAB_DATA_DIR="${RSI_LAB_DATA_DIR:-$ROOT/data/rsi_lab_mirror}"
# 局域网访问：默认开启（0 则只监听本机）。仅建议在可信内网使用，登录仍需 JWT。
export AICIVS_ALLOW_LAN="${AICIVS_ALLOW_LAN:-1}"
mkdir -p "$RSI_LAB_DATA_DIR"

# JWT 密钥：首次生成后持久化到 logs/.admin_jwt_secret，避免每次重启都掉登录态
mkdir -p logs
SECRET_FILE="$ROOT/logs/.admin_jwt_secret"
if [ ! -f "$SECRET_FILE" ]; then
  python3 -c "import secrets;print(secrets.token_hex(32))" > "$SECRET_FILE"
  chmod 600 "$SECRET_FILE"
fi
export AICIVS_JWT_SECRET="${AICIVS_JWT_SECRET:-$(cat "$SECRET_FILE")}"

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[admin] 端口 $PORT 已被占用，请先停止旧进程：" >&2
  lsof -nP -iTCP:"$PORT" -sTCP:LISTEN | tail -n +2 >&2
  exit 1
fi

# 先做一次同步让首屏有数据；后续由后台服务内的镜像线程持续刷新（见 rsi/lab_mirror.py）
bash "$ROOT/scripts/sync_lab_data.sh" >/dev/null 2>&1 || true
echo "[admin] 练功房数据镜像：${RSI_LAB_DATA_DIR}（服务内置 5s 刷新）"

mkdir -p logs
nohup python3 backend/server.py "$PORT" >> "logs/server-${PORT}.log" 2>&1 < /dev/null &
PID=$!
echo "[admin] 已启动 pid=$PID port=$PORT target=$RSI_TEST_TARGET ($RSI_TEST_SSH_HOST:$RSI_TEST_SSH_PORT)"

for _ in $(seq 1 30); do
  code=$(curl -s -o /dev/null -m 2 -w "%{http_code}" "http://127.0.0.1:${PORT}/api/v1/health" || true)
  if [ "$code" = "200" ]; then
    echo "[admin] 健康检查通过: http://localhost:${PORT}/admin.html"
    exit 0
  fi
  sleep 1
done
echo "[admin] 启动超时，请查看 logs/server-${PORT}.log" >&2
exit 1
