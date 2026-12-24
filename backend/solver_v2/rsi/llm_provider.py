"""
独立外部大模型代码变异客户端（LLM Mutator Provider，双模架构之一）。

用途：
- 零第三方重依赖，仅使用 Python 标准库 urllib.request 支持 OpenAI-Compatible、
  Gemini REST API 与 Anthropic Messages API；
- 当环境变量 RSI_LLM_API_KEY 存在时激活，支持服务器/运营后台无人值守挂机代码进化；
- 未配置密钥时 is_configured() 返回 False，系统优雅降级至 Carbon Agent CLI 模式。

输入/输出：
- 输入：环境变量（RSI_LLM_API_KEY, RSI_LLM_BASE_URL, RSI_LLM_MODEL, RSI_LLM_PROVIDER）与 Prompt
- 输出：提取后的纯 Python 算子源码文本

被谁调用：
- backend/solver_v2/rsi/evolver.py、backend/api/rsi_admin_api.py
"""
import json
import os
import re
from typing import Any, Dict, Optional
import urllib.error
import urllib.request


def _strip_code_fence(text: str) -> str:
    """剥离大模型输出中的 Markdown 代码块围栏。"""
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return text.strip()


class LLMMutatorProvider:
    """支持多协议的轻量外部大模型代码变异请求器。"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.environ.get("RSI_LLM_API_KEY", "")).strip()
        self.base_url = (base_url if base_url is not None else os.environ.get("RSI_LLM_BASE_URL", "")).strip()
        self.model = (model if model is not None else os.environ.get("RSI_LLM_MODEL", "")).strip()
        self.provider = (provider if provider is not None else os.environ.get("RSI_LLM_PROVIDER", "")).strip().lower()
        if not self.provider:
            if "anthropic" in self.base_url:
                self.provider = "anthropic"
            elif "generativelanguage" in self.base_url or self.model.startswith("gemini"):
                self.provider = "gemini"
            else:
                self.provider = "openai"
        if not self.model:
            self.model = {
                "gemini": "gemini-2.5-pro",
                "anthropic": "claude-sonnet-4-20250514",
                "openai": "gpt-4o-mini",
            }.get(self.provider, "gpt-4o-mini")

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def status_summary(self) -> Dict[str, Any]:
        return {
            "configured": self.is_configured(),
            "provider": self.provider,
            "model": self.model if self.is_configured() else "",
        }

    def generate_operator_code(self, prompt: str, *, timeout_s: float = 60.0) -> str:
        if not self.is_configured():
            raise RuntimeError("未配置 RSI_LLM_API_KEY，请改用 Carbon Agent CLI 模式或配置 API 密钥")

        if self.provider == "gemini":
            base = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
            url = f"{base.rstrip('/')}/models/{self.model}:generateContent?key={self.api_key}"
            body = {"contents": [{"parts": [{"text": prompt}]}]}
            headers = {"Content-Type": "application/json"}
            data = self._post_json(url, body, headers, timeout_s)
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return _strip_code_fence(text)

        if self.provider == "anthropic":
            url = (self.base_url or "https://api.anthropic.com/v1") .rstrip("/") + "/messages"
            body = {
                "model": self.model,
                "max_tokens": 2048,
                "messages": [{"role": "user", "content": prompt}],
            }
            headers = {
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            }
            data = self._post_json(url, body, headers, timeout_s)
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            return _strip_code_fence(text)

        # 默认 OpenAI-Compatible Chat Completions
        url = (self.base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        body = {
            "model": self.model,
            "temperature": 0.4,
            "messages": [
                {"role": "system", "content": "只输出合法纯 Python 代码，不要额外长篇解释。"},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        data = self._post_json(url, body, headers, timeout_s)
        text = data["choices"][0]["message"]["content"]
        return _strip_code_fence(text)

    @staticmethod
    def _post_json(url: str, body: Dict[str, Any], headers: Dict[str, str], timeout_s: float) -> Dict[str, Any]:
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
            raise RuntimeError(f"LLM API HTTP {exc.code}: {detail}") from exc
