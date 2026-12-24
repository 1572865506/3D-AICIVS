#!/usr/bin/env python3
"""2D X-Y 精确拼块原型：块内用 guillotine 递归拼满矩形。

用途：
    解决 exact_recipe_builder 的“列深不一致 → 背隙”问题。
    块内按 (dx,dy) 矩形做二维 guillotine 拼合，允许不同深度列并排；
    每次选择列后把剩余空间拆成 right/back 两个矩形，递归填满。

输入：14-SKU 货单、容器、满高列候选。
输出：块填充率与块列表（供 slab 引擎回灌）。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.bidirectional_ems_prototype import _sku_to_tensor
from backend.solver_v2.solver import exact_recipe_builder as er
from tests.benchmark_suite import get_benchmark_case_1_14sku

EPS = 1e-4


def _col_key(c) -> Tuple:
    return (round(c.dx, 3), round(c.dy, 3), round(c.dz, 3),
            tuple(sorted(c.sku_counts.items())))


def _fits_in_rem(col, rem) -> bool:
    return all(rem.get(sid, 0) >= cnt for sid, cnt in col.sku_counts.items())


def _take(col, rem, sign=-1):
    for sid, cnt in col.sku_counts.items():
        rem[sid] = rem.get(sid, 0) + sign * cnt


def pack_block(D: float, W: float, H: float, cols, rem,
               node_limit: int = 6000) -> er.CompoundBlock | None:
    """在一个 D×W×H 的块空间内做 guillotine 递归拼列。"""
    nodes = 0

    def dfs(free, chosen, cargo):
        nonlocal nodes
        nodes += 1
        if nodes > node_limit:
            return chosen, cargo
        # 选面积最大的自由矩形
        if not free:
            return chosen, cargo
        free_sorted = sorted(free, key=lambda r: r[2] * r[3], reverse=True)
        rect = free_sorted[0]
        rest = free_sorted[1:]
        x, y, dx, dy = rect
        best_chosen, best_cargo = chosen, cargo
        for col in cols:
            if col.dx > dx + EPS or col.dy > dy + EPS:
                continue
            if not _fits_in_rem(col, rem):
                continue
            _take(col, rem)
            right = (x, y + col.dy, col.dx, dy - col.dy)
            back = (x + col.dx, y, dx - col.dx, dy)
            new_free = list(rest)
            if right[2] > 0.08 + EPS and right[3] > 0.08 + EPS:
                new_free.append(right)
            if back[2] > 0.08 + EPS and back[3] > 0.08 + EPS:
                new_free.append(back)
            ch, cg = dfs(new_free, chosen + [(col, x, y)], cargo + col.cargo_vol)
            _take(col, rem, +1)
            if cg > best_cargo + EPS:
                best_chosen, best_cargo = ch, cg
        # 也可以放弃该矩形，继续填其他矩形
        if rest:
            ch, cg = dfs(rest, chosen, cargo)
            if cg > best_cargo + EPS:
                best_chosen, best_cargo = ch, cg
        return best_chosen, best_cargo

    chosen, cargo = dfs([(0.0, 0.0, D, W)], [], 0.0)
    if not chosen:
        return None
    boxes = []
    sku_counts: Dict[str, int] = {}
    weight = 0.0
    for col, x, y in chosen:
        boxes.extend(er._offset_boxes(col.boxes, x, y, 0.0))
        for sid, cnt in col.sku_counts.items():
            sku_counts[sid] = sku_counts.get(sid, 0) + cnt
        weight += col.total_weight_kg
    rigid = {sid: True for sid in sku_counts}
    return er._build_compound_block(
        D, W, H, boxes, sku_counts, cargo, False, weight,
        {sid: 10**9 for sid in sku_counts}, rigid,
    )


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    tensors = [_sku_to_tensor(c, False) for c in cargo]
    rem = {c.sku_id: c.quantity.required for c in cargo}
    metas = er._extract_sku_metas(tensors, rem, True, False)
    cols = (er._make_pure_columns(metas, container.Lz, container.Ly, 1.5)
            + er._make_mixed_columns(metas, container.Lz, container.Ly, 1.5))
    cols = [c for c in cols if c.dz >= container.Lz - 0.03]
    # 去重、按体积排序
    seen, unique = set(), []
    for c in sorted(cols, key=lambda c: c.cargo_vol, reverse=True):
        k = _col_key(c)
        if k not in seen:
            seen.add(k); unique.append(c)
    print('full-height cols', len(unique))
    for D in (0.6, 0.8, 1.0, 1.2):
        t0 = time.time()
        blk = pack_block(D, container.Ly, container.Lz, unique, dict(rem))
        if blk is None:
            print('D', D, 'no block'); continue
        print('D', D, 'fill', round(blk.fill_ratio, 4), 'vol', round(blk.cargo_vol, 3),
              'dims', (round(blk.dx, 3), round(blk.dy, 3), round(blk.dz, 3)),
              'skus', blk.sku_counts, 'elapsed', round(time.time() - t0, 2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
