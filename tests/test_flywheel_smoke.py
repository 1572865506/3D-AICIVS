"""端到端数据飞轮 smoke：采用 → 编辑 → 会话 → 导出 → 训练 → 评估。"""

from __future__ import annotations

from pathlib import Path

from scripts.run_flywheel_smoke import run


def test_data_flywheel_end_to_end(tmp_path: Path):
    result = run(str(tmp_path))
    assert result["plan_rows"] == 6
    assert result["plan_pairwise"] == 1.0
    assert result["edit_events"] == 2
    assert result["edit_pairwise"] == 1.0
    assert result["suggestions"] >= 1
    assert result["plan_eval"]["utilization_uplift"] == 3.0
    assert result["edit_eval"]["acceptance_rate"] == 0.5
    assert result["session_eval"]["avg_utilization_uplift"] == 3.0
