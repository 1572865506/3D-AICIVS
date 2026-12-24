"""
离线练功房运行配置（OfflineConfig）。

用途：
- 统一收敛「纯本地算力离线 RSI」的所有可调开关：进程数、确定性模式、内存水位、
  数据目录、GPU 开关、评测步数/挂钟预算；
- 全部支持 `RSI_OFFLINE_*` 环境变量覆盖，便于 WSL2 练功房用 systemd 注入；
- 提供 `resolved_workers()` 自动按 `cpu_count - 2` 推导安全并发度（12 线程 i7 默认 10）。

输入/输出：
- 输入：环境变量（可选）+ 构造参数（优先级更高）
- 输出：不可变 `OfflineConfig` 实例

被谁调用：
- backend/solver_v2/rsi/parallel_eval.py、daemon.py、selfplay.py、cmaes.py、scripts/rsi_offline_cli.py
"""
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Optional

from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR

_TRUE_SET = frozenset({"1", "true", "yes", "on", "y"})


def _env_str(name: str, default: str) -> str:
    raw = os.environ.get(name)
    return raw if raw is not None and raw.strip() else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env_str(name, str(default)))
    except (TypeError, ValueError):
        return int(default)


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env_str(name, str(default)))
    except (TypeError, ValueError):
        return float(default)


def _env_bool(name: str, default: bool) -> bool:
    return _env_str(name, "1" if default else "0").strip().lower() in _TRUE_SET


@dataclass(frozen=True)
class OfflineConfig:
    """离线练功房全局配置（不可变，构造后只读）。"""

    workers: int = 0
    deterministic: bool = True
    max_rss_gb: float = 0.0
    data_dir: Path = DEFAULT_RSI_DATA_DIR
    enable_gpu: bool = False
    max_steps: int = 12000
    budget_s: float = 2.5
    seed: int = 42
    case_timeout_s: float = 180.0
    wall_factor: float = 10.0
    log_rotate_mb: float = 32.0

    def daemon_populations(self) -> dict:
        """练功房单周期规模（可 env 覆盖，越小周期越快、样本越密）。"""
        def _get(name: str, default: int) -> int:
            try:
                return int(os.environ.get(name) or default)
            except ValueError:
                return default
        return {
            "mine_count": _get("RSI_DAEMON_MINE_COUNT", 1),
            "cmaes_population": _get("RSI_DAEMON_CMAES_POP", 8),
            "gp_population": _get("RSI_DAEMON_GP_POP", 6),
        }

    def resolved_workers(self) -> int:
        """解析实际并发进程数：workers<=0 时取 `cpu_count-2`，至少 1 且不超过 CPU 数。"""
        cpu = max(1, int(os.cpu_count() or 1))
        if int(self.workers) > 0:
            return max(1, min(int(self.workers), cpu))
        return max(1, cpu - 2)

    def suite_dir(self) -> Path:
        """返回本次运行的产物根目录（data/rsi）。"""
        return Path(self.data_dir)

    def to_dict(self) -> dict:
        """序列化为可写入心跳文件的普通字典。"""
        return {
            "workers": int(self.workers),
            "resolved_workers": self.resolved_workers(),
            "deterministic": bool(self.deterministic),
            "max_rss_gb": float(self.max_rss_gb),
            "data_dir": str(self.data_dir),
            "enable_gpu": bool(self.enable_gpu),
            "max_steps": int(self.max_steps),
            "budget_s": float(self.budget_s),
            "seed": int(self.seed),
            "case_timeout_s": float(self.case_timeout_s),
            "wall_factor": float(self.wall_factor),
            "log_rotate_mb": float(self.log_rotate_mb),
        }

    @classmethod
    def from_env(cls, **overrides) -> "OfflineConfig":
        """从 RSI_OFFLINE_* 环境变量构造配置；显式参数优先级最高。"""
        base = cls(
            workers=_env_int("RSI_OFFLINE_WORKERS", 0),
            deterministic=_env_bool("RSI_OFFLINE_DETERMINISTIC", True),
            max_rss_gb=_env_float("RSI_OFFLINE_MAX_RSS_GB", 0.0),
            data_dir=Path(_env_str("RSI_DATA_DIR", str(DEFAULT_RSI_DATA_DIR))),
            enable_gpu=_env_bool("RSI_OFFLINE_GPU", False),
            max_steps=_env_int("RSI_OFFLINE_MAX_STEPS", 12000),
            budget_s=_env_float("RSI_OFFLINE_BUDGET_S", 2.5),
            seed=_env_int("RSI_OFFLINE_SEED", 42),
            case_timeout_s=_env_float("RSI_OFFLINE_CASE_TIMEOUT_S", 180.0),
            wall_factor=_env_float("RSI_OFFLINE_WALL_FACTOR", 10.0),
            log_rotate_mb=_env_float("RSI_OFFLINE_LOG_ROTATE_MB", 32.0),
        )
        if not overrides:
            return base
        merged = base.to_dict()
        merged.update({k: v for k, v in overrides.items() if v is not None})
        return cls(
            workers=int(merged["workers"]),
            deterministic=bool(merged["deterministic"]),
            max_rss_gb=float(merged["max_rss_gb"]),
            data_dir=Path(merged["data_dir"]),
            enable_gpu=bool(merged["enable_gpu"]),
            max_steps=int(merged["max_steps"]),
            budget_s=float(merged["budget_s"]),
            seed=int(merged["seed"]),
            case_timeout_s=float(merged["case_timeout_s"]),
            wall_factor=float(merged["wall_factor"]),
            log_rotate_mb=float(merged["log_rotate_mb"]),
        )


def load_config(data_dir: Optional[Path] = None, **overrides) -> OfflineConfig:
    """便捷入口：按环境变量 + 可选数据目录覆盖构造配置。"""
    if data_dir is not None:
        overrides["data_dir"] = Path(data_dir)
    return OfflineConfig.from_env(**overrides)
