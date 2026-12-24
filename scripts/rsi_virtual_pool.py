#!/usr/bin/env python3
"""
虚拟货单池 CLI：构建训练/盲测题库并查看看板。

用途：
- 把客户视角生成的货单落盘成稳定题库（训练 dev 与盲测共用同一分布、种子区间互斥）；
- 打印考题目录：总数、各场景/发货方画像/瓶颈分布、参数覆盖度，便于人工核对"我们有哪些考题"。

用法：
  python scripts/rsi_virtual_pool.py --build                 # 构建训练池（每场景 48 道）
  python scripts/rsi_virtual_pool.py --build --split blind    # 构建盲测池
  python scripts/rsi_virtual_pool.py --show                   # 查看看板

被谁调用：开发者终端手工运维
"""
import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.virtual_pool import catalog, ensure_pool  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="虚拟货单池构建与看板")
    ap.add_argument("--data-dir", default="data/rsi")
    ap.add_argument("--split", default="train", choices=("train", "blind"))
    ap.add_argument("--per-niche", type=int, default=48)
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    if args.build:
        m = ensure_pool(data_dir, split=args.split, per_niche=args.per_niche, force=args.force)
        print(f"已构建 {args.split} 池：{m['cases']} 道，种子区间 {m['seed_range']}")
        print(f"各场景：{m['per_niche_kept']}")
    if args.build or args.show:
        c = catalog(data_dir, args.split)
        if not c["available"]:
            print(c.get("hint") or "题库不可用")
            return 0
        print(f"\n== 考题目录（{c['split']}）==")
        print(f"总数 {c['cases']} · 生成于 {c['generated_at']} · 种子区间 {c['seed_range']}")
        print(f"场景分布   {c['per_niche']}")
        print(f"画像分布   {c['per_profile']}")
        print(f"瓶颈分布   {c['per_binding']}")
        for key in ("volume_ratio", "density_kg_m3", "elastic_ratio", "sku_count", "ub_util_pct"):
            print(f"  {key:16s} {c['coverage'][key]}")
        print(f"\n抽样 {len(c['samples'])} 道：")
        for s in c["samples"][:10]:
            print(f"  {s['case_id']:44s} {s['niche']:18s} {s['profile']:20s} "
                  f"{s['container']} sku={s['sku_count']:3d} vol={s['volume_ratio']:.2f} UB={s['ub_util_pct']:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
