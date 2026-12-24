"""生产路径安全守卫测试（RSI 架构升级版）。

确保：
1. server.py 不得引入已归档的非生产实验求解器；
2. 生产求解链路（RSISolverFacade 与 solve_with_engine）必须强制调用独立硬约束复检门禁；
3. 已归档的孤岛实验模块留在 _archive/ 目录外不污染生产目录。
"""
import os
import re

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SERVER = os.path.join(PROJECT_ROOT, "backend", "server.py")
ADAPTER = os.path.join(PROJECT_ROOT, "backend", "solver_v2", "engine", "adapter.py")
RSI_FACADE = os.path.join(PROJECT_ROOT, "backend", "solver_v2", "rsi", "facade.py")
SOLVER = os.path.join(PROJECT_ROOT, "backend", "solver_v2", "solver", "unified_solver.py")


def _src(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class TestProductionPathGuard:
    def test_server_bans_archived_solvers_and_routes_production(self):
        src = _src(SERVER)
        banned = [
            "CPSATHybridSolver",
            "HierarchicalSearchSolver",
            "GuidedBeamSearch",
            "BaselineGreedySolver",
            "LNSOptimizer",
        ]
        found = [b for b in banned if b in src]
        assert not found, f"server.py 引入了非生产求解器: {found}"
        assert "solve_with_engine" in src or "RSISolverFacade" in src, (
            "server.py 必须接入现代求解路由（solve_with_engine / RSISolverFacade）"
        )

    def test_rsi_and_engine_adapter_enforce_hard_constraint_recheck(self):
        adapter_src = _src(ADAPTER)
        assert "validate_plan_hard_constraints" in adapter_src, (
            "engine/adapter.py 必须调用 validate_plan_hard_constraints 进行独立复检"
        )
        if os.path.exists(RSI_FACADE):
            facade_src = _src(RSI_FACADE)
            assert "validate_plan_hard_constraints" in facade_src, (
                "rsi/facade.py 必须调用 validate_plan_hard_constraints 进行独立复检"
            )
            assert "IndependentGlobalValidator.validate" in facade_src, (
                "rsi/facade.py 必须返回 IndependentGlobalValidator 审计后的 ValidationResult"
            )

    def test_frozen_legacy_unified_solver_keeps_unified_gate(self):
        src = _src(SOLVER)
        raw_tipping = len(re.findall(r"self\._is_placement_tipping_safe\(", src))
        gate_calls = len(re.findall(r"self\._check_candidate_validity_with_reason\(", src))
        assert raw_tipping <= 2, f"仍有 {raw_tipping} 处绕过统一门禁的倾覆检查"
        assert gate_calls >= 10, f"统一门禁调用点仅 {gate_calls} 处"

    def test_rsi_production_path_never_imports_torch(self):
        """RSI 生产链路（rsi/ + engine/ + server/api）严禁 import torch，训练依赖只在 training/。"""
        import glob

        roots = [
            "backend/solver_v2/rsi",
            "backend/solver_v2/engine",
            "backend/api",
        ]
        watch = [os.path.join(PROJECT_ROOT, "backend", "server.py")]
        for rel in roots:
            watch += glob.glob(os.path.join(PROJECT_ROOT, rel, "**", "*.py"), recursive=True)
        offenders = [
            os.path.relpath(p, PROJECT_ROOT) for p in watch
            if "_archive" not in p and re.search(r"(?m)^\s*(import torch|from torch)", _src(p))
        ]
        assert not offenders, f"RSI 生产链路出现 torch 依赖: {offenders}"

    def test_legacy_modules_marked_non_production(self):
        in_tree = [
            "solver/baseline_solver.py",
            "solver/compaction.py",
        ]
        for rel in in_tree:
            src = _src(os.path.join(PROJECT_ROOT, "backend", "solver_v2", rel))
            assert "非生产路径" in src, f"{rel} 缺少非生产路径标记"

    def test_archived_modules_live_outside_production_tree(self):
        """已归档的模块不得留在生产目录，且归档区有说明文档。"""
        archive = os.path.join(PROJECT_ROOT, "backend", "solver_v2", "_archive")
        for rel in ("search", "physics_kernel", "placement_engine",
                    "cpsat_hybrid_solver.py", "lns_optimizer.py", "gap_filler.py"):
            assert os.path.exists(os.path.join(archive, rel)), f"_archive 缺少 {rel}"
        prod = os.path.join(PROJECT_ROOT, "backend", "solver_v2")
        for rel in ("search", "physics_kernel", "placement_engine"):
            assert not os.path.exists(os.path.join(prod, rel)), f"生产目录仍存在 {rel}"
        assert os.path.exists(os.path.join(archive, "README.md")), "归档区缺少 README 说明"
