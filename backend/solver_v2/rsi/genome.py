"""
6 大货单场景分类器（Niche Grid）与 SolverGenome 基因组编码。

用途：
- 基于货单通用统计特征 ManifestFeatures，在毫秒级确定性路由至 6 个“特种兵”场景之一；
- 定义可 JSON 序列化、可变异、可转换成 RoutePlan 的 SolverGenome 数据模型；
- 提供 6 个场景的 Gen-0 种子基因组工厂 build_seed_genomes()。

输入/输出：
- 输入：ManifestFeatures 或 JSON 字典
- 输出：niche_key (str)、SolverGenome、RoutePlan

被谁调用：
- backend/solver_v2/rsi/archive.py、tuner.py、evolver.py、facade.py、curriculum.py
"""
from dataclasses import asdict, dataclass, field
import os
from typing import Any, Dict, Optional, Tuple

from backend.solver_v2.engine.objective import ObjectiveWeights
from backend.solver_v2.engine.router import ManifestFeatures, RoutePlan

NICHES: Tuple[str, ...] = (
    "multistop_lifo",
    "door_thin_seal",
    "fragile_top_cap",
    "dense_thin_panel",
    "high_hetero_mixed",
    "general_standard",
)

NICHE_INFO: Dict[str, Dict[str, str]] = {
    "multistop_lifo": {
        "key": "multistop_lifo",
        "label_zh": "多站点卸货单",
        "desc_zh": "含 2+ 卸货站点的 LIFO 顺序约束货单，严禁后卸货阻挡先卸货",
    },
    "door_thin_seal": {
        "key": "door_thin_seal",
        "label_zh": "薄板封门单",
        "desc_zh": "含门区封门约束且薄板占比较高的混装货单",
    },
    "fragile_top_cap": {
        "key": "fragile_top_cap",
        "label_zh": "易碎/压底混装单",
        "desc_zh": "含禁顶叠易碎品或必须落地重货的复杂垂直堆叠货单",
    },
    "dense_thin_panel": {
        "key": "dense_thin_panel",
        "label_zh": "高比例薄片单",
        "desc_zh": "薄扁尺寸货物占比 >= 30%，极易产生窄缝空腔的货单",
    },
    "high_hetero_mixed": {
        "key": "high_hetero_mixed",
        "label_zh": "杂货铺零散混装单",
        "desc_zh": "15+ SKU 高异构混装，需要异形拼接与深度邻域重排",
    },
    "general_standard": {
        "key": "general_standard",
        "label_zh": "常规大宗标准单",
        "desc_zh": "常规大宗箱货，追求极限容积密实度与高效构造",
    },
}


# 场景判定门槛（改为「主导占比」而非「出现即算」）。
#
# 为什么改：旧门槛下 top_cap≥0.10 / floor_only≥0.08 / 有封门件 三者任一即判
# fragile_top_cap，在客户视角货单池上 **47% 的货单都落进这一个桶**，MAP-Elites 的
# 分档随之失真（精英管理的算力压在错误分类上）。新门槛要求该特征在货单中占主导，
# 才认为属于对应特种场景。
# 全部支持环境变量覆盖，生产环境可一行回滚到旧口径。
NICHE_THRESHOLDS = {
    "door_thin_ratio": float(os.environ.get("RSI_NICHE_DOOR_THIN", "0.15")),
    "fragile_top_cap": float(os.environ.get("RSI_NICHE_FRAGILE", "0.50")),
    "fragile_floor_only": float(os.environ.get("RSI_NICHE_FLOOR_ONLY", "0.50")),
    "dense_thin_ratio": float(os.environ.get("RSI_NICHE_DENSE_THIN", "0.40")),
    "hetero_sku_count": int(os.environ.get("RSI_NICHE_HETERO_SKU", "20")),
}


