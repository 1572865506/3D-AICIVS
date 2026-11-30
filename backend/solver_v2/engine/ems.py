"""
通用 3D 极大空闲空间（EMS, Empty Maximal Spaces）管理引擎（P1）。

用途：
- 维护集装箱内所有极大空闲长方体集合，完全不依赖任何网格离散化或特定货物尺寸；
- 每次放入箱体/规整块后，对所有严格相交的 EMS 执行 6 面切分（-X/+X/-Y/+Y/-Z/+Z），
  过滤掉小于最小剩余货物尺寸的不可用碎片，并执行高效去包含（Dominance Pruning）；
- 按通用工业空间优先级（Deep-Bottom-Left：低 z → 靠内 x → 靠壁 y，或墙体优先 x → z → 靠壁 y）
  提供候选空间排序。

输入/输出：
- 输入：集装箱净尺寸 (lx, ly, lz) 与放入的 3D 包围盒 EMS(x0, y0, z0, x1, y1, z1)
- 输出：维护后的极大空闲空间集合与 top-k 候选 EMS 列表

被谁调用：
- backend/solver_v2/engine/construct.py、objective.py、tests/test_p1_v2_engine.py
"""
from typing import List, NamedTuple, Optional, Tuple

_EPS = 1e-6


class EMS(NamedTuple):
    """不可变 3D 轴对齐空闲长方体 [x0, x1] × [y0, y1] × [z0, z1]（单位：米）。"""

    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float

    @property
    def dx(self) -> float:
        return self.x1 - self.x0

    @property
    def dy(self) -> float:
        return self.y1 - self.y0

    @property
    def dz(self) -> float:
        return self.z1 - self.z0

    @property
    def volume(self) -> float:
        return (self.x1 - self.x0) * (self.y1 - self.y0) * (self.z1 - self.z0)

    @property
    def min_dim(self) -> float:
        return min(self.x1 - self.x0, self.y1 - self.y0, self.z1 - self.z0)

    def intersects(self, other: "EMS", eps: float = _EPS) -> bool:
        """判断两个长方体是否存在严格 3D 内部相交。"""
        return (
            self.x0 < other.x1 - eps
            and self.x1 > other.x0 + eps
            and self.y0 < other.y1 - eps
            and self.y1 > other.y0 + eps
            and self.z0 < other.z1 - eps
            and self.z1 > other.z0 + eps
        )

    def contains(self, other: "EMS", eps: float = _EPS) -> bool:
        """判断当前长方体是否完全包含另一个长方体。"""
        return (
            self.x0 <= other.x0 + eps
            and self.x1 >= other.x1 - eps
            and self.y0 <= other.y0 + eps
            and self.y1 >= other.y1 - eps
            and self.z0 <= other.z0 + eps
            and self.z1 >= other.z1 - eps
        )


