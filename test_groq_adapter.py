# -*- coding: utf-8 -*-
"""Groq Adapter 離線單元測試（不需 API Key、不需安裝 openai 套件）。

    python -m unittest -v test_groq_adapter
實際連線測試：python test_model_tools.py --provider groq
"""
from __future__ import annotations

import os
import sys
import types
import unittest
from unittest.mock import patch

from backend.models import GroqAdapter, ModelAdapterError, OpenAICompatibleAdapter
from backend.model_router import GeminiChatError, ModelRouter


def fake_openai_module(store):
    mod = types.ModuleType("openai")

    class OpenAI:
        def __init__(self, **kwargs):
            store.update(kwargs)
    mod.OpenAI = OpenAI
    return mod


class TestGroqAdapter(unittest.TestCase):
    def test_uses_groq_endpoint_and_key(self):
        seen = {}
        with patch.dict(sys.modules, {"openai": fake_openai_module(seen)}), \
                patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test"}):
            adapter = GroqAdapter("openai/gpt-oss-20b")
        self.assertIsInstance(adapter, OpenAICompatibleAdapter)
        self.assertEqual(adapter.provider, "groq")
        self.assertEqual(adapter.model, "openai/gpt-oss-20b")
        self.assertEqual(seen["base_url"], "https://api.groq.com/openai/v1")
        self.assertEqual(seen["api_key"], "gsk_test")

    def test_missing_key_raises_without_leaking(self):
        env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY"}
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ModelAdapterError) as ctx:
                GroqAdapter("openai/gpt-oss-20b")
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("GROQ_API_KEY", str(ctx.exception))

    def test_chat_sends_tools_with_auto_choice(self):
        seen = {}
        with patch.dict(sys.modules, {"openai": fake_openai_module(seen)}):
            adapter = GroqAdapter("m", api_key="k")
        sent = {}
        adapter.client = types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(create=lambda **kw: sent.update(kw) or "resp")))
        tools = [{"type": "function", "function": {"name": "calculate"}}]
        self.assertEqual(adapter.chat([{"role": "user", "content": "hi"}], tools=tools), "resp")
        self.assertEqual(sent["tools"], tools)
        self.assertEqual(sent["tool_choice"], "auto")
        self.assertEqual(sent["model"], "m")


class TestRouterGroq(unittest.TestCase):
    def test_provider_registered_with_default_model(self):
        self.assertIn("groq", ModelRouter.PROVIDERS)
        router = ModelRouter("groq")
        self.assertEqual(router.provider, "groq")
        self.assertEqual(router.model, os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"))

    def test_status_and_models_report_groq(self):
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        self.assertIn("groq_key_configured", router.status())
        self.assertEqual(router.available_models()["groq"], ["openai/gpt-oss-20b"])

    def test_router_builds_groq_adapter(self):
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test"}):
            adapter = router._adapter("groq", "openai/gpt-oss-20b")
        self.assertIsInstance(adapter, GroqAdapter)

    def test_generate_without_key_is_clean_error_and_no_gemini_fallback(self):
        env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY"}
        router = ModelRouter("groq", "openai/gpt-oss-20b")
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, env, clear=True):
            with self.assertRaises(GeminiChatError) as ctx:
                router.generate([], "你好")
        self.assertEqual(ctx.exception.status, 503)

    def test_unknown_provider_still_rejected(self):
        with self.assertRaises(ValueError):
            ModelRouter("mock").configure("nope")


class TestTokenSaving(unittest.TestCase):
    def _adapter(self, model="openai/gpt-oss-20b", env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GROQ_")} | (env or {})
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}), \
                patch.dict(os.environ, env, clear=True):
            adapter = GroqAdapter(model, api_key="k")
            return adapter, adapter._extra_kwargs()

    def test_gpt_oss_defaults_to_low_reasoning_and_output_cap(self):
        _, extra = self._adapter()
        self.assertEqual(extra["extra_body"], {"reasoning_effort": "low"})
        self.assertEqual(extra["max_completion_tokens"], 1024)

    def test_non_reasoning_model_gets_no_reasoning_effort(self):
        _, extra = self._adapter("llama-3.3-70b-versatile")
        self.assertNotIn("extra_body", extra)
        self.assertEqual(extra["max_completion_tokens"], 1024)

    def test_env_overrides_and_disables(self):
        _, extra = self._adapter(env={"GROQ_REASONING_EFFORT": "medium", "GROQ_MAX_COMPLETION_TOKENS": "256"})
        self.assertEqual(extra, {"extra_body": {"reasoning_effort": "medium"}, "max_completion_tokens": 256})
        _, extra = self._adapter(env={"GROQ_REASONING_EFFORT": "", "GROQ_MAX_COMPLETION_TOKENS": "0"})
        self.assertEqual(extra, {})

    def test_extra_kwargs_reach_the_request(self):
        adapter, _ = self._adapter()
        sent = {}
        adapter.client = types.SimpleNamespace(chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(create=lambda **kw: sent.update(kw) or "ok")))
        with patch.dict(os.environ, {"GROQ_REASONING_EFFORT": "low"}):
            adapter.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(sent["extra_body"], {"reasoning_effort": "low"})
        self.assertIn("max_completion_tokens", sent)

    def test_other_providers_send_no_extra_params(self):
        from backend.models import OllamaAdapter
        with patch.dict(sys.modules, {"openai": fake_openai_module({})}):
            self.assertEqual(OllamaAdapter("m")._extra_kwargs(), {})

    def test_history_is_trimmed(self):
        history = [{"role": "user" if i % 2 == 0 else "assistant", "text": f"{i}" + "字" * 3000} for i in range(20)]
        msgs = ModelRouter._messages(history, "新問題")
        self.assertEqual(len(msgs), 1 + ModelRouter.HISTORY_MESSAGES + 1)
        self.assertTrue(all(len(m["content"]) <= ModelRouter.HISTORY_MAX_CHARS for m in msgs[1:-1]))
        self.assertTrue(msgs[1]["content"].startswith("14"))  # 保留最近 6 則

    def test_system_prompt_has_real_newlines_only(self):
        content = ModelRouter._messages([], "hi")[0]["content"]
        self.assertNotIn(chr(92), content)

    def test_today_tool_removed_from_model_tools_but_still_executable(self):
        from backend.agent_tools import AGENT_TOOL_DEFINITIONS, execute_agent_tool, get_date_info
        names = [t["name"] for t in AGENT_TOOL_DEFINITIONS]
        self.assertNotIn("today", names)
        self.assertIn("get_date_info", names)
        self.assertIn("today", execute_agent_tool(":memory:", "", "today", {}))
        self.assertRegex(get_date_info("2026-11-26")["now"], r"^\d\d:\d\d$")

    def test_tool_definitions_stay_compact(self):
        import json
        from backend.agent_tools import AGENT_TOOL_DEFINITIONS
        size = len(json.dumps(AGENT_TOOL_DEFINITIONS, ensure_ascii=False, separators=(",", ":")))
        self.assertLess(size, 1900)  # 原本約 2,290 字元

    def test_length_truncation_gives_clear_error(self):
        router = ModelRouter("ollama", "fake")

        class Truncated:
            def chat(self, messages, tools=None):
                msg = types.SimpleNamespace(content="", tool_calls=None)
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="length")])
        router.adapters["ollama:fake"] = Truncated()
        with self.assertRaises(GeminiChatError) as ctx:
            router.generate([], "hi")
        self.assertIn("截斷", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
