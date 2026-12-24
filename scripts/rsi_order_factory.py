#!/usr/bin/env python3
"""
虚拟货单工厂 CLI：按客户（发货方）视角生成货单池并输出覆盖度报告。

用途：
- 没有更多真实脱敏货单时，用**发货方画像**生成物理合理的虚拟货单补充训练/盲测；
- 报告会同时给出「自然产生的场景分布」——这不是用来配平的目标，而是观察
  我们 6 大场景分类与真实订舱结构差多远。

用法：
  python scripts/rsi_order_factory.py --report                    # 只看覆盖度
  python scripts/rsi_order_factory.py --count 300 --out data/rsi/virtual_train.jsonl
  python scripts/rsi_order_factory.py --count 100 --blind --out data/rsi/virtual_blind.jsonl

被谁调用：开发者终端手工运维；后续 RSI dev 题池扩容亦可复用其产物
"""
import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.order_factory import (  # noqa: E402
    BLIND_SEED_RANGE, TRAIN_SEED_RANGE, coverage_report, generate_batch,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="虚拟货单工厂（客户视角宽域生成）")
    ap.add_argument("--count", type=int, default=180, help="生成多少张货单")
    ap.add_argument("--blind", action="store_true", help="用盲测种子区间（默认训练区间）")
    ap.add_argument("--out", default="", help="落盘为 .jsonl")
    ap.add_argument("--report", action="store_true", help="只打印覆盖度报告，不落盘")
    args = ap.parse_args()

    span = BLIND_SEED_RANGE if args.blind else TRAIN_SEED_RANGE
    pool = generate_batch(args.count, seed_base=span[0], span=span)
    rep = coverage_report(pool)

    print(f"种子区间: {span[0]}..{span[1]}（{'盲测' if args.blind else '训练'}）")
    print(f"生成题数: {rep['cases']}")
    print("参数覆盖度（客户视角，未按题库定制）：")
    for key in ("volume_ratio", "density_kg_m3", "elastic_ratio", "sku_count",
                "ub_util_pct", "payload_ratio"):
        print(f"  {key:16s} {rep[key]}")
    print(f"  binding          {rep['binding']}")
    print(f"  载重瓶颈题数     {rep['weight_bound_cases']}")
    print(f"  UB<=60% 难题数   {rep['hard_cases_ub_le_60']}")
    print(f"  发货方画像分布   {rep['profiles']}")
    print(f"  自然场景分布     {rep['niches_natural']}")

    if args.out and not args.report:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            for case in pool:
                fh.write(json.dumps(case, ensure_ascii=False) + "\n")
        print(f"\n已写入 {out_path}（{len(pool)} 行）")
        stats_path = out_path.with_suffix(".coverage.json")
        stats_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"覆盖度报告 {stats_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