def classify_manifest_niche(features: ManifestFeatures) -> str:
    """根据货单统计特征，确定性映射到 6 大特种兵场景之一（门槛见 NICHE_THRESHOLDS）。"""
    t = NICHE_THRESHOLDS
    if features.has_multistop:
        return "multistop_lifo"
    if features.has_door_seal and features.thin_item_ratio >= t["door_thin_ratio"]:
        return "door_thin_seal"
    if (features.top_cap_ratio >= t["fragile_top_cap"]
            or features.floor_only_ratio >= t["fragile_floor_only"]):
        return "fragile_top_cap"
    if features.thin_item_ratio >= t["dense_thin_ratio"]:
        return "dense_thin_panel"
    if features.sku_count >= t["hetero_sku_count"]:
        return "high_hetero_mixed"
    return "general_standard"


@dataclass(frozen=True)
class SearchHyperParams:
    """束搜索、地板分解与 LNS 控制超参数（可自动变异寻优）。"""

    beam_widths: Tuple[int, ...] = (1, 2, 4)
    beam_depth: int = 3
    branch_k: int = 3
    rollout_max_steps: int = 190
    lns_iters: int = 8
    enable_composite: bool = True
    enable_gap_fill: bool = True
    enable_floor_first: bool = True
    primary_ems_strategy: str = "xzy"
    primary_rank_mode: str = "wall"


@dataclass(frozen=True)
class OperatorBindings:
    """算子插件绑定关系（默认指向内置种子算子）。"""

    block_op_id: str = "seed_blocks_v1"
    scorer_op_id: str = "seed_scorer_v1"
    lns_op_id: str = "seed_lns_v1"
    value_pruner_id: Optional[str] = None
    policy_id: Optional[str] = None


