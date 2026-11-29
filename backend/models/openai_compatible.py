from __future__ import annotations
import os
from typing import Any
from .base import BaseModelAdapter, ModelAdapterError


class OpenAICompatibleAdapter(BaseModelAdapter):
    """透過 OpenAI Python SDK 呼叫 OpenAI-compatible Chat Completions API。

    provider 可為 ollama、gemini、openai 或 groq；僅 endpoint/key 不同，
    請求與 Tool Calling 流程共用同一實作。
    """
    DEFAULTS = {
        "ollama": {"base_url": "http://127.0.0.1:11434/v1", "api_key": "ollama"},
        "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "api_key_env": "GEMINI_API_KEY"},
        "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"},
        "groq": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"},
    }

    def __init__(self, provider: str, model: str, *, base_url: str | None = None,
                 api_key: str | None = None, timeout: float = 120.0, max_retries: int | None = None):
        if provider not in self.DEFAULTS:
            raise ValueError(f"不支援的模型供應商：{provider}")
        config = self.DEFAULTS[provider]
        key = api_key or (os.getenv(config.get("api_key_env", ""), "") if config.get("api_key_env") else config["api_key"])
        if not key:
            env_name = config.get("api_key_env", "API Key")
            raise ModelAdapterError(f"找不到 {env_name}，請先設定環境變數。", status=503)
        self.provider = provider
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ModelAdapterError("尚未安裝 openai，請執行 pip install -r requirements.txt。", status=503) from exc
        options = {} if max_retries is None else {"max_retries": max_retries}
        self.client = OpenAI(base_url=base_url or config["base_url"], api_key=key, timeout=timeout, **options)
        super().__init__(model)

    def _extra_kwargs(self) -> dict[str, Any]:
        return {}

    def _output_limit_kwargs(self, limit: int) -> dict[str, Any]:
        """單次呼叫指定輸出上限；預設不傳（各供應商參數名稱不同），由子類別覆寫。"""
        return {}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             max_output_tokens: int | None = None):
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.65,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        # 預設不傳供應商不一定支援的額外參數；需要的供應商由子類別的 _extra_kwargs 提供。
        kwargs.update(self._extra_kwargs())
        if max_output_tokens:
            kwargs.update(self._output_limit_kwargs(max_output_tokens))
        try:
            return self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            try:
                status = int(code)
            except (TypeError, ValueError):
                status = 502
            if status == 429:
                message = f"{self.provider} API 已達速率或用量限制。"
            elif status in (401, 403):
                message = f"{self.provider} API 驗證失敗，請檢查 API Key 與權限。"
            elif self.provider == "ollama":
                message = "無法連線到 Ollama，請確認服務已啟動且模型已下載。"
            else:
                message = f"{self.provider} API 暫時無法使用，請稍後重試。"
            raise ModelAdapterError(message, status=status if status in (400, 401, 403, 404, 429, 503, 504) else 502) from exc


class OllamaAdapter(OpenAICompatibleAdapter):
    def __init__(self, model: str, **kwargs):
        super().__init__("ollama", model, **kwargs)


class GeminiAdapter(OpenAICompatibleAdapter):
    def __init__(self, model: str, **kwargs):
        super().__init__("gemini", model, **kwargs)


class OpenAIAdapter(OpenAICompatibleAdapter):
    def __init__(self, model: str, **kwargs):
        super().__init__("openai", model, **kwargs)


class GroqAdapter(OpenAICompatibleAdapter):
    """Groq 的 OpenAI-compatible 端點；金鑰由環境變數 GROQ_API_KEY 讀取。"""

    def __init__(self, model: str, **kwargs):
        super().__init__("groq", model, **kwargs)

    def _output_limit_kwargs(self, limit: int) -> dict[str, Any]:
        return {"max_completion_tokens": limit}

    def _extra_kwargs(self) -> dict[str, Any]:
        """降低 token 用量：gpt-oss 預設用低推理強度，並限制輸出上限。

        GROQ_REASONING_EFFORT：low（預設）／medium／high；設為空字串可停用。
        GROQ_MAX_COMPLETION_TOKENS：預設 1024；0 或空字串代表不限制。
        （推理 tokens 也計入上限，調得太低可能導致沒有可顯示的回答。）
        """
        extra: dict[str, Any] = {}
        effort = os.getenv("GROQ_REASONING_EFFORT", "low").strip()
        if effort and self.model.startswith("openai/gpt-oss"):
            # 用 extra_body 傳遞，不受 openai 套件版本是否已支援該欄位影響。
            extra["extra_body"] = {"reasoning_effort": effort}
        cap = os.getenv("GROQ_MAX_COMPLETION_TOKENS", "1024").strip()
        if cap.isdigit() and int(cap) > 0:
            extra["max_completion_tokens"] = int(cap)
        return extra
