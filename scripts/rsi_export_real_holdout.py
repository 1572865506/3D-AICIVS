"""
W7 真实订单导出：把错题本里的脱敏真实订单写入独立 `real_holdout`。

用途：
- 从 ledger.hard_cases 读取 `source=online_anonymized` 的脱敏真实订单；
- 只保留求解所需字段，去重后写入 `<data_dir>/real_holdout/cases.jsonl`；
- `real_holdout` 永不参与训练/门禁，仅供北极星真实子集评估。

输入/输出：
- 输入：--data-dir / --source（默认 online_anonymized）/ --out
- 输出：real_holdout/cases.jsonl + 统计

被谁调用：
- W7 数据整理、运维手动
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402


def export(data_dir: Path, *, source: str = "online_anonymized",
           out: Path = None) -> Dict[str, Any]:
    ledger = RSILedger(Path(data_dir) / "rsi_ledger.db")
    rows = ledger._conn.execute(
        "SELECT case_id, niche, case_json FROM hard_cases WHERE source = ? ORDER BY case_id",
        (str(source),)).fetchall()
    seen = set()
    cases: List[Dict[str, Any]] = []
    for case_id, niche, raw in rows:
        try:
            case = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        cid = str(case.get("case_id") or case_id)
        if cid in seen:
            continue
        seen.add(cid)
        cases.append({
            "case_id": cid,
            "niche": niche,
            "container": case.get("container"),
            "manifest": case.get("manifest"),
            "meta": {**(case.get("meta") or {}), "source": source,
                     "real_order": True},
        })
    out_path = Path(out) if out else Path(data_dir) / "real_holdout" / "cases.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + ("\n" if cases else ""),
                   encoding="utf-8")
    os.replace(tmp, out_path)
    ledger.close()
    return {"source": source, "out": str(out_path), "cases": len(cases),
            "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W7 导出真实订单到 real_holdout")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--source", default="online_anonymized")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    print(json.dumps(export(Path(args.data_dir), source=args.source,
                            out=Path(args.out) if args.out else None),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
