# -*- coding: utf-8 -*-
"""確認「真實模型」會呼叫工具的簡單測試。

與 test_agent_tool.py 不同：那份用假模型驗證流程；這份連到真實模型，
並記錄工具是否真的被呼叫、參數是否合理、最後回答是否用了工具結果。

用法：
    python test_model_tools.py                          # 預設 Ollama qwen3:4b-instruct
    python test_model_tools.py --provider gemini --model gemini-3.8-flash
    python test_model_tools.py --provider openai --model gpt-4.1-mini
    python test_model_tools.py --provider groq                 # 預設 openai/gpt-oss-20b
    python test_model_tools.py --selftest               # 不連模型，只驗證本測試程式本身

結束代碼：全部通過為 0，否則為 1（模型連不上為 2）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import backend.model_router as model_router
from backend.model_router import GeminiChatError, ModelRouter

# (名稱, 提示詞, 預期呼叫的工具, 預期回答含有的文字；工具為 None 代表不該呼叫任何工具)
CASES = [
    ("計算機", "請使用計算機工具計算 (125 + 75) * 3，只告訴我結果。", "calculate", "600"),
    ("日期查詢", "請用工具查 2026-11-26 是星期幾。", "get_date_info", "四"),
    ("不需工具", "你好，簡單打個招呼就好。", None, None),
]


def _num(obj, *names):
    """安全取得巢狀屬性（供應商不一定回傳 details 欄位）。"""
    for name in names:
        obj = getattr(obj, name, None)
        if obj is None:
            return 0
    return obj if isinstance(obj, int) else 0


def run_case(router: ModelRouter, prompt: str):
    """執行一題，回傳 (回答, 工具呼叫紀錄, token 用量)。"""
    calls: list[dict] = []
    usage = {"requests": 0, "prompt": 0, "cached": 0, "completion": 0, "reasoning": 0}
    adapter = router._adapter(router.provider, router.model)
    real_chat = adapter.chat

    def counting_chat(messages, tools=None):
        response = real_chat(messages, tools=tools)
        u = getattr(response, "usage", None)
        usage["requests"] += 1
        if u is not None:
            usage["prompt"] += _num(u, "prompt_tokens")
            usage["cached"] += _num(u, "prompt_tokens_details", "cached_tokens")
            usage["completion"] += _num(u, "completion_tokens")
            usage["reasoning"] += _num(u, "completion_tokens_details", "reasoning_tokens")
        return response

    real = model_router.execute_agent_tool

    def spy(db_path, user_id, name, arguments):
        result = real(db_path, user_id, name, arguments)
        calls.append({"name": name, "arguments": arguments, "result": result})
        return result

    with patch.object(model_router, "execute_agent_tool", spy), \
            patch.object(adapter, "chat", counting_chat):
        reply = router.generate([], prompt)
    return reply, calls, usage


def check(expected_tool, expected_text, reply, calls) -> list[str]:
    problems = []
    names = [c["name"] for c in calls]
    if expected_tool is None:
        if calls:
            problems.append(f"不需要工具卻呼叫了：{names}")
        return problems
    if expected_tool not in names:
        problems.append(f"沒有呼叫 {expected_tool}（實際：{names or '無'}）")
        return problems
    call = next(c for c in calls if c["name"] == expected_tool)
    if isinstance(call["result"], dict) and call["result"].get("status") == "error":
        problems.append(f"工具執行失敗：{call['result'].get('message')}")
    if expected_text and expected_text not in reply:
        problems.append(f"回答未包含工具結果「{expected_text}」：{reply[:80]!r}")
    return problems


def run_live(provider: str, model: str | None) -> int:
    router = ModelRouter(provider, model)
    print(f"供應商：{router.provider}　模型：{router.model}\n")
    failed = 0
    total = {"requests": 0, "prompt": 0, "cached": 0, "completion": 0, "reasoning": 0}
    for name, prompt, tool, text in CASES:
        start = time.perf_counter()
        try:
            reply, calls, usage = run_case(router, prompt)
        except GeminiChatError as exc:
            print(f"無法取得模型回覆：{exc}")
            return 2
        problems = check(tool, text, reply, calls)
        used = ", ".join(f"{c['name']}({json.dumps(c['arguments'], ensure_ascii=False)})" for c in calls) or "無"
        print(f"[{'PASS' if not problems else 'FAIL'}] {name}  ({time.perf_counter() - start:.1f}s)")
        print(f"       呼叫工具：{used}")
        print(f"       回答：{reply[:100]!r}")
        print(f"       用量：{_fmt_usage(usage)}")
        for k in total:
            total[k] += usage[k]
        for p in problems:
            print(f"       ✗ {p}")
        failed += bool(problems)
    print(f"\n總用量：{_fmt_usage(total)}")
    print(f"{len(CASES) - failed}/{len(CASES)} 通過")
    if failed:
        print("提示：若 FAIL 在「沒有呼叫工具」，通常是模型本身不支援 Tool Calling，請換支援的模型。")
    return 1 if failed else 0


def _fmt_usage(u: dict) -> str:
    if not u["requests"] or not (u["prompt"] or u["completion"]):
        return f"{u['requests']} 次請求（供應商未回傳 usage）"
    return (f"{u['requests']} 次請求｜輸入 {u['prompt']}（快取 {u['cached']}）"
            f"｜輸出 {u['completion']}（推理 {u['reasoning']}）｜合計 {u['prompt'] + u['completion']}")


# ---- selftest：用腳本化的假模型驗證本程式的判斷邏輯，不連網 ----
class _Call:
    def __init__(self, name, args):
        self.id, self.type = f"c_{name}", "function"
        self.function = SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False))

    def model_dump(self, exclude_none=True):
        return {"id": self.id, "type": self.type,
                "function": {"name": self.function.name, "arguments": self.function.arguments}}


class _Scripted:
    """第一輪依提示呼叫工具（lazy=True 時直接亂答），第二輪引用工具結果回答。"""
    def __init__(self, lazy=False):
        self.lazy = lazy

    def chat(self, messages, tools=None):
        def resp(content=None, tool_calls=None):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])
        last_tool = next((m for m in reversed(messages) if m.get("role") == "tool"), None)
        if last_tool:
            return resp(f"結果：{last_tool['content']}")
        user = messages[-1]["content"]
        if self.lazy or "你好" in user:
            return resp("你好！")
        if "計算機" in user:
            return resp(tool_calls=[_Call("calculate", {"expression": "(125 + 75) * 3"})])
        return resp(tool_calls=[_Call("get_date_info", {"date": "2026-11-26"})])


def selftest() -> int:
    ok = True
    for lazy, want_pass in ((False, True), (True, False)):
        router = ModelRouter("ollama", "fake")
        router.adapters["ollama:fake"] = _Scripted(lazy)
        results = []
        for name, prompt, tool, text in CASES:
            reply, calls, _ = run_case(router, prompt)
            results.append(not check(tool, text, reply, calls))
        passed = all(results) if want_pass else (not results[0] and not results[1] and results[2])
        print(f"selftest {'正常模型' if not lazy else '不呼叫工具的模型'}：{'OK' if passed else 'NG'}  {results}")
        ok &= passed
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="確認模型會呼叫 Mori 工具")
    ap.add_argument("--provider", default="ollama", choices=("ollama", "gemini", "openai", "groq"))
    ap.add_argument("--model", default=None, help="模型名稱，預設依供應商環境變數或內建值")
    ap.add_argument("--selftest", action="store_true", help="不連模型，驗證本測試程式")
    args = ap.parse_args()
    sys.exit(selftest() if args.selftest else run_live(args.provider, args.model))
