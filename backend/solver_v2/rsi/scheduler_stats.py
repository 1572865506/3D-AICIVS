"""
阶段调度统计（T5）：把算力从"长期零晋升"的场景/阶段挪走。

用途：
- 统计某场景某阶段最近 window 次尝试的晋升情况与"Δ 恰好为 0"的连续次数；
- 判定该阶段是否进入冷却（冷却期内跳过，冷却结束再探一次，仍零晋升则继续冷却）；
- 给 `pick_niche` 提供权重因子：最近 30 次全零晋升的场景降到 0.3 倍。

输入/输出：
- 输入：RSILedger、niche、mutation_type、当前周期
- 输出：统计字典 / 是否跳过 / 权重因子

被谁调用：
- backend/solver_v2/rsi/tuner_cmaes.py、gp_evolver.py、selfplay_loop.py、daemon.py
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_WINDOW = 20
DEFAULT_COOLDOWN = int(os.environ.get("RSI_COOLDOWN_CYCLES") or 30)
ZERO_DELTA_STREAK_LIMIT = 8
PROGRESS_WINDOW = 30
# 证据保鲜期（小时）。冷却期间该阶段不会再产生新记录，若不设保鲜期，
# 那批"零晋升"旧记录永远排不掉 → 一旦冷却就永久锁死（实测 distill 停了 12.9h、
# CMA-ES 停了 16.5h）。超过保鲜期的记录不再作为冷却依据，冷却可自愈。
EVIDENCE_MAX_AGE_H = float(os.environ.get("RSI_COOLDOWN_EVIDENCE_H") or 6.0)

# 进程内冷却记忆：key=(niche, mutation_type) -> 冷却结束周期
_COOLDOWN_UNTIL: Dict[tuple, int] = {}
_TICK = 0


def pool_epoch(ledger) -> Optional[str]:
    """当前题池的生成时间（ISO8601）。题池换了，历史零晋升证据就作废。

    为什么需要：dev 题池从 4 道固定题换成 288 道客户视角虚拟货单后，
    "最近 20 次零晋升"这个结论是**旧题库上得出的**，继续据此冷却
    等于用过期证据把新数据彻底锁死（实测重启后 CMA-ES 全被 COOLDOWN 跳过）。
    """
    try:
        base = Path(getattr(ledger, "db_path", "")).parent
        manifest = base / "virtual_orders" / "manifest.json"
        if not manifest.exists():
            return None
        return json.loads(manifest.read_text(encoding="utf-8")).get("generated_at")
    except Exception:
        return None


def _rows_after_epoch(rows, epoch: Optional[str]):
    """只保留「题池生成之后 + 保鲜期内」的记录。

    - epoch：题池换代后旧题库的结论作废；
    - 保鲜期：冷却期间不会产生新记录，必须让旧证据自然过期，否则永久锁死。
    """
    from datetime import timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=EVIDENCE_MAX_AGE_H)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    lower = max(str(epoch or ""), cutoff)

    def _ok(r):
        return str(r.get("created_at") or "") >= lower

    return [r for r in rows if _ok(r)]


def niche_phase_stats(ledger, niche: str, mutation_type: str, window: int = DEFAULT_WINDOW) -> Dict[str, Any]:
    """最近 window 次该场景该阶段的尝试统计（只统计当前题池生成之后的记录）。"""
    try:
        rows = ledger.list_generations(limit=max(200, window * 4), niche=niche)
    except Exception:
        rows = []
    rows = _rows_after_epoch(rows, pool_epoch(ledger))
    picked = [r for r in rows if str(r.get("mutation_type")) == mutation_type][:window]
    attempts = len(picked)
    promotions = sum(1 for r in picked if int(r.get("promoted") or 0) == 1)
    streak = 0
    for r in picked:
        if abs(float(r.get("delta_util") or 0.0)) < 1e-9:
            streak += 1
        else:
            break
    return {"attempts": attempts, "promotions": promotions, "zero_delta_streak": streak,
            "window": window}


def should_skip_phase(ledger, niche: str, mutation_type: str, cycle: Optional[int] = None,
                      window: int = DEFAULT_WINDOW) -> bool:
    """冷却判定：窗口内零晋升或 Δ 连续为 0 → 冷却 `RSI_COOLDOWN_CYCLES` 个周期。"""
    global _TICK
    _TICK += 1
    key = (niche, mutation_type)
    now = int(cycle) if cycle is not None else _TICK
    until = _COOLDOWN_UNTIL.get(key)
    if until is not None and now < until:
        return True
    stats = niche_phase_stats(ledger, niche, mutation_type, window)
    if stats["attempts"] == 0:
        return False
    if stats["promotions"] == 0 or stats["zero_delta_streak"] >= ZERO_DELTA_STREAK_LIMIT:
        _COOLDOWN_UNTIL[key] = now + DEFAULT_COOLDOWN
        return True
    _COOLDOWN_UNTIL.pop(key, None)
    return False


def niche_progress_factor(ledger, niche: str, window: int = PROGRESS_WINDOW) -> float:
    """场景权重因子：最近 window 次所有阶段都零晋升时降权到 0.3。"""
    try:
        rows = ledger.list_generations(limit=max(200, window * 4), niche=niche)
    except Exception:
        return 1.0
    rows = _rows_after_epoch(rows, pool_epoch(ledger))[:window]
    if not rows:
        return 1.0
    promoted = sum(1 for r in rows if int(r.get("promoted") or 0) == 1)
    return 0.3 if promoted == 0 else 1.0


def cooldown_snapshot() -> Dict[str, int]:
    """便于诊断：当前仍在冷却中的 (niche, phase) -> 结束周期。"""
    return {f"{k[0]}:{k[1]}": v for k, v in _COOLDOWN_UNTIL.items()}


def reset_cooldowns() -> None:
    """测试/重启后重置（模块级状态，本就不跨进程）。"""
    _COOLDOWN_UNTIL.clear()
