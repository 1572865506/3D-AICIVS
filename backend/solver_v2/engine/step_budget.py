"""
确定性执行步数与挂钟超时双预算控制器（RSI 内核基础设施）。

用途：
- 在练功房与沙盒评测中提供 100% 确定性的操作步数上限（max_steps），消除机器负载抖动；
- 在线上生产环境中配合挂钟时间上限（wall_timeout_s）防止极端货单超时卡死；
- `deterministic=True` 离线模式下，挂钟上限自动放宽 `wall_factor` 倍（默认 10×），
  仅作防死锁保险，评测结果完全由步数主导，从而保证 12 进程抢核时同基因组同分数。

输入/输出：
- 输入：max_steps（可选步数上限）, wall_timeout_s（挂钟超时秒数）, deterministic
- 输出：ExecutionBudget 实例，通过 consume() 与 exhausted 控制搜索终止

被谁调用：
- backend/solver_v2/engine/construct.py、id_beam.py、lns.py、
  backend/solver_v2/rsi/curriculum.py、facade.py、parallel_eval.py
"""
from dataclasses import dataclass, field
import time
from typing import Optional


@dataclass
class ExecutionBudget:
    """确定性步数定额 + 挂钟安全硬上限控制器。"""

    max_steps: Optional[int] = None
    wall_timeout_s: float = 15.0
    steps_used: int = 0
    started_at: float = field(default_factory=time.perf_counter)
    deterministic: bool = False
    wall_factor: float = 10.0

    @property
    def wall_limit_s(self) -> float:
        """有效挂钟上限：确定性模式下放宽为保险阈值（<=0 表示关闭挂钟约束）。"""
        if self.wall_timeout_s <= 0.0:
            return 0.0
        return float(self.wall_timeout_s) * (float(self.wall_factor) if self.deterministic else 1.0)

    @property
    def hard_deadline(self) -> float:
        """绝对挂钟截止时刻（perf_counter 时间轴）；无约束时返回 inf。"""
        limit = self.wall_limit_s
        if limit <= 0.0:
            return float("inf")
        return self.started_at + limit

    @property
    def exhausted(self) -> bool:
        """只读检查：预算是否已耗尽（不增加步数计数）。"""
        if self.max_steps is not None and self.steps_used >= self.max_steps:
            return True
        limit = self.wall_limit_s
        if limit > 0.0 and (time.perf_counter() - self.started_at) >= limit:
            return True
        return False

    def consume(self, cost: int = 1) -> bool:
        """消耗指定步数并返回当前是否仍允许继续执行。"""
        self.steps_used += max(0, int(cost))
        if self.max_steps is not None and self.steps_used > self.max_steps:
            return False
        limit = self.wall_limit_s
        if limit > 0.0 and (time.perf_counter() - self.started_at) >= limit:
            return False
        return True

    def remaining_seconds(self) -> float:
        """返回剩余挂钟秒数（最小为 0.0；无挂钟约束时返回 0.0）。"""
        limit = self.wall_limit_s
        if limit <= 0.0:
            return 0.0
        return max(0.0, limit - (time.perf_counter() - self.started_at))
