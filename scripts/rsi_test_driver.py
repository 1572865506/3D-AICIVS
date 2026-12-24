#!/usr/bin/env python3
"""
离线 RSI 练功房测试驱动（实时进度 + 自包含 HTML 报告）。

用途：
- 串起健康检查 → 三套件确定性 → 加速核一致性 → CMA-ES → GP → daemon → 并行吞吐；
- 阶段实现见 `scripts/rsi_test_stages.py`，本文件只负责编排与报告渲染；
- 每个阶段实时打印一行进度（含关键指标），同时追加 JSONL 事件流，
  结束后生成 `data/rsi/reports/<run_id>/` 下的 events.jsonl / report.md / report.html。

输入/输出：
- 输入：`--profile smoke|standard|full`、可选 niche / 步数 / skip
- 输出：控制台进度、事件流、Markdown 与 HTML 报告、退出码

被谁调用：
- scripts/rsi_test_lab.sh、backend/solver_v2/rsi/test_runner.py（admin 后台）
"""
import argparse
from datetime import datetime, timezone
import html
import json
import os
import platform
from pathlib import Path
import sys
import time
import traceback
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:  # 作为脚本运行（sys.path[0]=scripts）或作为包导入
    from scripts.rsi_test_stages import PROFILES, STAGES, StageResult  # noqa: F401
except ImportError:  # pragma: no cover
    from rsi_test_stages import PROFILES, STAGES, StageResult  # type: ignore

DATA_DIR = Path(os.environ.get("RSI_DATA_DIR") or (PROJECT_ROOT / "data" / "rsi"))


class Reporter:
    """实时进度 + JSONL 事件流 + Markdown/HTML 报告生成器。"""

    def __init__(self, run_id: str, profile: str, out_dir: Path) -> None:
        self.run_id, self.profile, self.out_dir = run_id, profile, out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = out_dir / "events.jsonl"
        self.start = time.time()
        self.results: List[StageResult] = []
        self._total = 0
        self._index = 0

    # ---------------- 控制台 ----------------
    def say(self, line: str) -> None:
        """立刻刷新一行到 stdout（ssh 管道下也能实时看到）。"""
        print(line, flush=True)

    def event(self, kind: str, **payload: Any) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(), "kind": kind, **payload}
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def set_total(self, total: int) -> None:
        self._total = total
        self.say(f"[plan] 共 {total} 个阶段，profile={self.profile}，报告目录: {self.out_dir}")

    def stage_begin(self, name: str) -> StageResult:
        self._index += 1
        res = StageResult(name=name, started_at=time.time())
        self.results.append(res)
        self.say(f"[{self._index}/{self._total}] ▶ {name} ...")
        self.event("stage_begin", stage=name, index=self._index)
        return res

    def stage_end(self, res: StageResult) -> None:
        res.seconds = round(time.time() - res.started_at, 2)
        icon = {"PASS": "✅", "FAIL": "❌", "SKIP": "⏭"}.get(res.status, "•")
        detail = " ".join(f"{k}={v}" for k, v in list(res.metrics.items())[:6])
        self.say(f"[{self._index}/{self._total}] {icon} {res.name} {res.seconds}s  {detail}")
        self.event("stage_end", stage=res.name, status=res.status,
                   seconds=res.seconds, metrics=res.metrics, notes=res.notes)

    # ---------------- 报告 ----------------
    def finish(self) -> Dict[str, Any]:
        total_s = round(time.time() - self.start, 2)
        failed = [r for r in self.results if r.status == "FAIL"]
        summary = {
            "run_id": self.run_id,
            "profile": self.profile,
            "started_at": datetime.fromtimestamp(self.start, tz=timezone.utc).isoformat(),
            "seconds": total_s,
            "stages": len(self.results),
            "passed": sum(1 for r in self.results if r.status == "PASS"),
            "failed": len(failed),
            "skipped": sum(1 for r in self.results if r.status == "SKIP"),
            "host": platform.node(),
            "platform": f"{platform.system()}-{platform.machine()}",
            "python": platform.python_version(),
            "cpu": os.cpu_count(),
            "results": [
                {"name": r.name, "status": r.status, "seconds": r.seconds,
                 "metrics": r.metrics, "notes": r.notes, "log": r.log[-80:]}
                for r in self.results
            ],
        }
        (self.out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.out_dir / "report.md").write_text(self._render_md(summary), encoding="utf-8")
        (self.out_dir / "report.html").write_text(self._render_html(summary), encoding="utf-8")
        self.say(f"[done] {summary['passed']} passed / {summary['failed']} failed / "
                 f"{summary['skipped']} skipped，总耗时 {total_s}s")
        self.say(f"[done] HTML 报告: {self.out_dir / 'report.html'}")
        return summary

    @staticmethod
    def _render_md(s: Dict[str, Any]) -> str:
        lines = [
            f"# RSI 练功房测试报告 · {s['run_id']}",
            "",
            f"- profile: `{s['profile']}`",
            f"- 主机: `{s['host']}` ({s['platform']}, {s['cpu']} vCPU, Python {s['python']})",
            f"- 总耗时: **{s['seconds']}s**",
            f"- 结果: **{s['passed']} passed / {s['failed']} failed / {s['skipped']} skipped**",
            "",
            "| # | 阶段 | 状态 | 耗时(s) | 关键指标 |",
            "|:--|:---|:---|:---|:---|",
        ]
        for i, r in enumerate(s["results"], 1):
            metrics = ", ".join(f"{k}={v}" for k, v in r["metrics"].items()) or "-"
            lines.append(f"| {i} | {r['name']} | {r['status']} | {r['seconds']} | {metrics} |")
        for r in s["results"]:
            if r["log"] or r["notes"]:
                lines += ["", f"### {r['name']} ({r['status']})", "```", *r["log"], "```"]
                if r["notes"]:
                    lines += ["", r["notes"]]
        return "\n".join(lines) + "\n"

    @staticmethod
    def _render_html(s: Dict[str, Any]) -> str:
        def esc(x: Any) -> str:
            return html.escape(str(x))

        rows = []
        for i, r in enumerate(s["results"], 1):
            color = {"PASS": "#1a7f37", "FAIL": "#cf222e", "SKIP": "#9a6700"}.get(r["status"], "#555")
            metrics = "".join(
                f"<tr><td class=k>{esc(k)}</td><td>{esc(v)}</td></tr>" for k, v in r["metrics"].items()
            )
            log = esc("\n".join(r["log"][-60:]))
            rows.append(f"""
            <tr>
              <td>{i}</td>
              <td><b>{esc(r['name'])}</b></td>
              <td style="color:{color};font-weight:600">{esc(r['status'])}</td>
              <td>{esc(r['seconds'])}</td>
              <td>
                <details><summary>指标 / 日志</summary>
                  <table class=kv>{metrics}</table>
                  <pre>{log}</pre>
                </details>
              </td>
            </tr>""")
        return f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>RSI 测试报告 · {esc(s['run_id'])}</title>
