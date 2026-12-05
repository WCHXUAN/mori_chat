from datetime import date
import json

from backend.diary.generator import DiaryGenerator
from backend.diary.models import DiaryContext
from backend.model_router import ModelRouter


def build_context() -> DiaryContext:
    return DiaryContext(
        day=date(2026, 12, 4),

        memories=[
            {
                "id": "MEM_001",
                "subject_id": "使用者",
                "relation": "完成事項",
                "value": "完成專題後端的記憶擷取模組",
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-12-04",
            },
            {
                "id": "MEM_002",
                "subject_id": "使用者",
                "relation": "遇到的問題",
                "value": "記憶擷取狀態未更新，導致重複擷取",
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-12-04",
            },
            {
                "id": "MEM_003",
                "subject_id": "使用者",
                "relation": "計畫",
                "value": "明天測試新版日記生成模組",
                "modality": "計畫",
                "status": "current",
                "valid_from": "2026-12-04",
            },
            {
                "id": "MEM_004",
                "subject_id": "使用者",
                "relation": "午餐",
                "value": "與組員一起吃咖哩飯",
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-12-04",
            },
        ],

        background=[
            {
                "id": "MEM_101",
                "subject_id": "Mori",
                "relation": "專題內容",
                "value": "具有長期記憶與日記功能的 AI 助手",
                "status": "current",
                "valid_from": "2026-11-20",
            },
            {
                "id": "MEM_102",
                "subject_id": "Mori",
                "relation": "後端資料庫",
                "value": "SQLite",
                "status": "current",
                "valid_from": "2026-11-20",
            },
            {
                "id": "MEM_103",
                "subject_id": "使用者",
                "relation": "喜歡的水果",
                "value": "芒果",
                "status": "current",
                "valid_from": "2026-10-01",
            },
        ],

        messages=[
            {
                "id": "MSG_001",
                "role": "user",
                "sent_at": "2026-12-04T09:30:00+08:00",
                "text": "今天早上終於把記憶擷取模組寫完了。",
            },
            {
                "id": "MSG_002",
                "role": "user",
                "sent_at": "2026-12-04T10:30:00+08:00",
                "text": (
                    "測試時發現擷取狀態沒有更新，"
                    "導致同一批訊息被重複擷取。"
                ),
            },
            {
                "id": "MSG_003",
                "role": "user",
                "sent_at": "2026-12-04T12:30:00+08:00",
                "text": "中午和組員一起去吃咖哩飯。",
            },
            {
                "id": "MSG_004",
                "role": "user",
                "sent_at": "2026-12-04T15:00:00+08:00",
                "text": (
                    "下午討論了日記的資料庫結構，"
                    "決定取消句子層級的來源關聯，"
                    "改成整篇日記與記憶建立多對多關聯。"
                ),
            },
            {
                "id": "MSG_005",
                "role": "user",
                "sent_at": "2026-12-04T16:00:00+08:00",
                "text": "下午有點熱，所以把外套脫掉了。",
            },
            {
                "id": "MSG_006",
                "role": "user",
                "sent_at": "2026-12-04T18:30:00+08:00",
                "text": (
                    "雖然今天遇到不少問題，"
                    "但看到專題逐漸完成，還是很有成就感。"
                ),
            },
            {
                "id": "MSG_007",
                "role": "user",
                "sent_at": "2026-12-04T21:00:00+08:00",
                "text": "明天再測試新版日記生成模組。",
            },
        ],
    )


def print_result(result, context: DiaryContext):
    memory_map = {
        memory["id"]: memory
        for memory in context.memories + context.background
    }

    print("\n" + "=" * 60)
    print("日記生成結果")
    print("=" * 60)

    print(f"日期：{context.day}")
    print(f"標題：{result.title}")
    print(f"Generator：{result.generator}")

    print("\n【日記正文】\n")
    print(result.content or "(空白)")

    print("\n【記憶關聯】\n")

    if not result.memory_ids:
        print("(無記憶關聯)")

    for memory_id in result.memory_ids:
        memory = memory_map[memory_id]

        print(
            f"{memory_id}: "
            f"{memory['subject_id']} / "
            f"{memory['relation']} / "
            f"{memory['value']}"
        )

    print("\n【原始記憶 ID】")
    print(json.dumps(
        result.memory_ids,
        ensure_ascii=False,
        indent=2,
    ))

    print("=" * 60)


def main():
    router = ModelRouter("groq")

    generator = DiaryGenerator(
        complete=router.complete,
    )

    context = build_context()

    result = generator.generate(context)

    print_result(result, context)

    # 基本格式及關聯驗證
    available_ids = {
        memory["id"]
        for memory in context.memories + context.background
    }

    assert isinstance(result.title, str)
    assert isinstance(result.content, str)
    assert isinstance(result.memory_ids, list)

    assert set(result.memory_ids) <= available_ids, (
        "存在無效的記憶 ID"
    )

    assert len(result.memory_ids) == len(set(result.memory_ids)), (
        "存在重複的記憶關聯"
    )

    print("\n基本驗證通過。")


if __name__ == "__main__":
    main()