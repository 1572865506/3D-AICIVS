"""W5/W6 工具函数：消融决策、gap 探针选题、分类校准统计。"""
import json
from pathlib import Path

from scripts.rsi_gap_probe import _calib_steps, _pick_cases
from scripts.rsi_niche_ablation import _decide
from scripts.rsi_niche_calibration import _proportions


def test_ablation_decision_rule():
    assert _decide({"A_vs_B": {"util": {"delta": 1.0, "ci": [0.2, 1.8]}}})["decision"] == "KEEP_EXPERTS"
    assert _decide({"A_vs_B": {"util": {"delta": -1.0, "ci": [-1.8, -0.2]}}})["decision"] == "GLOBAL_CHAMPION"
    assert _decide({"A_vs_B": {"util": {"delta": 0.0, "ci": [-1.0, 1.0]}}})["decision"] == "MERGE_OR_GLOBAL"


def test_gap_probe_picks_three_per_profile():
    cases = _pick_cases()
    assert len(cases) == 24
    counts = {}
    for c in cases:
        profile = (c.get("meta") or {}).get("profile")
        counts[profile] = counts.get(profile, 0) + 1
    assert all(v == 3 for v in counts.values())
    assert len(_pick_cases(5)) == 5


def test_gap_probe_calibration_steps(tmp_path: Path):
    (tmp_path / "budget_calibration.json").write_text(
        json.dumps({"prod_equiv_steps": 1234}), encoding="utf-8")
    assert _calib_steps(tmp_path) == 1234
    assert _calib_steps(tmp_path / "missing") is None


def test_niche_proportions_sum_to_one():
    from backend.solver_v2.rsi.order_factory import generate_order
    cases = [generate_order(98000 + i) for i in range(20)]
    stats = _proportions(cases)
    assert stats["cases"] == 20
    assert abs(sum(stats["pct"].values()) - 1.0) < 1e-6


def test_threshold_search_score_range():
    from types import SimpleNamespace
    from scripts.rsi_threshold_search import _score

    feats = [SimpleNamespace(has_multistop=(i % 4 == 0), has_door_seal=False,
                             thin_item_ratio=0.1, top_cap_ratio=0.0, floor_only_ratio=0.0,
                             sku_count=5) for i in range(40)]
    thresholds = {"door_thin_ratio": 0.15, "fragile_top_cap": 0.5,
                  "fragile_floor_only": 0.5, "dense_thin_ratio": 0.4,
                  "hetero_sku_count": 20}
    ok, worst, pct, counts = _score(feats, thresholds)
    assert abs(sum(pct.values()) - 1.0) < 1e-9
    assert counts["multistop_lifo"] == 10
