"""P3 编辑动作排序器：特征、训练、建议重排。"""

from __future__ import annotations

import json
from pathlib import Path

from backend.feedback.edit_ranker import (
    EditActionRanker,
    extract_edit_features,
    load_edit_ranker,
    train_edit_logistic,
)

CONTAINER = {"usable": {"L": 12.032, "W": 2.352, "H": 2.698}}
POSE = {"x": 0.5, "y": 0.2, "z": 0.0, "dx": 0.5, "dy": 0.4, "dz": 0.3,
        "orientation": "UPRIGHT_NORMAL"}


def _rows():
    rows = []
    for _ in range(3):
        rows.append({"action": "rotate", "axis": "", "pose": POSE,
                     "context": {"manifestSkuCount": 15, "manifestTotalCbm": 72.6},
                     "container": CONTAINER, "valid": True, "label": 1})
        rows.append({"action": "move", "axis": "x",
                     "pose": {**POSE, "x": 9.0}, "context": {"manifestSkuCount": 15,
                     "manifestTotalCbm": 72.6}, "container": CONTAINER,
                     "valid": False, "label": 0})
    return rows


def test_extract_edit_features_contains_action_and_normalized_pose():
    feats = extract_edit_features("rotate", POSE, {"manifestSkuCount": 15}, CONTAINER, True)
    assert feats["action_rotate"] == 1.0
    assert 0 < feats["x_norm"] < 1
    assert feats["dx_norm"] > 0
    assert feats["valid"] == 1.0


def test_train_edit_logistic_ranks_accepted_action():
    model = train_edit_logistic(_rows(), epochs=300)
    assert model["metrics"]["pairwise_accuracy"] == 1.0
    ranker = EditActionRanker(model)
    suggestions = [
        {"action": "move", "axis": "x", "pose": {**POSE, "x": 9.0},
         "validation": {"valid": False}},
        {"action": "rotate", "axis": "", "pose": POSE, "validation": {"valid": True}},
    ]
    ordered = ranker.rank_suggestions(suggestions, {"manifestSkuCount": 15}, CONTAINER)
    assert ordered[0]["action"] == "rotate"
    assert "rankerScore" in ordered[0]


def test_edit_ranker_roundtrip(tmp_path: Path):
    model = train_edit_logistic(_rows(), epochs=200)
    p = tmp_path / "edit_ranker.json"
    p.write_text(json.dumps(model), encoding="utf-8")
    ranker = load_edit_ranker(p)
    assert ranker is not None
    assert ranker.score("rotate", POSE, {"manifestSkuCount": 15}, CONTAINER, True) > \
        ranker.score("move", {**POSE, "x": 9.0}, {"manifestSkuCount": 15}, CONTAINER, False)


def test_edit_ranker_is_opt_in_in_server():
    root = Path(__file__).resolve().parents[1]
    text = (root / "backend" / "server.py").read_text(encoding="utf-8")
    assert "AICIVS_EDIT_RANKER" in text
    assert "load_edit_ranker" in text
    assert "ranker=_edit_ranker" in text
