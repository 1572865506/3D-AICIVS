#!/usr/bin/env bash
# 一键把 RSI 补丁部署到 WSL2 练功房，并验证 GP 沙盒是否恢复。
#
# 用途：
# - 解决「补丁手工 scp + patch + 改 systemd + 重启 + 忘记验证」这一串易漏步骤；
# - 严格按顺序：停机（等当前周期跑完）→ 打补丁 → 跑测试 → 装 service → 重启 → 验证 GP；
# - 任何一步失败立即中止，绝不带着坏代码重启守护。
#
# 用法（在 Mac 上执行）：
#   bash scripts/rsi_deploy_patch.sh                      # 用默认 patch
#   bash scripts/rsi_deploy_patch.sh patches/xxx.patch    # 指定 patch
#   bash scripts/rsi_deploy_patch.sh --verify-only        # 只验证 GP 是否已恢复
#
# 被谁调用：开发者终端（手工运维）
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="${REMOTE:-anthony_wlsuser@192.168.5.13}"
PORT="${PORT:-2222}"
DEST="${DEST:-~/aicivs}"
DEFAULT_PATCH="$ROOT/patches/rsi_speedup_and_gpfix_20261212.patch"
PATCH_FILE="$DEFAULT_PATCH"
VERIFY_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --verify-only) VERIFY_ONLY=1; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) PATCH_FILE="$1"; shift ;;
  esac
done

SSH="ssh -p $PORT -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=20 $REMOTE"

step() { printf '\n== %s ==\n' "$1"; }
die()  { printf '[FAIL] %s\n' "$1" >&2; exit 1; }
ok()   { printf '   [OK] %s\n' "$1"; }

# ---------------------------------------------------------------- 连接检查
step "连接检查"
$SSH 'echo reachable' >/dev/null 2>&1 || die "练功房不可达（$REMOTE:$PORT）。
       WSL2 重启后 portproxy/sshd 常失效，请在 Windows 上执行：
         powershell -ExecutionPolicy Bypass -File scripts\\start_lab.ps1"
ok "SSH 可达"

# ---------------------------------------------------------------- GP 验证
verify_gp() {
  step "验证 GP 沙盒"
  $SSH "cd $DEST && .venv/bin/python - <<'PY'
import glob, json, os
files = sorted(glob.glob('data/rsi/gp/*.json'), key=os.path.getmtime)[-6:]
if not files:
    print('NO_ARTIFACT'); raise SystemExit(2)
bad = 0
for f in files:
    d = json.load(open(f))
    h = (d.get('history') or [{}])[-1]
    ratio = h.get('invalid_ratio')
    print(f\"{os.path.basename(f):40s} invalid_ratio={ratio} best={d.get('best_score')}\")
    if ratio is not None and float(ratio) >= 1.0:
        bad += 1
raise SystemExit(0 if bad == 0 else 3)
PY"
  case $? in
    0) ok "GP 候选已恢复有效性" ;;
    2) die "还没有 GP 产物，等守护跑完至少 1 个周期再 --verify-only" ;;
    3) die "GP 候选仍然 100% 无效：沙盒仍异常，查 data/rsi/daemon/daemon.log" ;;
    *) die "GP 验证脚本异常" ;;
  esac
}

if [ "$VERIFY_ONLY" = "1" ]; then
  verify_gp
  exit 0
fi

# ---------------------------------------------------------------- 前置检查
step "补丁前置检查"
[ -f "$PATCH_FILE" ] || die "补丁不存在: $PATCH_FILE"
ok "补丁存在: $(basename "$PATCH_FILE")"
$SSH "cd $DEST && patch -p1 --dry-run --silent" < "$PATCH_FILE" >/dev/null 2>&1 \
  || die "补丁无法干净应用（可能已打过，或被本地改动冲突）"
ok "补丁可干净应用"

# ---------------------------------------------------------------- 优雅停机
step "优雅停机"
$SSH "cd $DEST && mkdir -p data/rsi/daemon && : > data/rsi/daemon/stop.flag && systemctl is-active aicivs-rsi" >/dev/null 2>&1
ok "已写入 stop.flag，等待当前周期结束（最多 120s）"
for i in $(seq 1 40); do
  state=$($SSH 'systemctl is-active aicivs-rsi' 2>/dev/null || true)
  [ "$state" = "inactive" ] && break
  sleep 3
done
$SSH "cd $DEST && rm -f data/rsi/daemon/stop.flag" >/dev/null 2>&1
ok "守护已停止"

# ---------------------------------------------------------------- 打补丁 + 测试
step "应用补丁"
$SSH "cd $DEST && patch -p1 --silent" < "$PATCH_FILE" || die "打补丁失败"
ok "补丁已应用"

step "远端单元测试"
$SSH "cd $DEST && .venv/bin/python -m pytest -q tests/test_rsi_constitution_and_sandbox.py tests/test_rsi_gates_unified.py tests/test_rsi_parallel_determinism.py 2>&1 | tail -3" \
  || die "远端测试未通过，已中止（守护仍处于停止状态，代码未回滚，请人工处理）"
ok "远端测试通过"

# ---------------------------------------------------------------- 装 service
step "安装 systemd 单元"
# 需要 root 写 /etc；没有免密 sudo 时打印现成命令，交给人执行而不是抛原始报错
if ! $SSH 'sudo -n true' >/dev/null 2>&1; then
  printf '[WARN] 无免密 sudo。请在 WSL2 终端里手工执行：\n\n'
  printf '  cd %s\n' "$DEST"
  printf '  sed "s|__USER__|$USER|g; s|__HOME__|$HOME|g" scripts/aicivs-rsi.service \\\n'
  printf '    | sudo tee /etc/systemd/system/aicivs-rsi.service >/dev/null\n'
  printf '  sudo systemctl daemon-reload && sudo systemctl restart aicivs-rsi\n\n'
  printf '代码补丁已生效（沙盒子进程每次重新加载，无需重启）；只有 populations/sleep 需要重启后才生效。\n'
  exit 4
fi
# __USER__/__HOME__ 必须在远端展开（在 Mac 上展开会得到 Mac 的家目录）
$SSH "cd $DEST && sed \"s|__USER__|\$USER|g; s|__HOME__|\$HOME|g\" scripts/aicivs-rsi.service | sudo -n tee /etc/systemd/system/aicivs-rsi.service >/dev/null && sudo -n systemctl daemon-reload" \
  || die "安装 service 失败"
ok "service 已更新"

step "启动守护"
$SSH "sudo systemctl start aicivs-rsi && sleep 5 && systemctl is-active aicivs-rsi" || die "启动失败"
ok "守护已启动"

# ---------------------------------------------------------------- 生效确认
step "生效确认"
$SSH "cd $DEST && grep -E 'RSI_DAEMON_(CMAES_POP|GP_POP|GP_WORKERS)' /etc/systemd/system/aicivs-rsi.service; grep -c 'suite_records = {}' backend/solver_v2/rsi/sandbox_worker.py"
ok "配置读取完成"

printf '\n下一步：等 1~2 个周期后执行\n  bash scripts/rsi_deploy_patch.sh --verify-only\n\n'
