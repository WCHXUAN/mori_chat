
import time
from backend.extraction import extract_facts

text = input("請輸入聊天內容：")

start = time.perf_counter()

result = extract_facts(text)

end = time.perf_counter()

print("\n===== AI 資訊擷取結果 =====\n")
print(result.model_dump_json(indent=2))
print(f"\n擷取耗時：{end - start:.2f} 秒")
