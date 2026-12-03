"""Sprint 3 架构瘦身与商业部署一键打包契约测试。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
ATTIC = ROOT / "frontend" / "_attic"
SRC = ROOT / "frontend" / "src"
APP_BASE_CSS = SRC / "styles" / "appBase.css"

ARCHIVED_ORPHANS = (
    "main.js",
    "sceneManager.js",
    "stateManager.js",
    "uiHandlers.js",
    "dataImportExport.js",
)

REQUIRED_ENV_KEYS = (
    "AICIVS_SAAS_MODE",
    "AICIVS_PAYMENT_MODE",
    "AICIVS_ALLOW_SANDBOX_WEBHOOK",
    "AICIVS_SOLVE_WORKERS",
    "PADDLE_WEBHOOK_SECRET",
    "WECHAT_WEBHOOK_SECRET",
    "ALIPAY_WEBHOOK_SECRET",
    "STRIPE_WEBHOOK_SECRET",
    "AICIVS_JWT_SECRET",
)

SECRET_ASSIGN_PATTERNS = (
    re.compile(r"BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY"),
    re.compile(r"\b(?:sk_live|pk_live|whsec|rk_live)_[A-Za-z0-9]{8,}\b"),
    re.compile(r"^(?:[A-Z0-9_]*SECRET[A-Z0-9_]*)[ \t]*=[ \t]*\S+", re.MULTILINE),
)


def test_orphan_files_archived_to_attic():
    assert (ATTIC / "README.md").is_file(), "缺少 frontend/_attic/README.md"
    for name in ARCHIVED_ORPHANS:
        assert (ATTIC / name).is_file(), f"未归档至 frontend/_attic/: {name}"
        assert not (SRC / name).exists(), f"原路径仍存在孤岛文件: frontend/src/{name}"


def test_index_html_extracted_app_base_css_and_shrunk():
    assert APP_BASE_CSS.is_file(), "缺少 frontend/src/styles/appBase.css"
    css_lines = APP_BASE_CSS.read_text(encoding="utf-8").splitlines()
    assert len(css_lines) >= 2000, f"appBase.css 行数异常偏少: {len(css_lines)}"

    html = INDEX.read_text(encoding="utf-8")
    html_lines = html.splitlines()
    assert len(html_lines) < 10800, f"index.html 行数未降至 10800 以下: {len(html_lines)}"

    base_link = '<link rel="stylesheet" href="/frontend/src/styles/appBase.css">'
    layers_link = '<link rel="stylesheet" href="/frontend/src/styles/layers.css">'
    assert base_link in html, "index.html 未引入 appBase.css"
    assert layers_link in html, "index.html 缺少 layers.css"
    assert html.index(base_link) < html.index(layers_link), "appBase.css 必须在 layers.css 之前引入"


def test_commercial_deploy_files_exist_and_no_hardcoded_secrets():
    dockerfile = ROOT / "Dockerfile"
    compose = ROOT / "docker-compose.yml"
    env_example = ROOT / ".env.example"

    for path in (dockerfile, compose, env_example):
        assert path.is_file(), f"缺少商业部署文件: {path.name}"
        content = path.read_text(encoding="utf-8")
        assert len(content.splitlines()) <= 80, f"{path.name} 超出 80 行上限"
        for pattern in SECRET_ASSIGN_PATTERNS:
            assert pattern.search(content) is None, f"{path.name} 疑似包含硬编码密钥: {pattern.pattern}"

    df_text = dockerfile.read_text(encoding="utf-8")
    assert "FROM python:3.11-slim" in df_text
    assert "EXPOSE 8080" in df_text
    assert "HEALTHCHECK" in df_text and "/api/v1/health" in df_text
    assert re.search(r"^USER\s+(?!root\b)\S+", df_text, re.MULTILINE), "Dockerfile 必须使用非 root 用户"

    dc_text = compose.read_text(encoding="utf-8")
    assert "./data:" in dc_text, "docker-compose.yml 必须挂载 ./data 持久化 SQLite"
    assert ".env" in dc_text, "docker-compose.yml 必须支持 .env 配置"
    assert "AICIVS_PROGRESSIVE_EXPERIMENT" in dc_text

    env_text = env_example.read_text(encoding="utf-8")
    for key in REQUIRED_ENV_KEYS:
        assert f"{key}=" in env_text, f".env.example 缺少环境变量模板项: {key}"
