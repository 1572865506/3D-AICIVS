#!/usr/bin/env bash
# 在 WSL2/Linux/macOS 上编译 Rust 加速核并装进当前 Python 环境。
# 用法：bash native/build.sh [--no-develop]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CRATE="$ROOT/native/aicivs_core"

if ! command -v cargo >/dev/null 2>&1; then
  echo "[build] 未检测到 cargo，请先安装 Rust: https://rustup.rs" >&2
  exit 1
fi
python3 -m pip show maturin >/dev/null 2>&1 || python3 -m pip install maturin

cd "$CRATE"
if [ "${1:-}" = "--no-develop" ]; then
  maturin build --release
else
  maturin develop --release
fi
cd "$ROOT"
AICIVS_ACCEL=auto python3 - <<'PY'
from backend.solver_v2.engine._accel import accel_info
info = accel_info()
print("[build] accel:", info)
print("[build] OK" if info["enabled"] else "[build] 警告：加速核未生效，将回退纯 Python")
PY
