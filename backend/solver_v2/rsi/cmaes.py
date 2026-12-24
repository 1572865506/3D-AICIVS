"""
纯 NumPy 实现的 CMA-ES 协方差矩阵自适应进化策略（无第三方 cma 依赖）。

用途：
- 在连续潜空间上做无梯度黑盒优化，用于 SolverGenome 权重/搜索超参的平滑搜索，
  比 (1+λ) 随机变异更高效、更稳定；
- 种子确定、状态可完整序列化（`to_dict` / `from_dict`），支持 7×24 断点续跑；
- 若环境安装了官方 `cma` 包，可自行替换；本实现保证离线练功房零额外依赖。

输入/输出：
- 输入：x0 初始向量、sigma 初始步长、变量上下界、种群规模 λ、随机种子
- 输出：`ask()` 采样矩阵 (λ, n)、`tell()` 更新后的分布状态与历史最优

被谁调用：
- backend/solver_v2/rsi/tuner.py（CMA-ES 参数进化策略）、scripts/rsi_offline_cli.py
"""
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np


class CMAES:
    """(μ/μ_w, λ)-CMA-ES 标准实现（含 CSA 步长控制与秩-μ 协方差更新）。"""

    def __init__(
        self,
        x0: Sequence[float],
        *,
        sigma: float = 0.2,
        bounds: Optional[Tuple[Sequence[float], Sequence[float]]] = None,
        popsize: Optional[int] = None,
        seed: int = 42,
    ) -> None:
        self.n = int(len(x0))
        if self.n <= 0:
            raise ValueError("CMA-ES 需要至少 1 维初始向量")
        self.lam = int(popsize) if popsize else 4 + int(3 * math.log(self.n))
        self.mu = self.lam // 2
        w = np.log(self.mu + 0.5) - np.log(np.arange(1, self.mu + 1, dtype=float))
        self.weights = w / w.sum()
        self.mueff = float(1.0 / np.sum(self.weights ** 2))

        n = self.n
        self.cc = (4.0 + self.mueff / n) / (n + 4.0 + 2.0 * self.mueff / n)
        self.cs = (self.mueff + 2.0) / (n + self.mueff + 5.0)
        self.c1 = 2.0 / ((n + 1.3) ** 2 + self.mueff)
        self.cmu = min(1.0 - self.c1, 2.0 * (self.mueff - 2.0 + 1.0 / self.mueff) / ((n + 2.0) ** 2 + self.mueff))
        self.damps = 1.0 + 2.0 * max(0.0, math.sqrt((self.mueff - 1.0) / (n + 1.0)) - 1.0) + self.cs
        self.chi_n = math.sqrt(n) * (1.0 - 1.0 / (4.0 * n) + 1.0 / (21.0 * n * n))

        self.mean = np.asarray(x0, dtype=float).copy()
        self.sigma = float(sigma)
        self.pc = np.zeros(n)
        self.ps = np.zeros(n)
        self.C = np.eye(n)
        self._B = np.eye(n)
        self._D = np.ones(n)
        self.generation = 0
        self.best_x = self.mean.copy()
        self.best_fitness = -math.inf
        self.rng = np.random.default_rng(int(seed))
        self.lo = np.asarray(bounds[0], dtype=float) if bounds else None
        self.hi = np.asarray(bounds[1], dtype=float) if bounds else None

    # ---------------- 采样与更新 ----------------
    def _refresh_eigensystem(self) -> None:
        """对协方差矩阵做特征分解，得到采样所需的 B 与 sqrt(D)。"""
        self.C = (self.C + self.C.T) / 2.0
        vals, vecs = np.linalg.eigh(self.C)
        vals = np.clip(vals, 1e-20, None)
        self._B = vecs
        self._D = np.sqrt(vals)

    def ask(self) -> np.ndarray:
        """采样下一代种群矩阵（λ × n，边界裁剪）。"""
        self._refresh_eigensystem()
        z = self.rng.standard_normal((self.lam, self.n))
        y = (z * self._D) @ self._B.T
        x = self.mean + self.sigma * y
        if self.lo is not None and self.hi is not None:
            x = np.clip(x, self.lo, self.hi)
        return x

    def tell(self, solutions: np.ndarray, fitnesses: Sequence[float]) -> None:
        """用当代 (解, 适应度) 更新均值、步长与协方差矩阵（适应度越大越优）。"""
        xs = np.asarray(solutions, dtype=float)
        fit = np.asarray(fitnesses, dtype=float)
        order = np.argsort(-fit, kind="stable")
        top = xs[order[: self.mu]]
        old_mean = self.mean.copy()
        self.mean = np.sum(self.weights[:, None] * top, axis=0)
        y_w = (self.mean - old_mean) / max(self.sigma, 1e-12)

        c_inv_sqrt = self._B @ np.diag(1.0 / self._D) @ self._B.T
        self.ps = (1.0 - self.cs) * self.ps + math.sqrt(self.cs * (2.0 - self.cs) * self.mueff) * (c_inv_sqrt @ y_w)
        norm_ps = float(np.linalg.norm(self.ps))
        denom = math.sqrt(max(1e-12, 1.0 - (1.0 - self.cs) ** (2.0 * (self.generation + 1))))
        hsig = 1.0 if (norm_ps / denom / self.chi_n) < (1.4 + 2.0 / (self.n + 1.0)) else 0.0
        self.pc = (1.0 - self.cc) * self.pc + hsig * math.sqrt(self.cc * (2.0 - self.cc) * self.mueff) * y_w

        rank_mu = np.zeros((self.n, self.n))
        for wi, yi in zip(self.weights, (top - old_mean) / max(self.sigma, 1e-12)):
            rank_mu += wi * np.outer(yi, yi)
        self.C = (
            (1.0 - self.c1 - self.cmu) * self.C
            + self.c1 * (np.outer(self.pc, self.pc) + (1.0 - hsig) * self.cc * (2.0 - self.cc) * self.C)
            + self.cmu * rank_mu
        )
        self.C = (self.C + self.C.T) / 2.0
        self.sigma = float(self.sigma * math.exp((self.cs / self.damps) * (norm_ps / self.chi_n - 1.0)))
        self.sigma = max(1e-8, min(10.0, self.sigma))
        self.generation += 1

        best_idx = int(order[0])
        if float(fit[best_idx]) > self.best_fitness:
            self.best_fitness = float(fit[best_idx])
            self.best_x = xs[best_idx].copy()

    # ---------------- 状态序列化 ----------------
    def to_dict(self) -> Dict[str, Any]:
        """导出完整分布状态，便于断点续跑（纯 JSON 可序列化）。"""
        return {
            "n": self.n,
            "lam": self.lam,
            "sigma": self.sigma,
            "mean": self.mean.tolist(),
            "pc": self.pc.tolist(),
            "ps": self.ps.tolist(),
            "C": self.C.tolist(),
            "generation": self.generation,
            "best_x": self.best_x.tolist(),
            "best_fitness": self.best_fitness,
            "lo": None if self.lo is None else self.lo.tolist(),
            "hi": None if self.hi is None else self.hi.tolist(),
            "rng_state": self.rng.bit_generator.state,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CMAES":
        """从 `to_dict()` 结果恢复优化器状态（含随机数发生器状态）。"""
        es = cls(data["mean"], sigma=float(data["sigma"]), popsize=int(data["lam"]))
        es.n = int(data["n"])
        es.pc = np.asarray(data["pc"], dtype=float)
        es.ps = np.asarray(data["ps"], dtype=float)
        es.C = np.asarray(data["C"], dtype=float)
        es.generation = int(data["generation"])
        es.best_x = np.asarray(data["best_x"], dtype=float)
        es.best_fitness = float(data["best_fitness"])
        lo, hi = data.get("lo"), data.get("hi")
        if lo is not None and hi is not None:
            es.lo, es.hi = np.asarray(lo, dtype=float), np.asarray(hi, dtype=float)
        if data.get("rng_state") is not None:
            es.rng.bit_generator.state = data["rng_state"]
        return es


def optimize(
    fn,
    x0: Sequence[float],
    *,
    sigma: float = 0.2,
    bounds: Optional[Tuple[Sequence[float], Sequence[float]]] = None,
    popsize: Optional[int] = None,
    generations: int = 30,
    seed: int = 42,
    verbose: bool = False,
) -> List[Dict[str, Any]]:
    """通用最大化优化循环（fn: 向量 -> 标量），返回逐代最优记录。"""
    es = CMAES(x0, sigma=sigma, bounds=bounds, popsize=popsize, seed=seed)
    history: List[Dict[str, Any]] = []
    for gen in range(max(1, int(generations))):
        xs = es.ask()
        fitnesses = [float(fn(x)) for x in xs]
        es.tell(xs, fitnesses)
        history.append({
            "generation": gen + 1,
            "best_fitness": round(max(fitnesses), 6),
            "global_best": round(es.best_fitness, 6),
            "sigma": round(es.sigma, 6),
        })
        if verbose:
            print(f"[CMA-ES] gen {gen + 1}: best={max(fitnesses):.6f} sigma={es.sigma:.4f}")
        if es.sigma < 1e-7:
            break
    return history
