#!/usr/bin/env bash
# Mac 侧一键跑练功房测试：推送代码 → 远端执行 → **实时回显进度** → 拉回 HTML 报告。
#
# 为什么需要它：直接在 WSL2 里跑测试时 Mac 端只看得到最后一句话，过程是黑盒。
# 本脚本用 ssh 管道把每个阶段的进度实时打到你的终端，并把 report.html 拉回本地自动打开。
#
# 用法：
#   bash scripts/rsi_test_lab.sh                       # smoke（约 3-5 分钟）
#   bash scripts/rsi_test_lab.sh --profile standard    # 约 15-20 分钟
#   bash scripts/rsi_test_lab.sh --skip gp,daemon      # 跳过慢阶段
#   bash scripts/rsi_test_lab.sh --attach              # 附着到最近一次运行的实时日志
#   bash scripts/rsi_test_lab.sh --no-open             # 不自动打开浏览器
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="anthony_wlsuser@192.168.5.13"
PORT="2222"
DEST="~/aicivs"
PROFILE="smoke"
EXTRA=""
ATTACH=0
OPEN_HTML=1
SKIP_PUSH=0

while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:-smoke}"; shift 2 ;;
    --remote) REMOTE="${2:-}"; shift 2 ;;
    --port) PORT="${2:-2222}"; shift 2 ;;
    --dest) DEST="${2:-~/aicivs}"; shift 2 ;;
    --skip) EXTRA="${EXTRA} --skip ${2:-}"; shift 2 ;;
    --max-steps) EXTRA="${EXTRA} --max-steps ${2:-}"; shift 2 ;;
    --niche) EXTRA="${EXTRA} --niche ${2:-}"; shift 2 ;;
    --attach) ATTACH=1; shift ;;
    --no-open) OPEN_HTML=0; shift ;;
    --no-push) SKIP_PUSH=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "[lab] 未知参数: $1" >&2; exit 2 ;;
  esac
done

SSH="ssh -p ${PORT} -o BatchMode=yes -o ConnectTimeout=15"

if [ "${ATTACH}" -eq 1 ]; then
  echo "[lab] 附着到远端最近一次测试日志（Ctrl+C 退出，不影响测试进程）"
  $SSH "${REMOTE}" "ls -t ${DEST}/logs/lab_test_*.log 2>/dev/null | head -1 | xargs -r tail -n 80 -f" || \
    echo "[lab] 远端没有找到 logs/lab_test_*.log" >&2
  exit 0
fi

if [ "${SKIP_PUSH}" -eq 0 ]; then
  echo "[lab] 1/4 推送代码 ..."
  bash "${ROOT}/scripts/push_code_to_wsl.sh" --remote "${REMOTE}" --port "${PORT}" --dest "${DEST}" >/dev/null 2>&1 \
    || { echo "[lab] 推送失败，检查 ssh -p ${PORT} ${REMOTE}" >&2; exit 1; }
fi

RUN_ID="$(date +%Y%m%dT%H%M%S)"
mkdir -p "${ROOT}/logs"
LOCAL_LOG="${ROOT}/logs/lab_test_${PROFILE}_${RUN_ID}.log"
echo "[lab] 2/4 远端执行（profile=${PROFILE}, run_id=${RUN_ID}）— 下面是实时进度"
echo "-----------------------------------------------------------------------"

$SSH "${REMOTE}" "mkdir -p ${DEST}/logs && cd ${DEST} && source .venv/bin/activate && export PYTHONPATH=\$PWD && \
  python scripts/rsi_test_driver.py --profile ${PROFILE} --run-id ${RUN_ID} ${EXTRA} 2>&1 | \
  tee ${DEST}/logs/lab_test_${RUN_ID}.log" | tee "${LOCAL_LOG}"
RC=${PIPESTATUS[0]}

echo "-----------------------------------------------------------------------"
echo "[lab] 3/4 拉回报告 ..."
mkdir -p "${ROOT}/data/rsi/reports"
rsync -az -e "ssh -p ${PORT} -o BatchMode=yes" \
  "${REMOTE}:${DEST}/data/rsi/reports/${RUN_ID}/" "${ROOT}/data/rsi/reports/${RUN_ID}/" 2>/dev/null || \
  echo "[lab] 报告回传失败（远端路径: ${DEST}/data/rsi/reports/${RUN_ID}）" >&2

REPORT="${ROOT}/data/rsi/reports/${RUN_ID}/report.html"
echo "[lab] 4/4 完成：exit=${RC}"
echo "       本地日志 : ${LOCAL_LOG}"
echo "       HTML 报告: ${REPORT}"
if [ -f "${ROOT}/data/rsi/reports/${RUN_ID}/summary.json" ]; then
  python3 - "${ROOT}/data/rsi/reports/${RUN_ID}/summary.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
print(f"       结果     : {s['passed']} passed / {s['failed']} failed / {s['skipped']} skipped，共 {s['seconds']}s")
for r in s["results"]:
    icon = {"PASS": "✅", "FAIL": "❌", "SKIP": "⏭"}.get(r["status"], "•")
    metrics = " ".join(f"{k}={v}" for k, v in list(r["metrics"].items())[:5])
    print(f"         {icon} {r['name']:24s} {r['seconds']:>7}s  {metrics}")
PY
fi
if [ "${OPEN_HTML}" -eq 1 ] && [ -f "${REPORT}" ]; then
  command -v open >/dev/null 2>&1 && open "${REPORT}"
fi
exit "${RC}"
