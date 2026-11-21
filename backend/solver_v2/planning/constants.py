"""订单规划模块共享常量。"""

from __future__ import annotations

# 最后一柜低于该利用率时，尝试降柜型/合并。
LAST_CONTAINER_PROBE_FILL = 0.60
CONSOLIDATE_BELOW_FILL = 0.75
# 每步最多尝试的柜型数，避免组合爆炸。
MAX_OPTIONS_PER_STEP = 3
# 单次求解的最小预算（秒）；低于该值直接视为超时。
MIN_SOLVE_BUDGET_S = 0.5
