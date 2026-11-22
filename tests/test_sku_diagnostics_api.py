"""验证 loading metrics 暴露 per-SKU 诊断。"""

from backend.api.service import LoadingAPIService
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.unified_solver import UnifiedSolver


def test_loading_result_exposes_sku_diagnostics():
    container = InputAdapter.parse_container({
        "code": "T", "usable": {"L": 2.0, "W": 2.0, "H": 1.0}, "maxPayloadKg": 1000,
    })
    cargo = InputAdapter.parse_cargo_list([
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 2, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.5, "weight": 2, "quantity": 2, "requirement": "随意"},
    ])
    solution = UnifiedSolver(container).solve(cargo, time_budget=3)
    api = LoadingAPIService()
    result = api.register_solver_output(
        "diag_test", solution, container, cargo,
        plan_score={"score": 0}, plans=[], recommended_plan="main",
    )
    assert result["metrics"]["solver_profile"] == "STRICT_A"
    diag = result["metrics"]["sku_diagnostics"]
    assert set(diag) == {"placed_by_sku", "unplaced_by_sku", "attempts_by_sku", "rejections_by_sku"}
    assert diag["placed_by_sku"].get("A", 0) + diag["unplaced_by_sku"].get("A", 0) == 2
    api.clear()
