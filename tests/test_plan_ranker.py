"""P1 小型候选排序器：训练、推理、影子排序回归。"""

from __future__ import annotations

import json
from pathlib import Path

from backend.solver_v2.evaluation.plan_ranker import (
    LinearPlanRanker,
    extract_features,
    heuristic_score,
    load_ranker,
    shadow_rank,
    train_logistic,
)


def _rows():
    rows = []
    for g in range(3):
        rows.append({
            "group_id": f"g{g}",
            "label": 1,
            "features": {
                "utilization": 92.0, "placedCount": 2100, "rigidRatioPct": 99.5,
                "score": 72.0, "planQualityScore": 70.0,
                "gateVerdict": "PASS", "profile": "SAFETY_FIRST", "recommended": True,
            },
        })
        rows.append({
            "group_id": f"g{g}",
            "label": 0,
            "features": {
                "utilization": 84.0, "placedCount": 1900, "rigidRatioPct": 88.0,
                "score": 55.0, "planQualityScore": 45.0,
                "gateVerdict": "REJECT", "profile": "VOLUME_FIRST", "recommended": False,
            },
        })
    # 训练行需要 features 里带 gate 的 one-hot 形态；extract_features 由 plan meta 生成，
    # 这里直接补上训练函数使用的固定字段。
    for r in rows:
        f = r["features"]
        gate = f.pop("gateVerdict")
        f["gate_pass"] = 1.0 if gate == "PASS" else 0.0
        f["gate_warn"] = 1.0 if gate == "WARN" else 0.0
        f["gate_reject"] = 1.0 if gate == "REJECT" else 0.0
        f["system_recommended"] = 1.0 if f.pop("recommended") else 0.0
        profile = f.pop("profile")
        f["profile_volume"] = 1.0 if profile == "VOLUME_FIRST" else 0.0
        f["profile_balanced"] = 1.0 if profile == "BALANCED" else 0.0
        f["profile_safety"] = 1.0 if profile == "SAFETY_FIRST" else 0.0
    return rows


def test_train_logistic_ranks_expert_choice_first():
    model = train_logistic(_rows(), epochs=400)
    assert model["metrics"]["pairwise_accuracy"] == 1.0
    ranker = LinearPlanRanker(model)
    good = {"key": "good", "utilization": 92, "placedCount": 2100, "rigidRatioPct": 99.5,
            "score": 72, "planQualityScore": 70, "gateVerdict": "PASS",
            "profile": "SAFETY_FIRST", "recommended": True}
    bad = {"key": "bad", "utilization": 84, "placedCount": 1900, "rigidRatioPct": 88,
           "score": 55, "planQualityScore": 45, "gateVerdict": "REJECT",
           "profile": "VOLUME_FIRST", "recommended": False}
    assert ranker.score(good) > ranker.score(bad)
    assert [p["key"] for p in ranker.rank([bad, good])] == ["good", "bad"]


def test_extract_features_and_heuristic_fallback():
    plan = {"key": "a", "utilization": 90, "placedCount": 2000, "rigidRatioPct": 99,
            "score": 70, "planQualityScore": 60, "gateVerdict": "WARN",
            "profile": "BALANCED", "recommended": True}
    feats = extract_features(plan)
    assert feats["gate_warn"] == 1.0 and feats["gate_pass"] == 0.0
    assert feats["system_recommended"] == 1.0
    shadow = shadow_rank([plan], None)
    assert shadow["enabled"] is True
    assert shadow["model"] == "heuristic"
    assert shadow["recommendedPlanKey"] == "a"


def test_model_roundtrip_and_shadow_agreement(tmp_path: Path):
    model = train_logistic(_rows(), epochs=300)
    path = tmp_path / "ranker.json"
    path.write_text(json.dumps(model), encoding="utf-8")
    ranker = load_ranker(path)
    assert ranker is not None
    plans = [
        {"key": "good", "utilization": 92, "placedCount": 2100, "rigidRatioPct": 99.5,
         "score": 72, "planQualityScore": 70, "gateVerdict": "PASS",
         "profile": "SAFETY_FIRST", "recommended": True},
        {"key": "bad", "utilization": 84, "placedCount": 1900, "rigidRatioPct": 88,
         "score": 55, "planQualityScore": 45, "gateVerdict": "REJECT",
         "profile": "VOLUME_FIRST", "recommended": False},
    ]
    shadow = shadow_rank(plans, ranker)
    assert shadow["recommendedPlanKey"] == "good"
    assert shadow["systemRecommendedPlanKey"] == "good"
    assert shadow["agreesWithSystem"] is True


def test_shadow_ranker_is_opt_in_in_server():
    src = Path(__file__).resolve().parents[1] / "backend" / "server.py"
    text = src.read_text(encoding="utf-8")
    assert "AICIVS_PLAN_RANKER" in text
    assert "result['planRanker']" in text
    assert "load_ranker" in text
