"""
3D-AICIVS 递归自我提升（RSI）算法架构核心包。

用途：
- 整合不可变物理宪法锁（constitution.py）、6 大场景基因编码（genome.py）、
  AST 安全算子注册表（registry.py）、MAP-Elites 精英档案馆（archive.py）、
  SQLite 进化账本（ledger.py）、对抗与实战错题本（curriculum.py）、
  内层超参自调优（tuner.py）、外层双模代码进化（evolver.py）、
  第三层轨迹蒸馏剪枝（trajectory.py / distiller.py）与生产门面（facade.py）。

被谁调用：
- backend/solver_v2/__init__.py、engine/adapter.py、server.py、planning/、
  scripts/rsi_cli.py、backend/api/rsi_admin_api.py
"""
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import (
    FitnessScore,
    compute_suite_fitness,
    verify_constitution_integrity,
    verify_operator_ast,
)
from backend.solver_v2.rsi.curriculum import (
    capture_online_hard_case,
    evaluate_case_with_genome,
    mine_adversarial_cases,
)
from backend.solver_v2.rsi.distiller import LinearValuePruner, MLPValuePruner, ValueDistiller
from backend.solver_v2.rsi.evolver import CodeEvolver
from backend.solver_v2.rsi.facade import RSISolverFacade, solve_rsi_plan
from backend.solver_v2.rsi.flagship_audit import run_flagship_parity_audit
from backend.solver_v2.rsi.genome import (
    NICHES,
    NICHE_INFO,
    SolverGenome,
    build_seed_genomes,
    classify_manifest_niche,
)
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.tuner import HyperParamTuner

__all__ = [
    "FitnessScore",
    "compute_suite_fitness",
    "verify_constitution_integrity",
    "verify_operator_ast",
    "NICHES",
    "NICHE_INFO",
    "SolverGenome",
    "classify_manifest_niche",
    "build_seed_genomes",
    "OperatorRegistry",
    "RSILedger",
    "MAPElitesArchive",
    "evaluate_case_with_genome",
    "mine_adversarial_cases",
    "capture_online_hard_case",
    "HyperParamTuner",
    "CodeEvolver",
    "LinearValuePruner",
    "MLPValuePruner",
    "ValueDistiller",
    "solve_rsi_plan",
    "RSISolverFacade",
    "run_flagship_parity_audit",
]
