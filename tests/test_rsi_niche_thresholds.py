"""A2：NICHE_THRESHOLDS 与 AGENTS.md 表格必须一致，且自然分布落在 8%~35%。"""
import re
from pathlib import Path

from backend.solver_v2.rsi.genome import NICHE_THRESHOLDS, NICHES
from backend.solver_v2.rsi.order_factory import generate_order


def _parse_agents_thresholds() -> dict:
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")
    out = {}
    for line in text.splitlines():
        if "`door_thin_seal`" in line:
            m = re.search(r"thin_item_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["door_thin_ratio"] = float(m.group(1))
        elif "`fragile_top_cap`" in line:
            m = re.search(r"top_cap_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["fragile_top_cap"] = float(m.group(1))
            m = re.search(r"floor_only_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["fragile_floor_only"] = float(m.group(1))
        elif "`dense_thin_panel`" in line:
            m = re.search(r"thin_item_ratio\s*>=\s*([0-9.]+)", line)
            if m:
                out["dense_thin_ratio"] = float(m.group(1))
        elif "`high_hetero_mixed`" in line:
            m = re.search(r"sku_count\s*>=\s*([0-9]+)", line)
            if m:
                out["hetero_sku_count"] = int(m.group(1))
    return out


def test_niche_thresholds_match_agents_md():
    agents = _parse_agents_thresholds()
    assert agents, "AGENTS.md 第二章表格未解析到阈值"
    for key, value in agents.items():
        assert NICHE_THRESHOLDS[key] == value, (key, NICHE_THRESHOLDS[key], value)


def test_natural_distribution_in_range():
    from backend.solver_v2.rsi.failure_modes import FAILURE_MODES  # noqa: F401
    from scripts.rsi_niche_calibration import _proportions

    cases = [generate_order(30000 + i) for i in range(300)]
    pct = _proportions(cases)["pct"]
    for niche in NICHES:
        assert 0.08 <= pct[niche] <= 0.35, (niche, pct[niche])
