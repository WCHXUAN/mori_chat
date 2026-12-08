from __future__ import annotations
import os
import json
from typing import Any
from .base import BaseModelAdapter, ModelAdapterError


class OpenAICompatibleAdapter(BaseModelAdapter):
    """透過 OpenAI Python SDK 呼叫 OpenAI-compatible Chat Completions API。

    provider 可為內建供應商或自訂 OpenAI-compatible endpoint；
    請求與 Tool Calling 流程共用同一實作。
    """
    DEFAULTS = {
        "ollama": {"base_url": "http://127.0.0.1:11434/v1", "api_key": "ollama"},
        "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "api_key_env": "GEMINI_API_KEY"},
        "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"},
        "groq": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"},
        "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY"},
        "compatible": {"base_url": None, "api_key_env": "LLM_API_KEY"},
    }

    def __init__(self, provider: str, model: str, *, base_url: str | None = None,
                 api_key: str | None = None, timeout: float = 120.0, max_retries: int | None = None, client=None):
        if provider not in self.DEFAULTS:
            raise ValueError(f"不支援的模型供應商：{provider}")
        config = self.DEFAULTS[provider]
        key = api_key or (os.getenv(config.get("api_key_env", ""), "") if config.get("api_key_env") else config["api_key"])
        if not key and client is None:
            env_name = config.get("api_key_env", "API Key")
            raise ModelAdapterError(f"找不到 {env_name}，請先設定環境變數。", status=503)
        self.provider = provider
        endpoint = base_url or os.getenv("LLM_BASE_URL" if provider == "compatible" else f"{provider.upper()}_BASE_URL") or config["base_url"]
        if not endpoint and client is None:
            raise ModelAdapterError("請設定 LLM_BASE_URL。", status=503)
        if client is not None:
            self.client = client
            super().__init__(model)
            return
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ModelAdapterError("尚未安裝 openai，請執行 pip install -r requirements.txt。", status=503) from exc
        options = {} if max_retries is None else {"max_retries": max_retries}
        self.client = OpenAI(base_url=endpoint, api_key=key, timeout=timeout, **options)
        super().__init__(model)

    def _extra_kwargs(self) -> dict[str, Any]:
        return {}

    def _output_limit_kwargs(self, limit: int) -> dict[str, Any]:
        """各供應商的 Chat Completions 輸出上限參數。"""
        return {"max_tokens": limit} if self.provider not in ("openai", "groq") else {"max_completion_tokens": limit}

    def structured_response_format(self, response_format: dict[str, Any]) -> dict[str, Any] | None:
        """預設只對已知支援 schema 的供應商送 native schema；其他由 prompt + Pydantic 驗證。
        可在伺服器端依模型能力設定 <PROVIDER>_STRUCTURED_OUTPUT。
        """
        prefix = "LLM" if self.provider == "compatible" else self.provider.upper()
        mode = os.getenv(f"{prefix}_STRUCTURED_OUTPUT", "auto").strip().lower()
        if mode == "auto":
            mode = "schema" if self.provider in ("groq", "openai", "openrouter") else "prompt"
        if mode == "schema":
            return response_format
        if mode == "json_object":
            return {"type": "json_object"}
        if mode == "prompt":
            return None
        raise ValueError(f"不支援的 structured output 模式：{mode}")

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             max_output_tokens: int | None = None, *, response_format: dict[str, Any] | None = None,
             temperature: float | None = None, extra_body: dict[str, Any] | None = None):
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.65 if temperature is None else temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        # 預設不傳供應商不一定支援的額外參數；需要的供應商由子類別的 _extra_kwargs 提供。
        kwargs.update(self._extra_kwargs())
        if max_output_tokens:
            kwargs.update(self._output_limit_kwargs(max_output_tokens))
        if response_format is not None:
            native_format = self.structured_response_format(response_format)
            if native_format is not None:
                kwargs["response_format"] = native_format
            # 不重複將 schema 放入 native schema 與 prompt。無 native schema 時才補上文字指令。
            if native_format is None or native_format.get("type") != "json_schema":
                schema = response_format.get("json_schema", {}).get("schema")
                instruction = "只輸出 JSON 物件。"
                if schema is not None:
                    instruction += "符合以下 JSON Schema：" + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
                copied = [dict(message) for message in messages]
                if copied and copied[0].get("role") == "system" and isinstance(copied[0].get("content"), str):
                    copied[0]["content"] += "\n" + instruction
                else:
                    copied.insert(0, {"role": "system", "content": instruction})
                kwargs["messages"] = copied
        if extra_body:
            kwargs["extra_body"] = {**kwargs.get("extra_body", {}), **extra_body}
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


class OpenRouterAdapter(OpenAICompatibleAdapter):
    def __init__(self, model: str, **kwargs):
        super().__init__("openrouter", model, **kwargs)