class EMSSet:
    """
    通用 3D 极大空闲空间集合（支持 6 面切分、碎片过滤、高效去包含与轻量克隆）。
    """

    __slots__ = ("lx", "ly", "lz", "spaces", "max_spaces")

    def __init__(
        self,
        lx: float,
        ly: float,
        lz: float,
        spaces: Optional[List[EMS]] = None,
        max_spaces: int = 360,
    ) -> None:
        self.lx = float(lx)
        self.ly = float(ly)
        self.lz = float(lz)
        self.max_spaces = int(max_spaces)
        if spaces is None:
            self.spaces: List[EMS] = [EMS(0.0, 0.0, 0.0, self.lx, self.ly, self.lz)]
        else:
            self.spaces = list(spaces)

    def __len__(self) -> int:
        return len(self.spaces)

    def clone(self) -> "EMSSet":
        """浅拷贝当前空间集合（EMS 不可变，克隆成本极低）。"""
        return EMSSet(
            self.lx,
            self.ly,
            self.lz,
            spaces=self.spaces,
            max_spaces=self.max_spaces,
        )

    def place(
        self,
        box: EMS,
        min_dim: float = 1e-3,
        min_vol: float = 0.0,
    ) -> None:
        """
        放入一个占用区域 box，对所有严格相交的 EMS 执行 6 面切分并去包含。

        参数：
        - box: 放入的长方体区域 EMS(x0, y0, z0, x1, y1, z1)
        - min_dim: 最小有效边长阈值（小于该值的碎片 EMS 直接剪枝）
        - min_vol: 最小有效体积阈值
        """
        bx0, by0, bz0, bx1, by1, bz1 = box
        unaffected: List[EMS] = []
        raw_new: List[EMS] = []
        md = max(min_dim, _EPS) - _EPS
        mv = max(min_vol, 0.0) - 1e-9

        for s in self.spaces:
            sx0, sy0, sz0, sx1, sy1, sz1 = s
            # 无严格相交则原样保留
            if (
                sx1 <= bx0 + _EPS
                or sx0 >= bx1 - _EPS
                or sy1 <= by0 + _EPS
                or sy0 >= by1 - _EPS
                or sz1 <= bz0 + _EPS
                or sz0 >= bz1 - _EPS
            ):
                unaffected.append(s)
                continue

            # 6 面切分：-X / +X / -Y / +Y / -Z / +Z
            if bx0 - sx0 > md:
                cand = EMS(sx0, sy0, sz0, bx0, sy1, sz1)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)
            if sx1 - bx1 > md:
                cand = EMS(bx1, sy0, sz0, sx1, sy1, sz1)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)
            if by0 - sy0 > md:
                cand = EMS(sx0, sy0, sz0, sx1, by0, sz1)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)
            if sy1 - by1 > md:
                cand = EMS(sx0, by1, sz0, sx1, sy1, sz1)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)
            if bz0 - sz0 > md:
                cand = EMS(sx0, sy0, sz0, sx1, sy1, bz0)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)
            if sz1 - bz1 > md:
                cand = EMS(sx0, sy0, bz1, sx1, sy1, sz1)
                if cand.min_dim > md and cand.volume > mv:
                    raw_new.append(cand)

        if not raw_new:
            self.spaces = unaffected
            return

        # 增量 Dominance Pruning：
        # unaffected 不可能被 raw_new 包含，因此只需过滤被 unaffected 或更大 raw_new 包含的新空间
        raw_new.sort(key=lambda sp: sp.volume, reverse=True)
        kept_new: List[EMS] = []
        for cand in raw_new:
            cx0, cy0, cz0, cx1, cy1, cz1 = cand
            dominated = False
            for u in unaffected:
                if (
                    u.x0 <= cx0 + _EPS
                    and u.x1 >= cx1 - _EPS
                    and u.y0 <= cy0 + _EPS
                    and u.y1 >= cy1 - _EPS
                    and u.z0 <= cz0 + _EPS
                    and u.z1 >= cz1 - _EPS
                ):
                    dominated = True
                    break
            if dominated:
                continue
            for prev in kept_new:
                if (
                    prev.x0 <= cx0 + _EPS
                    and prev.x1 >= cx1 - _EPS
                    and prev.y0 <= cy0 + _EPS
                    and prev.y1 >= cy1 - _EPS
                    and prev.z0 <= cz0 + _EPS
                    and prev.z1 >= cz1 - _EPS
                ):
                    dominated = True
                    break
            if not dominated:
                kept_new.append(cand)

        merged = unaffected + kept_new
        if len(merged) > self.max_spaces:
            # 极端异构场景下保留最具价值的极大空间，避免组合爆炸
            merged.sort(key=lambda sp: (round(sp.x0, 2), round(sp.z0, 2), -sp.volume))
            merged = merged[: self.max_spaces]
        self.spaces = merged

    def candidates(
        self,
        k: int = 8,
        min_dim: float = 0.0,
        strategy: str = "dbl",
    ) -> List[EMS]:
        """
        返回按通用工业空间优先级排序的前 k 个候选 EMS。

        策略：
        - "dbl"（默认 Deep-Bottom-Left）：低 z → 靠内 x → 靠壁 y → 大体积优先
        - "xzy"（墙体推进优先）：靠内 x → 低 z → 靠壁 y → 大体积优先
        """
        md = max(min_dim, 0.0) - _EPS
        pool = [s for s in self.spaces if s.min_dim >= md] if min_dim > 0.0 else list(self.spaces)
        if not pool:
            return []

        ly = self.ly
        if strategy == "xzy":
            pool.sort(
                key=lambda s: (
                    round(s.x0, 3),
                    round(s.z0, 3),
                    round(min(s.y0, ly - s.y1), 3),
                    round(s.y0, 3),
                    -s.volume,
                )
            )
        else:
            pool.sort(
                key=lambda s: (
                    round(s.z0, 3),
                    round(s.x0, 3),
                    round(min(s.y0, ly - s.y1), 3),
                    round(s.y0, 3),
                    -s.volume,
                )
            )
        return pool[: max(1, k)]

    def dead_volume(self, min_dim: float) -> float:
        """计算最小边长小于 min_dim 的不可用碎片空腔总体积。"""
        if min_dim <= 0.0:
            return 0.0
        md = min_dim - _EPS
        return sum(s.volume for s in self.spaces if s.min_dim < md)

    def total_volume(self) -> float:
        """返回当前所有 EMS 体积之和（注意极大空间之间可能重叠，仅作启发指标）。"""
        return sum(s.volume for s in self.spaces)

    def verify_disjoint(self, placed_boxes: List[Tuple[float, float, float, float, float, float]]) -> bool:
        """校验集合中所有 EMS 均不与任意已放置箱体发生严格 3D 重叠。"""
        for s in self.spaces:
            for b in placed_boxes:
                if s.intersects(EMS(*b), eps=1e-4):
                    return False
        return True
