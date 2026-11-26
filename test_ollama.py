
import json
import time
import requests

# Ollama API 設定
OLLAMA_URL = "http://localhost:11434"
MODEL_NAME = "qwen3:4b-instruct"
TIMEOUT = 120


def test_connection():
    """測試 Ollama API 是否正常運作"""
    print("\n[1] 測試 Ollama API 連線")

    try:
        response = requests.get(
            f"{OLLAMA_URL}/api/version",
            timeout=5
        )
        response.raise_for_status()

        version = response.json().get("version", "Unknown")
        print(f"成功連線！Ollama 版本：{version}")
        return True

    except requests.RequestException as e:
        print(f"連線失敗：{e}")
        return False


def test_models():
    """取得本機已安裝的模型"""
    print("\n[2] 檢查本機模型")

    try:
        response = requests.get(
            f"{OLLAMA_URL}/api/tags",
            timeout=10
        )
        response.raise_for_status()

        models = response.json().get("models", [])

        if not models:
            print("目前沒有已下載的模型")
            return False

        for model in models:
            print(
                f"- {model.get('name')} "
                f"({model.get('size', 0) / 1024**3:.2f} GB)"
            )

        available = any(
            m.get("name") == MODEL_NAME
            or m.get("name", "").startswith(MODEL_NAME + ":")
            for m in models
        )

        if available:
            print(f"找到模型：{MODEL_NAME}")
        else:
            print(f"找不到模型：{MODEL_NAME}")

        return available

    except requests.RequestException as e:
        print(f"取得模型清單失敗：{e}")
        return False


def test_generate():
    """測試模型生成回答"""
    print("\n[3] 測試模型生成")

    payload = {
        "model": MODEL_NAME,
        "prompt": (
            "/no_think\n"
            "請用繁體中文回答："
            "請簡單介紹你自己，並只用兩句話回答。"
        ),
        "stream": False,
        "think": False,
        "options": {
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "num_predict": 256
        }
    }

    try:
        start_time = time.perf_counter()

        response = requests.post(
            f"{OLLAMA_URL}/api/generate",
            json=payload,
            timeout=TIMEOUT
        )

        elapsed = time.perf_counter() - start_time
        response.raise_for_status()

        result = response.json()

        print("模型生成成功！")
        print(f"模型：{result.get('model')}")
        print(f"耗時：{elapsed:.2f} 秒")
        print("\n模型回答：")
        print(result.get("response", ""))

        # 顯示 Ollama 提供的效能資訊
        if result.get("eval_count"):
            print("\n效能資訊：")
            print(f"生成 Token 數：{result['eval_count']}")

            duration = result.get("eval_duration", 0)
            if duration:
                speed = result["eval_count"] / (duration / 1e9)
                print(f"生成速度：{speed:.2f} tokens/s")

        return True

    except requests.Timeout:
        print(f"模型生成逾時（超過 {TIMEOUT} 秒）")
        return False

    except requests.RequestException as e:
        print(f"模型生成失敗：{e}")
        return False


def main():
    print("=" * 45)
    print("       Ollama API 測試程式")
    print("=" * 45)

    if not test_connection():
        print("\n測試中止：請先啟動 Ollama。")
        return

    if not test_models():
        print(f"\n測試中止：請先下載 {MODEL_NAME}")
        print(f"執行：ollama pull {MODEL_NAME}")
        return

    success = test_generate()

    print("\n" + "=" * 45)
    print("測試結果：", "PASS" if success else "FAIL")
    print("=" * 45)


if __name__ == "__main__":
    main()
