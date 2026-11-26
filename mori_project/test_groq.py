import os
import time
from groq import Groq

client = Groq(
    api_key=os.getenv("GROQ_API_KEY")
)

text = input("請輸入聊天內容：")

start = time.perf_counter()

response = client.chat.completions.create(
    model="openai/gpt-oss-20b",
    messages=[
        {
            "role": "system",
            "content": "你是 Mori，請使用自然的繁體中文與使用者聊天。"
        },
        {
            "role": "user",
            "content": text
        }
    ],
    reasoning_effort="low"
)

end = time.perf_counter()

print("\nMori：", response.choices[0].message.content)
print(f"\n回覆耗時：{end - start:.2f} 秒")
