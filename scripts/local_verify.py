#!/usr/bin/env python3
"""纯本地零 Token 一键验收脚本（3D-AICIVS 工业化/商业化质量门禁）。

用途：
- 替代高 Token 消耗的 AI 测试角色，在本地终端一键完成分级验收，并仅输出极简单行汇总；
- 可选支持 `--ai-analyze`，仅在失败时调用本地 Ollama 或自定义外部兼容 API（如 DeepSeek/Qwen）做归因，零消耗平台配额。

输入：
- `--mode quick|frontend|l2|full`（默认 `quick`）
- `--budget <秒>`：前台双档位求解预算（默认 30s，快速预检可设 15s）
- `--door both|true|false`：前台双档位开关（默认 `both`）
- `--ai-analyze`：失败时调用外部/本地 LLM 做精简归因（读取 `OLLAMA_HOST`/`OLLAMA_MODEL` 或 `EXT_LLM_BASE_URL`/`EXT_LLM_API_KEY`/`EXT_LLM_MODEL`）

输出：
- 标准输出精简汇总（≤ 15 行）；全部通过返回退出码 0，任一门禁失败返回非 0。

调用方：
- 开发者本地终端、Git pre-push hook 或 Swarm 作者自检。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _run_cmd(cmd: List[str]) -> Tuple[int, str]:
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return proc.returncode, (proc.stdout or "").strip()


def run_quick() -> Tuple[bool, List[str]]:
    """L1 冒烟 + 生产路径/门封/前端契约守卫（约 2~5s，0 Token）。"""
    lines: List[str] = []
    rc, out = _run_cmd([sys.executable, "-c", "from backend.solver_v2 import solve; print('import OK')"])
    if rc != 0:
        lines.append(f"L1 冒烟: FAIL ❌ ({out.splitlines()[-1] if out else 'unknown'})")
        return False, lines
    lines.append("L1 冒烟: import OK ✅")

    guard_tests = [
        "tests/test_production_path_guard.py",
        "tests/test_door_sequence.py",
        "tests/test_frontend_cache_provenance.py",
        "tests/test_frontend_progressive_contract.py",
    ]
    existing = [t for t in guard_tests if (ROOT / t).exists()]
    rc, out = _run_cmd([sys.executable, "-m", "pytest", *existing, "-q"])
    summary = out.splitlines()[-1] if out else "no output"
    ok = rc == 0
    lines.append(f"守卫单测 ({len(existing)} suites): {summary} {'✅' if ok else '❌'}")
    return ok, lines


def _run_frontend_single(door_open_stability: bool, budget_sec: float) -> Tuple[bool, str, Dict[str, Any]]:
    """按前台真实 payload（40HQ 内尺寸 12.029×2.330×2.655 + STRICT_A）执行一次完整校验。"""
    from backend.solver_v2 import solve
    from backend.solver_v2.api.adapter import InputAdapter
    from backend.solver_v2.validation.delivery_gate import evaluate_delivery
    from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
    from tests.benchmark_suite import get_benchmark_case_1_14sku

    raw_container, raw_items, *_ = get_benchmark_case_1_14sku()
    container_dict = dict(raw_container)
    container_dict.update({"L": 12.029, "W": 2.330, "H": 2.655, "length": 12.029, "width": 2.330, "height": 2.655})
    container = InputAdapter.parse_container(container_dict)
    cargo_list = InputAdapter.parse_cargo_list(raw_items)

    options: Dict[str, Any] = {
        "time_budget_sec": float(budget_sec),
        "door_open_stability": bool(door_open_stability),
        "door_step_depth": 0.25 if door_open_stability else 0.0,
        "door_seal_confine": True,
        "strict_a": True,
        "policy": "SAFETY_FIRST",
        "mode": "BALANCED",
    }

    t0 = time.perf_counter()
    sol = solve(container, cargo_list, options=options)
    elapsed = time.perf_counter() - t0

    val_res = IndependentGlobalValidator.validate(container, sol.placements, cargo_list)
    violations = int(getattr(val_res, "total_violations", 0) or len(getattr(val_res, "violations", []) or []))
    collisions = int(getattr(val_res, "collision_count", 0) or 0)

    gate = evaluate_delivery(sol, cargo_list, container)
    verdict = gate.get("verdict", "UNKNOWN") if isinstance(gate, dict) else getattr(gate, "verdict", "UNKNOWN")

    rigid_req = sum(
        int(getattr(c, "quantity_required", 0) or (getattr(getattr(c, "quantity", None), "required", 0) or 0))
        for c in cargo_list if not getattr(c, "is_elastic", False)
    )
    rigid_ids = {getattr(c, "sku_id", "") for c in cargo_list if not getattr(c, "is_elastic", False)}
    rigid_placed = sum(
        1 for p in sol.placements
        if (p.get("sku_id", "") if isinstance(p, dict) else getattr(p, "sku_id", "")) in rigid_ids
    )
    rigid_pct = (100.0 * rigid_placed / rigid_req) if rigid_req > 0 else 100.0

    metrics = getattr(sol, "metrics", None) or {}
    util_pct = float(metrics.get("utilization_pct", getattr(sol, "utilization", 0.0) * 100.0))
    cavity = metrics.get("cavity_analysis") or metrics.get("cavity") or {}
    cav_total = float(cavity.get("total_cavity_volume", cavity.get("total", 0.0)) or 0.0)
    cav_cats = cavity.get("exclusion_category_volumes") or cavity.get("categories") or {}
    cav_aband = float(cav_cats.get("STRATEGY_ABANDONED", 0.0) or 0.0)
    cav_max = float(cavity.get("largest_cavity_volume", cavity.get("largest", 0.0)) or 0.0)

    ok = (violations == 0) and (collisions == 0) and (str(verdict).upper() != "REJECT")
    tag = "door=true " if door_open_stability else "door=false"
    line = (
        f"前台40HQ内尺寸({tag}) | 利用率 {util_pct:.2f}% | 刚性 {rigid_pct:.2f}% ({rigid_placed}/{rigid_req}) "
        f"| 空腔 {cav_total:.2f}m³ (abandoned {cav_aband:.2f}m³, max {cav_max:.2f}m³) "
        f"| 违规 {violations} | 碰撞 {collisions} | Gate {verdict} | {elapsed:.1f}s {'✅' if ok else '❌'}"
    )
    info = {
        "door": door_open_stability,
        "util_pct": round(util_pct, 2),
        "rigid_pct": round(rigid_pct, 2),
        "cav_total": round(cav_total, 3),
        "cav_abandoned": round(cav_aband, 3),
        "cav_max": round(cav_max, 3),
        "violations": violations,
        "collisions": collisions,
        "gate": str(verdict),
        "elapsed_s": round(elapsed, 1),
    }
    return ok, line, info


def run_frontend(door_mode: str, budget_sec: float) -> Tuple[bool, List[str]]:
    flags = [True, False] if door_mode == "both" else ([True] if door_mode == "true" else [False])
    all_ok = True
    lines: List[str] = []
    for flag in flags:
        ok, line, _ = _run_frontend_single(flag, budget_sec)
        all_ok = all_ok and ok
        lines.append(line)
    return all_ok, lines


def run_l2() -> Tuple[bool, List[str]]:
    """运行 L2 单用例批诊断，仅摘录关键汇总行。"""
    rc, out = _run_cmd([sys.executable, "scripts/batch_sku_diagnostic.py", "--case", "14-SKU"])
    key_lines = [ln.strip() for ln in out.splitlines() if any(k in ln for k in ("14-SKU", "利用率", "HEALTHY", "VIOLATED", "STARV", "INVERSION"))]
    summary = key_lines[-1] if key_lines else (out.splitlines()[-1] if out else "no output")
    ok = rc == 0 and ("VIOLATED" not in summary) and ("INVERSION" not in summary)
    return ok, [f"L2 14-SKU: {summary} {'✅' if ok else '❌'}"]


def run_regression_guard() -> Tuple[bool, List[str]]:
    rc, out = _run_cmd([sys.executable, "tests/regression_guard.py"])
    tail = [ln.strip() for ln in out.splitlines() if ln.strip()][-3:]
    ok = rc == 0
    return ok, [f"回归守护: {' | '.join(tail) or 'done'} {'✅' if ok else '❌'}"]


def call_external_llm(summary_text: str) -> str:
    """可选外部/本地 LLM 归因（零平台配额消耗）。支持 Ollama 或 OpenAI 兼容端点。"""
    prompt = (
        "你是3D装柜算法测试助手。以下是本地测试失败摘要，请用不超过5行中文指出最可能根因和排查命令：\n\n"
        + summary_text
    )
    ext_url = os.environ.get("EXT_LLM_BASE_URL", "").rstrip("/")
    ext_key = os.environ.get("EXT_LLM_API_KEY", "")
    ext_model = os.environ.get("EXT_LLM_MODEL", "deepseek-chat")

    if ext_url and ext_key:
        req = urllib.request.Request(
            f"{ext_url}/chat/completions",
            data=json.dumps({
                "model": ext_model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {ext_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()

    ollama_host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    ollama_model = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
    req = urllib.request.Request(
        f"{ollama_host}/api/generate",
        data=json.dumps({"model": ollama_model, "prompt": prompt, "stream": False}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return str(data.get("response", "")).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="3D-AICIVS 纯本地零 Token 验收工具")
    parser.add_argument("--mode", choices=["quick", "frontend", "l2", "full"], default="quick")
    parser.add_argument("--budget", type=float, default=30.0, help="前台求解时间预算(秒)")
    parser.add_argument("--door", choices=["both", "true", "false"], default="both")
    parser.add_argument("--ai-analyze", action="store_true", help="失败时调用本地 Ollama/外部 API 归因")
    args = parser.parse_args()

    all_ok = True
    report: List[str] = []

    if args.mode in ("quick", "full"):
        ok, lines = run_quick()
        all_ok = all_ok and ok
        report.extend(lines)
        if not ok and args.mode == "full":
            print("\n".join(report))
            return 1

    if args.mode in ("frontend", "full"):
        ok, lines = run_frontend(args.door, args.budget)
        all_ok = all_ok and ok
        report.extend(lines)

    if args.mode in ("l2", "full"):
        ok, lines = run_l2()
        all_ok = all_ok and ok
        report.extend(lines)

    if args.mode == "full":
        ok, lines = run_regression_guard()
        all_ok = all_ok and ok
        report.extend(lines)

    output = "\n".join(report)
    print(output)

    if not all_ok and args.ai_analyze:
        try:
            print("\n[外部模型归因]\n" + call_external_llm(output))
        except Exception as exc:
            print(f"\n[外部模型归因跳过] 未检测到可用 Ollama/EXT_LLM 配置: {exc}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