<style>
 body{{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:24px;color:#1f2328}}
 h1{{font-size:20px}} .meta{{color:#57606a;font-size:13px;margin-bottom:16px}}
 .cards{{display:flex;gap:12px;margin:16px 0}} .card{{border:1px solid #d0d7de;border-radius:8px;padding:10px 16px}}
 .card b{{font-size:22px;display:block}} table{{border-collapse:collapse;width:100%;font-size:13px}}
 th,td{{border-bottom:1px solid #d0d7de;padding:8px;text-align:left;vertical-align:top}}
 th{{background:#f6f8fa}} .kv{{margin:6px 0}} .kv td{{border:none;padding:2px 10px 2px 0}}
 td.k{{color:#57606a}} pre{{background:#f6f8fa;padding:8px;border-radius:6px;max-height:320px;overflow:auto}}
 details summary{{cursor:pointer;color:#0969da}}
</style></head><body>
<h1>RSI 练功房测试报告</h1>
<div class=meta>run_id: <code>{esc(s['run_id'])}</code> · profile: <code>{esc(s['profile'])}</code><br>
主机: {esc(s['host'])}（{esc(s['platform'])}，{esc(s['cpu'])} vCPU，Python {esc(s['python'])}）<br>
开始: {esc(s['started_at'])} · 总耗时: {esc(s['seconds'])}s</div>
<div class=cards>
  <div class=card><b style="color:#1a7f37">{esc(s['passed'])}</b>PASS</div>
  <div class=card><b style="color:#cf222e">{esc(s['failed'])}</b>FAIL</div>
  <div class=card><b style="color:#9a6700">{esc(s['skipped'])}</b>SKIP</div>
  <div class=card><b>{esc(s['stages'])}</b>阶段</div>
</div>
<table><thead><tr><th>#</th><th>阶段</th><th>状态</th><th>耗时(s)</th><th>明细</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</body></html>
"""


# ---------------------------------------------------------------- 阶段实现
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="离线 RSI 练功房测试驱动")
    parser.add_argument("--profile", default="smoke", choices=tuple(PROFILES))
    parser.add_argument("--niche", default="general_standard")
    parser.add_argument("--max-steps", type=int, default=None)
    parser.add_argument("--skip", default="", help="逗号分隔的阶段关键字，例如 gp,throughput")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args(argv)

    cfg = dict(PROFILES[args.profile])
    cfg["niche"] = args.niche
    if args.max_steps:
        cfg["max_steps"] = args.max_steps

    run_id = args.run_id or datetime.now().strftime("%Y%m%dT%H%M%S")
    reporter = Reporter(run_id, args.profile, DATA_DIR / "reports" / run_id)
    skip_keys = [s.strip() for s in args.skip.split(",") if s.strip()]
    planned = [(n, f) for n, f in STAGES if not any(k in n for k in skip_keys)]
    reporter.set_total(len(planned))

    for name, fn in planned:
        res = reporter.stage_begin(name)
        try:
            fn(res, cfg)
        except Exception as exc:  # noqa: BLE001 - 单阶段失败不能中断整轮测试
            res.status = "FAIL"
            res.notes = f"{type(exc).__name__}: {exc}"
            res.log.append(traceback.format_exc()[-1500:])
        if res.status == "PENDING":
            res.status = "PASS"
        reporter.stage_end(res)

    summary = reporter.finish()
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
