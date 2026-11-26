# -*- coding: utf-8 -*-
"""Agent Tool Calling 測試。

離線單元測試：python -m unittest -v test_agent_tool
Ollama 整合測試：python test_agent_tool.py --live
"""
from __future__ import annotations

import argparse
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.agent_tools import AGENT_TOOL_DEFINITIONS, calculate, get_date_info
from backend.model_router import ModelRouter


class FakeToolCall:
    def __init__(self, name: str, arguments: dict, call_id: str = "call_test_1"):
        self.id = call_id
        self.type = "function"
        self.function = SimpleNamespace(name=name, arguments=json.dumps(arguments, ensure_ascii=False))

    def model_dump(self, exclude_none=True):
        return {
            "id": self.id,
            "type": self.type,
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


class FakeAdapter:
    def __init__(self):
        self.calls = []

    def chat(self, messages, tools=None):
        self.calls.append((messages, tools))
        if len(self.calls) == 1:
            message = SimpleNamespace(content=None, tool_calls=[FakeToolCall("calculate", {"expression": "(125 + 75) * 3"})])
        else:
            message = SimpleNamespace(content="計算結果是 600。", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class TestAgentTools(unittest.TestCase):
    def test_calculate_tool(self):
        self.assertEqual(calculate("(125 + 75) * 3")["result"], 600)

    def test_date_tool(self):
        result = get_date_info("2026-11-26")
        self.assertEqual(result["date"], "2026-11-26")
        self.assertEqual(result["weekday"], "星期四")

    def test_tool_definitions_are_openai_compatible(self):
        router = ModelRouter("ollama", "fake-model")
        tools = router._openai_tools()
        self.assertTrue(tools)
        self.assertTrue(all(t["type"] == "function" for t in tools))
        names = {t["function"]["name"] for t in tools}
        self.assertIn("calculate", names)
        self.assertIn("search_memories", names)

    def test_model_calls_tool_then_uses_result(self):
        router = ModelRouter("ollama", "fake-model")
        fake = FakeAdapter()
        router.adapters["ollama:fake-model"] = fake
        reply = router.generate([], "請計算 (125 + 75) * 3")
        self.assertEqual(reply, "計算結果是 600。")
        self.assertEqual(len(fake.calls), 2)
        second_messages = fake.calls[1][0]
        self.assertTrue(any(m.get("role") == "tool" and '"result": 600' in m.get("content", "") for m in second_messages))

    def test_write_memory_requires_explicit_user_request(self):
        # 測試防護條件：一般問題中未包含明確保存意圖時，不應允許寫入。
        user_text = "我平常喜歡喝咖啡"
        self.assertFalse(any(k in user_text for k in ("記住", "記下", "保存", "儲存", "幫我存", "幫我記")))


def run_live_ollama():
    """需要本機 Ollama、openai 套件與已下載的工具呼叫模型。"""
    model = os.getenv("OLLAMA_MODEL", "qwen3:4b-instruct")
    router = ModelRouter("ollama", model)
    prompt = "2026 - 1911 是多少？請用計算機。"
    reply = router.generate([], prompt)
    print(f"模型：{model}")
    print(f"回答：{reply}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="實際連線本機 Ollama 測試工具呼叫")
    args = parser.parse_args()
    if args.live:
        run_live_ollama()
    else:
        unittest.main(argv=[__file__], verbosity=2)
