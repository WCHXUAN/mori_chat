"""手動檢查 gemini 模型，測試收集時不呼叫外部服務。"""

if __name__ == "__main__":
    from scripts.model_smoke import run

    run("gemini")
