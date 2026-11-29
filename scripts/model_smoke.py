"""明確選擇供應商後才發送一則虛構的健康檢查訊息。"""
import argparse
from time import perf_counter

from backend.model_router import GeminiChatError, ModelRouter


def run(provider):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model")
    args = parser.parse_args()
    router = ModelRouter(provider, args.model)
    start = perf_counter()
    try:
        reply = router.complete("使用繁體中文簡短回答。", "這是一組虛構測試。請說你好。", max_output_tokens=256)
    except GeminiChatError as exc:
        raise SystemExit(str(exc)) from None
    print(f"{provider} / {router.model} ({perf_counter() - start:.2f}s)")
    print(reply)
