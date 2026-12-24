"""
用途: 汇总练功房北极星（North Star）评测报告，供运营后台北极星看板消费。
输入: 可选 data_dir（默认 RSI_LAB_DATA_DIR / RSI_DATA_DIR / data/rsi）与历史报告数量限制。
输出: 最新报告的紧凑摘要（整体/画像/场景分组、真实订单子集、红旗与裁决）及报告历史列表。
被谁调用: backend/api/rsi_admin_api.py（GET /api/v1/admin/rsi/north_star）与单元测试。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR

_METRICS = ("util", "gap", "rigid")
_BUDGETS = ("train", "prod")
_BASELINES = ("vs_seed", "vs_legacy")


def _base_dir(data_dir: Optional[str | Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir)
    raw = os.environ.get("RSI_LAB_DATA_DIR") or os.environ.get("RSI_DATA_DIR")
    return Path(raw) if raw else Path(DEFAULT_RSI_DATA_DIR)


def _report_dirs(data_dir: Optional[str | Path] = None) -> List[Path]:
    """返回报告目录候选：显式 data_dir 只读自身；环境镜像缺失时回退本机 data/rsi。"""
    if data_dir is not None:
        return [Path(data_dir) / "reports" / "north_star"]
    dirs: List[Path] = []
    for raw in (
        os.environ.get("RSI_LAB_DATA_DIR"),
        os.environ.get("RSI_DATA_DIR"),
        str(DEFAULT_RSI_DATA_DIR),
    ):
        if not raw:
            continue
        candidate = Path(raw) / "reports" / "north_star"
        if candidate not in dirs:
            dirs.append(candidate)
    return dirs


def _find_report_paths(data_dir: Optional[str | Path] = None) -> tuple[Path, List[Path]]:
    """按候选顺序找第一个含 JSON 报告的目录，避免镜像目录缺 reports/north_star 时误报空。"""
    dirs = _report_dirs(data_dir)
    for directory in dirs:
        if not directory.exists():
            continue
        paths = sorted(
            directory.glob("*.json"),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        if paths:
            return directory, paths
    return (dirs[0] if dirs else Path(DEFAULT_RSI_DATA_DIR) / "reports" / "north_star"), []


def load_latest_north_star_report(data_dir: Optional[str | Path] = None):
    """返回 (报告路径, 解析后的 dict)；无报告或解析失败时对应项为 None。"""
    _directory, paths = _find_report_paths(data_dir)
    if not paths:
        return None, None
    path = paths[0]
    return path, _safe_load(path)


def _safe_load(path: Path) -> Optional[Dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _metric_status(metric: Any) -> Dict[str, Any]:
    raw = metric if isinstance(metric, dict) else {}
    delta = _num(raw.get("delta"))
    ci_raw = raw.get("ci") if isinstance(raw.get("ci"), list) else []
    ci: List[Optional[float]] = []
    for idx in range(2):
        try:
            ci.append(float(ci_raw[idx]))
        except (IndexError, TypeError, ValueError):
            ci.append(None)
    p_raw = raw.get("p")
    try:
        p = float(p_raw) if p_raw is not None else None
    except (TypeError, ValueError):
        p = None
    significant = ci[0] is not None and ci[1] is not None and (ci[0] > 0 or ci[1] < 0)
    if significant and delta > 0:
        direction = "positive"
    elif significant and delta < 0:
        direction = "negative"
    else:
        direction = "flat"
    return {
        "delta": round(delta, 4),
        "ci": [round(v, 4) if v is not None else None for v in ci],
        "p": round(p, 6) if p is not None else None,
        "wins": int(_num(raw.get("wins"), 0)),
        "ties": int(_num(raw.get("ties"), 0)),
        "losses": int(_num(raw.get("losses"), 0)),
        "significant": significant,
        "direction": direction,
    }


def _baseline_block(block: Any) -> Dict[str, Any]:
    raw = block if isinstance(block, dict) else {}
    out: Dict[str, Any] = {"cases": int(_num(raw.get("cases"), 0))}
    for baseline in _BASELINES:
        metrics = raw.get(baseline) if isinstance(raw.get(baseline), dict) else {}
        out[baseline] = {key: _metric_status(metrics.get(key)) for key in _METRICS}
    out["champion_invalid"] = int(_num(raw.get("champion_invalid"), 0))
    out["champion_hard"] = int(_num(raw.get("champion_hard"), 0))
    out["champion_zero"] = int(_num(raw.get("champion_zero"), 0))
    return out


def _group_blocks(summary: Dict[str, Any], group: str) -> Dict[str, Any]:
    raw = summary.get(group) if isinstance(summary.get(group), dict) else {}
    return {name: _baseline_block(block) for name, block in raw.items() if isinstance(block, dict)}


def _budget_block(summary: Dict[str, Any], budget: str) -> Dict[str, Any]:
    raw = summary.get(budget) if isinstance(summary.get(budget), dict) else {}
    overall = raw.get("overall") if isinstance(raw.get("overall"), dict) else {}
    return {
        "overall": _baseline_block(overall.get("ALL") or {}),
        "profiles": _group_blocks(raw, "profiles"),
        "niches": _group_blocks(raw, "niches"),
    }


def _verdict(summary: Dict[str, Any], red_flags: List[Any]) -> Dict[str, Any]:
    if red_flags:
        return {
            "status": "red",
            "title": "存在红旗项",
            "detail": "报告包含 %d 个红旗项，先处理红旗再讨论晋升。" % len(red_flags),
        }
    seed = {}
    for budget in _BUDGETS:
        block = (summary.get(budget) or {}).get("overall") or {}
        seed[budget] = (block.get("vs_seed") or {}).get("util") or _metric_status({})
    dirs = {seed[budget]["direction"] for budget in _BUDGETS}
    if "positive" in dirs and "negative" in dirs:
        return {
            "status": "conflict",
            "title": "训练 / 生产口径方向相反",
            "detail": "两档冠军对种子的 Δutil 方向相反，不能据此晋升。",
        }
    if all(seed[budget]["significant"] and seed[budget]["direction"] == "positive" for budget in _BUDGETS):
        return {
            "status": "win",
            "title": "冠军显著优于种子",
            "detail": "训练与生产口径的 Δutil 置信区间均高于 0。",
        }
    if all(seed[budget]["significant"] and seed[budget]["direction"] == "negative" for budget in _BUDGETS):
        return {
            "status": "loss",
            "title": "冠军显著落后于种子",
            "detail": "训练与生产口径的 Δutil 置信区间均低于 0。",
        }
    return {
        "status": "inconclusive",
        "title": "冠军对种子未达显著",
        "detail": "训练与生产口径的 Δutil 置信区间均跨 0；继续积累样本或检查分组差异。",
    }


def build_north_star_view(data_dir: Optional[str | Path] = None, history_limit: int = 20) -> Dict[str, Any]:
    """读取最新北极星报告并返回看板所需的紧凑数据与历史列表。"""
    report_dir, paths = _find_report_paths(data_dir)
    if not paths:
        return {"report": None, "history": [], "report_dir": str(report_dir), "message": "暂无北极星报告"}

    latest = paths[0]
    payload = _safe_load(latest)
    if payload is None:
        return {"report": None, "history": [], "message": "报告解析失败：%s" % latest.name}

    summary_raw = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    summary = {budget: _budget_block(summary_raw, budget) for budget in _BUDGETS}
    red_flags = payload.get("red_flags") if isinstance(payload.get("red_flags"), list) else []
    real_raw = payload.get("real_holdout") if isinstance(payload.get("real_holdout"), dict) else {}
    real_summary = real_raw.get("summary") if isinstance(real_raw.get("summary"), dict) else {}
    real_overall = real_summary.get("overall") if isinstance(real_summary.get("overall"), dict) else {}

    report = {
        "file": latest.name,
        "date": payload.get("date") or latest.stem,
        "generated_at": payload.get("generated_at"),
        "cases": int(_num(payload.get("cases"), 0)),
        "fixed": int(_num(payload.get("fixed"), 0)),
        "rotating": int(_num(payload.get("rotating"), 0)),
        "budgets": payload.get("budgets") if isinstance(payload.get("budgets"), dict) else {},
        "red_flags": red_flags,
        "summary": summary,
        "real_holdout": {
            "cases": int(_num(real_raw.get("cases"), 0)),
            "overall": _baseline_block(real_overall.get("ALL") or {}),
        } if real_raw else None,
        "verdict": _verdict(summary, red_flags),
    }

    history = []
    for path in paths[:max(1, int(history_limit))]:
        item = _safe_load(path) if path != latest else payload
        meta = item or {}
        history.append({
            "file": path.name,
            "date": meta.get("date") or path.stem,
            "generated_at": meta.get("generated_at"),
            "cases": int(_num(meta.get("cases"), 0)),
            "modified_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
            "latest": path == latest,
        })
    return {"report": report, "history": history}


__all__ = ["build_north_star_view", "load_latest_north_star_report"]
