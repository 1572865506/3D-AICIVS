"""
RSI 确定性合成考题生成器（按 6 大场景定向造题）。

用途：
- 当 dev/val/frozen_v2 套件中某场景样本不足时，用固定 seed 确定性合成高针对性考题，
  保证 6 大特种兵始终有稳定、可复现的练功样本；
- 覆盖薄板封门、高比例薄片两类需要人工构造的特殊场景，其余场景复用标准生成器。

输入/输出：
- 输入：niche（6 大场景之一）、seed（整数，决定货物尺寸与数量）
- 输出：可直接喂给 `evaluate_case_with_genome` 的 case_dict

被谁调用：
- backend/solver_v2/rsi/curriculum.py、cmaes.py、gp_evolver.py、daemon.py
"""
import random
from typing import Any, Dict, List

from bench.generators.standard_gen import CONTAINER_SPECS, generate_case


def synthesize_niche_case(niche: str, seed: int) -> Dict[str, Any]:
    """按目标场景确定性合成一张高针对性考题（尺寸/数量全部由 seed 决定）。"""
    rng = random.Random(int(seed))
    c_code = rng.choice(("20GP", "40HQ", "45HQ"))
    if niche == "multistop_lifo":
        return generate_case("multistop_and_long", seed, container_type=c_code)
    if niche == "fragile_top_cap":
        return generate_case("industrial_mixed", seed, container_type=c_code)
    if niche == "high_hetero_mixed":
        return generate_case("br_high", seed, container_type=c_code)
    if niche == "general_standard":
        return generate_case("br_low", seed, container_type=c_code)

    container = CONTAINER_SPECS[c_code]
    c_vol = container["inner"]["x"] * container["inner"]["y"] * container["inner"]["z"]
    manifest: List[Dict[str, Any]] = []
    if niche == "door_thin_seal":
        for i in range(1, 5):
            manifest.append({
                "sku": f"ADV-MAIN-{i}", "name": f"MainBox-{i}",
                "dimensions": {
                    "length": round(rng.uniform(0.55, 0.95), 3),
                    "width": round(rng.uniform(0.38, 0.65), 3),
                    "height": round(rng.uniform(0.40, 0.72), 3),
                },
                "weightKg": round(rng.uniform(12.0, 28.0), 2),
                "quantity": rng.randint(18, 42), "isElastic": False, "requirement": "",
            })
        for i in range(1, 3):
            manifest.append({
                "sku": f"ADV-DOOR-{i}", "name": f"DoorThinPanel-{i}",
                "dimensions": {
                    "length": round(rng.uniform(0.48, 0.78), 3),
                    "width": round(rng.uniform(0.06, 0.11), 3),
                    "height": round(rng.uniform(0.32, 0.56), 3),
                },
                "weightKg": round(rng.uniform(4.5, 9.0), 2),
                "quantity": rng.randint(45, 95), "isElastic": (i == 2),
                "requirement": "门封，严禁平放，必须竖放",
            })
    else:
        for i in range(1, 6):
            is_thin = i <= 4
            manifest.append({
                "sku": f"ADV-THIN-{i}", "name": f"ThinSheet-{i}",
                "dimensions": {
                    "length": round(rng.uniform(0.60, 1.10), 3),
                    "width": round(rng.uniform(0.05, 0.12) if is_thin else rng.uniform(0.35, 0.55), 3),
                    "height": round(rng.uniform(0.45, 0.85), 3),
                },
                "weightKg": round(rng.uniform(6.0, 18.0), 2),
                "quantity": int(max(10, (c_vol * 0.20) / 0.045)),
                "isElastic": False, "requirement": "防挤压，易碎" if i == 1 else "",
            })
    return {
        "case_id": f"adv_{niche}_{c_code.lower()}_s{seed}",
        "family": f"adv_{niche}",
        "seed": int(seed),
        "container": container,
        "manifest": manifest,
        "meta": {"source": "adversarial"},
    }
