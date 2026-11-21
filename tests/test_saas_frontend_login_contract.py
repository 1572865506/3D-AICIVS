"""前台 SaaS 登录契约：后端 base 为 /api/v1 时不得重复拼前缀。

回归背景：
    saasClient.apiUrl() 原来只处理 base 以 '/api' 结尾的情况；
    当页面配置 __VITE_LOADING_API_URL__='/api/v1' 时，登录请求会变成
    POST /api/v1/api/v1/auth/login → 404，表现为“前台登录失败”。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAAS_CLIENT = ROOT / "frontend" / "src" / "saasClient.js"


def test_saas_client_handles_api_v1_base_without_duplicate_prefix():
    src = SAAS_CLIENT.read_text(encoding="utf-8")
    assert "base.endsWith('/api/v1')" in src
    assert "path.startsWith('/api/v1')" in src
    assert "path.slice('/api/v1'.length)" in src


def test_saas_client_login_uses_single_api_v1_prefix():
    src = SAAS_CLIENT.read_text(encoding="utf-8")
    assert "apiFetch('/api/v1/auth/login'" in src
    assert "/api/v1/api/v1" not in src
