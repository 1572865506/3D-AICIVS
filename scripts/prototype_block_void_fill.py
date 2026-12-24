#!/usr/bin/env python3
"""块内空隙填充原型：对 exact_recipe 生成的 CompoundBlock 做局部 3D 补空。

用途：
    只研究“块内 3~5% 空隙能否用剩余小件填掉”，不改生产求解器。
    对每个块，用块内已有箱体顶面作为支撑面，尝试剩余 SKU 的合法朝向；
    通过局部 AABB/支撑检查后追加 BlockBox，重新计算 fill_ratio。

用法：
    python scripts/prototype_block_void_fill.py
"""

from __future__ import annotations

import sys
from collections import Counter
from itertools import permutations
from pathlib import Path
from typing import List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.bidirectional_ems_prototype import _sku_to_tensor
from backend.solver_v2.solver.exact_recipe_builder import (
    BlockBox,
    CompoundBlock,
    generate_mixed_height_blocks,
)
from tests.benchmark_suite import get_benchmark_case_1_14sku

EPS = 1e-4
MIN_SUPPORT = 0.70


def _overlap(a0, a1, b0, b1) -> float:
    return min(a1, b1) - max(a0, b0)


def _box_of(b: BlockBox):
    return b.ox, b.oy, b.oz, b.ox + b.dx, b.oy + b.dy, b.oz + b.dz


def _collides(c, boxes) -> bool:
    for b in boxes:
        x0, y0, z0, x1, y1, z1 = _box_of(b)
        if (_overlap(c[0], c[3], x0, x1) > EPS
                and _overlap(c[1], c[4], y0, y1) > EPS
                and _overlap(c[2], c[5], z0, z1) > EPS):
            return True
    return False


def _support_ratio(c, boxes) -> float:
    if c[2] <= 1e-3:
        return 1.0
    area = max(EPS, (c[3] - c[0]) * (c[4] - c[1]))
    contact = 0.0
    for b in boxes:
        x0, y0, z0, x1, y1, z1 = _box_of(b)
        if abs(z1 - c[2]) > 2e-3:
            continue
        contact += max(0.0, _overlap(c[0], c[3], x0, x1)) * max(
            0.0, _overlap(c[1], c[4], y0, y1))
    return min(1.0, contact / area)


def _orientations(sku) -> List[Tuple[float, float, float, str, bool]]:
    dims = (sku.box.x, sku.box.y, sku.box.z)
    pol = sku.orientation_policy
    out, seen = [], set()
    for perm in permutations(range(3)):
        dx, dy, dz = dims[perm[0]], dims[perm[1]], dims[perm[2]]
        key = (round(dx, 4), round(dy, 4), round(dz, 4))
        if key in seen:
            continue
        seen.add(key)
        if dz == sku.box.z and pol.allow_upright:
            out.append((dx, dy, dz, "UPRIGHT_NORMAL", False))
        elif dz == sku.box.y and pol.allow_flat:
            out.append((dx, dy, dz, "FLAT_NORMAL", True))
        elif dz == sku.box.x and pol.allow_side:
            out.append((dx, dy, dz, "SIDE_NORMAL", False))
    return out


def fill_block(block: CompoundBlock, sku_map, rem_qty) -> CompoundBlock:
    boxes = list(block.boxes)
    added = 0
    # 先小件后大件；只补块内空隙，不改变块外轮廓。
    sku_order = sorted(sku_map.values(), key=lambda s: s.box.x * s.box.y * s.box.z)
    for _pass in range(4):
        changed = False
        for sku in sku_order:
            available = rem_qty.get(sku.sku_id, 0) - block.sku_counts.get(sku.sku_id, 0)
            if available <= 0:
                continue
            for dx, dy, dz, ori, is_flat in _orientations(sku):
                if dx > block.dx + EPS or dy > block.dy + EPS or dz > block.dz + EPS:
                    continue
                # 候选位置：已有箱体顶面 + 块内网格边缘
                zs = sorted({0.0} | {round(b.oz + b.dz, 4) for b in boxes})
                xs = {0.0, round(block.dx - dx, 4)}
                ys = {0.0, round(block.dy - dy, 4)}
                for b in boxes:
                    x0, y0, _, x1, y1, _ = _box_of(b)
                    xs.update((round(x0, 4), round(x1 - dx, 4)))
                    ys.update((round(y0, 4), round(y1 - dy, 4)))
                # 支撑面内部网格：块内空隙常在两列之间，仅靠边缘会漏掉。
                step = 0.08
                gx = 0.0
                while gx <= block.dx - dx + EPS:
                    xs.add(round(gx, 4)); gx += step
                gy = 0.0
                while gy <= block.dy - dy + EPS:
                    ys.add(round(gy, 4)); gy += step
                for z in zs:
                    if z + dz > block.dz + EPS:
                        continue
                    for x in sorted(v for v in xs if 0 <= v <= block.dx - dx + EPS):
                        for y in sorted(v for v in ys if 0 <= v <= block.dy - dy + EPS):
                            cand = (x, y, z, x + dx, y + dy, z + dz)
                            if _collides(cand, boxes):
                                continue
                            if _support_ratio(cand, boxes) < MIN_SUPPORT - 1e-4:
                                continue
                            boxes.append(BlockBox(
                                sku_id=sku.sku_id, dx=dx, dy=dy, dz=dz,
                                ox=x, oy=y, oz=z, weight_kg=sku.weight_kg,
                                orientation=ori, is_elastic=bool(sku.quantity.is_elastic),
                            ))
                            block.sku_counts[sku.sku_id] = block.sku_counts.get(sku.sku_id, 0) + 1
                            added += 1
                            available -= 1
                            changed = True
                            if available <= 0:
                                break
                        if available <= 0:
                            break
                    if available <= 0:
                        break
                if available <= 0:
                    break
        if not changed:
            break
    if added:
        block.cargo_vol = sum(b.dx * b.dy * b.dz for b in boxes)
        block.fill_ratio = block.cargo_vol / max(EPS, block.dx * block.dy * block.dz)
        block.total_weight_kg = sum(b.weight_kg for b in boxes)
        block.completes_skus = sum(
            1 for sid, cnt in block.sku_counts.items()
            if cnt < rem_qty.get(sid, 0)
        )
    return block


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    tensors = [_sku_to_tensor(c, False) for c in cargo]
    sku_map = {c.sku_id: c for c in cargo}
    rem = {c.sku_id: c.quantity.required for c in cargo}
    blocks = generate_mixed_height_blocks(
        tensors, rem, container.Lz, container.Ly, 0.8, True, False, 200)
    blocks.sort(key=lambda b: b.fill_ratio, reverse=True)
    print(f"candidates={len(blocks)}")
    mixed = [b for b in blocks if b.fill_ratio < 0.97][:5]
    for blk in mixed:
        before = (blk.fill_ratio, blk.cargo_vol, dict(blk.sku_counts))
        fill_block(blk, sku_map, rem)
        print(
            f"before fill={before[0]:.3f} vol={before[1]:.3f} "
            f"-> after fill={blk.fill_ratio:.3f} vol={blk.cargo_vol:.3f} "
            f"+{sum(blk.sku_counts.values()) - sum(before[2].values())} boxes "
            f"skus={blk.sku_counts}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