@dataclass(frozen=True)
class SolverGenome:
    """单个特种兵的完整基因描述（权重 + 搜索超参 + 算子插件 + 血统谱系）。"""

    genome_id: str
    niche: str
    generation: int = 0
    parent_id: Optional[str] = None
    weights: ObjectiveWeights = field(default_factory=ObjectiveWeights)
    search: SearchHyperParams = field(default_factory=SearchHyperParams)
    operators: OperatorBindings = field(default_factory=OperatorBindings)
    notes: str = ""

    def to_route_plan(
        self,
        *,
        budget_s: float = 5.0,
        features: Optional[ManifestFeatures] = None,
    ) -> RoutePlan:
        """将基因组转化为 engine 可直接消费的 RoutePlan（兼容时间紧缩自适应）。"""
        tight = float(budget_s) <= 2.0
        huge = bool(features is not None and features.total_units >= 1000)
        high_hetero = self.niche == "high_hetero_mixed" or bool(features is not None and features.sku_count >= 18)
        widths = self.search.beam_widths
        if huge and high_hetero and len(widths) > 1:
            widths = widths[:1]
        elif (tight or huge) and len(widths) > 2:
            widths = widths[:2]
        depth = max(1, self.search.beam_depth - (1 if (tight or huge) else 0))
        lns_cap = 3 if (huge and high_hetero) else (5 if (tight or huge) else self.search.lns_iters)
        lns_iters = max(2, min(self.search.lns_iters, lns_cap))
        rollout_cap = 150 if (huge and high_hetero) else (180 if huge else self.search.rollout_max_steps)
        return RoutePlan(
            profile_name=f"rsi:{self.niche}:{self.genome_id}",
            beam_width=widths[-1] if widths else 2,
            beam_depth=depth,
            branch_k=max(2, self.search.branch_k - (1 if (huge and high_hetero) else 0)),
            rollout_max_steps=min(self.search.rollout_max_steps, rollout_cap),
            lns_iters=lns_iters,
            enable_composite=self.search.enable_composite,
            enable_gap_fill=self.search.enable_gap_fill,
            primary_ems_strategy=self.search.primary_ems_strategy,
            primary_rank_mode=self.search.primary_rank_mode,
            weights=self.weights,
            prefer_engine="rsi",
            beam_widths=tuple(widths),
            enable_floor_first=self.search.enable_floor_first,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "genome_id": self.genome_id,
            "niche": self.niche,
            "generation": int(self.generation),
            "parent_id": self.parent_id,
            "weights": asdict(self.weights),
            "search": {
                **asdict(self.search),
                "beam_widths": list(self.search.beam_widths),
            },
            "operators": asdict(self.operators),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SolverGenome":
        w_raw = raw.get("weights") or {}
        s_raw = dict(raw.get("search") or {})
        if "beam_widths" in s_raw:
            s_raw["beam_widths"] = tuple(int(x) for x in s_raw["beam_widths"])
        o_raw = raw.get("operators") or {}
        return cls(
            genome_id=str(raw["genome_id"]),
            niche=str(raw["niche"]),
            generation=int(raw.get("generation", 0)),
            parent_id=raw.get("parent_id"),
            weights=ObjectiveWeights(**w_raw),
            search=SearchHyperParams(**s_raw),
            operators=OperatorBindings(**o_raw),
            notes=str(raw.get("notes") or ""),
        )


def build_seed_genomes() -> Dict[str, SolverGenome]:
    """构造 6 大场景特种兵的 Gen-0 初始种子基因组（对齐现有最优基准特性）。"""
    return {
        "multistop_lifo": SolverGenome(
            genome_id="seed_multistop_g0",
            niche="multistop_lifo",
            weights=ObjectiveWeights(top_cap_floor_penalty=14.0, wall_compactness_bonus=8.0),
            search=SearchHyperParams(beam_widths=(1, 2, 4), beam_depth=3, branch_k=3, rollout_max_steps=180, lns_iters=8, enable_floor_first=True),
            notes="Gen-0 多站 LIFO 种子",
        ),
        "door_thin_seal": SolverGenome(
            genome_id="seed_door_thin_g0",
            niche="door_thin_seal",
            weights=ObjectiveWeights(top_cap_floor_penalty=24.0, top_cap_elevated_bonus=42.0, dead_cavity_penalty=20.0, wall_compactness_bonus=9.0),
            search=SearchHyperParams(beam_widths=(1, 2, 4), beam_depth=4, branch_k=3, rollout_max_steps=200, lns_iters=8, enable_floor_first=True),
            notes="Gen-0 薄板封门种子",
        ),
        "fragile_top_cap": SolverGenome(
            genome_id="seed_fragile_cap_g0",
            niche="fragile_top_cap",
            weights=ObjectiveWeights(top_cap_floor_penalty=28.0, top_cap_elevated_bonus=55.0, dead_cavity_penalty=16.0),
            search=SearchHyperParams(beam_widths=(1, 2, 4), beam_depth=4, branch_k=3, rollout_max_steps=200, lns_iters=9, enable_floor_first=True),
            notes="Gen-0 易碎压底混装种子",
        ),
        "dense_thin_panel": SolverGenome(
            genome_id="seed_dense_thin_g0",
            niche="dense_thin_panel",
            weights=ObjectiveWeights(dead_cavity_penalty=22.0, wall_compactness_bonus=8.0),
            search=SearchHyperParams(beam_widths=(1, 2, 4), beam_depth=3, branch_k=3, rollout_max_steps=190, lns_iters=8, enable_floor_first=False),
            notes="Gen-0 高比例薄片种子",
        ),
        "high_hetero_mixed": SolverGenome(
            genome_id="seed_high_hetero_g0",
            niche="high_hetero_mixed",
            weights=ObjectiveWeights(),
            search=SearchHyperParams(beam_widths=(1, 2), beam_depth=2, branch_k=2, rollout_max_steps=175, lns_iters=4, enable_composite=False, enable_floor_first=False),
            notes="Gen-0 高异构混装种子",
        ),
        "general_standard": SolverGenome(
            genome_id="seed_general_std_g0",
            niche="general_standard",
            weights=ObjectiveWeights(),
            search=SearchHyperParams(beam_widths=(1, 2, 4), beam_depth=4, branch_k=4, rollout_max_steps=200, lns_iters=8, enable_floor_first=True),
            notes="Gen-0 常规大宗种子",
        ),
    }
