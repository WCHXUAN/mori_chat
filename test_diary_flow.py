from __future__ import annotations

import argparse
import json
import tempfile

from datetime import date
from pathlib import Path
from unittest.mock import patch
from contextlib import nullcontext

from backend.database import (
    init_db,
    get_connection,
    db_store_memory,
    db_list_memories,
)

from backend.model_router import ModelRouter

from backend.memory.pipeline import make_search_record

from backend.diary import (
    DiaryRepository,
    DiaryGenerator,
    DiaryEditor,
    DiaryService,
    DiaryContext,
)

from backend.diary.prompts import EDIT_SYSTEM_PROMPT


USER_ID = "TEST_USER"
SESSION_ID = "TEST_SESSION"

DAY = date(2026, 12, 4)
NOW = "2026-12-04T20:00:00+08:00"


# ==================================================
# 固定測試資料
# ==================================================

MESSAGES = [
    {
        "id": "MSG_001",
        "role": "user",
        "text": "今天早上完成了記憶擷取模組。",
        "sent_at": "2026-12-04T09:00:00+08:00",
    },
    {
        "id": "MSG_002",
        "role": "user",
        "text": "中午和組員一起吃咖哩飯。",
        "sent_at": "2026-12-04T12:00:00+08:00",
    },
    {
        "id": "MSG_003",
        "role": "user",
        "text": "下午參加了專題會議。",
        "sent_at": "2026-12-04T15:00:00+08:00",
    },
    {
        "id": "MSG_004",
        "role": "user",
        "text": "傍晚搭公車回家。",
        "sent_at": "2026-12-04T18:00:00+08:00",
    },
    {
        "id": "MSG_005",
        "role": "user",
        "text": "看到專題逐漸完成，覺得很有成就感。",
        "sent_at": "2026-12-04T20:00:00+08:00",
    },
]


def make_memory(
    index: int,
    relation: str,
    value: str,
) -> dict:

    return {
        "id": f"MEM_{index:03d}",
        "logical_id": f"LOG_{index:03d}",
        "event_id": f"EVT_{index:03d}",

        "topic_id": "專題與生活",
        "subject_id": "使用者",
        "relation": relation,
        "value": value,

        "modality": "已確定",
        "temporal_scope": "未知",

        "status": "current",
        "version": 1,

        "valid_from": DAY.isoformat(),
        "valid_to": None,
        "recorded_at": NOW,
    }


MEMORIES = [
    make_memory(
        1,
        "完成事項",
        "完成記憶擷取模組",
    ),
    make_memory(
        2,
        "午餐",
        "與組員一起吃咖哩飯",
    ),
    make_memory(
        3,
        "參與活動",
        "參加專題會議",
    ),
    make_memory(
        4,
        "交通方式",
        "搭公車回家",
    ),
]


NEW_CONTENT = (
    "今天早上順利完成了記憶擷取模組。\n\n"
    "中午和組員一起吃牛肉麵。"
    "下午在家完成了日記資料庫重構，"
    "之後買了豆花\n\n"
    "看到專題逐漸完成，覺得很有成就感。"
    "希望下禮拜演算法考試能及格。"
)


# ==================================================
# 初始化資料庫
# ==================================================

def seed_database(db_path: str) -> None:

    init_db(db_path)

    with get_connection(db_path) as conn:

        conn.execute(
            """
            INSERT INTO users (
                id,
                email,
                display_name,
                password_hash,
                created_at,
                is_active
            )
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (
                USER_ID,
                "diary-test@example.com",
                "Diary Test",
                "test-password-hash",
                NOW,
            ),
        )

        conn.execute(
            """
            INSERT INTO conversations (
                id,
                user_id,
                started_at
            )
            VALUES (?, ?, ?)
            """,
            (
                SESSION_ID,
                USER_ID,
                NOW,
            ),
        )

        conn.executemany(
            """
            INSERT INTO messages (
                id,
                user_id,
                session_id,
                role,
                text,
                sent_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    message["id"],
                    USER_ID,
                    SESSION_ID,
                    message["role"],
                    message["text"],
                    message["sent_at"],
                )
                for message in MESSAGES
            ],
        )

    for memory, message in zip(MEMORIES, MESSAGES):

        db_store_memory(
            db_path,
            USER_ID,
            memory,
            make_search_record(memory),
            sources=[
                {
                    "message_id": message["id"],
                    "quote": message["text"],
                }
            ],
        )


# ==================================================
# Mock LLM
# ==================================================

def mock_complete(
    system: str,
    user: str,
    **kwargs,
) -> str:

    if system == EDIT_SYSTEM_PROMPT:

        return json.dumps(
            {
                "operations": [
                    {
                        "action": "update",
                        "memory_id": "MEM_002",
                        "reason": "午餐內容有誤",
                        "changes": {
                            "value": "與組員一起吃牛肉麵",
                        },
                    },
                    {
                        "action": "unlink",
                        "memory_id": "MEM_004",
                        "reason": "新版日記省略交通方式",
                    },
                    {
                        "action": "add",
                        "reason": "新增完成資料庫重構的事實",
                        "memory": {
                            "topic_id": "專題與生活",
                            "subject_id": "使用者",
                            "relation": "完成事項",
                            "value": "完成日記資料庫重構",
                            "modality": "已確定",
                            "temporal_scope": "未知",
                            "valid_from": DAY.isoformat(),
                        },
                    },
                ],
            },
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "title": "專題開發紀錄",
            "content": (
                "今天早上完成了記憶擷取模組。\n\n"
                "中午和組員一起吃咖哩飯，"
                "下午參加了專題會議，"
                "傍晚搭公車回家。\n\n"
                "看到專題逐漸完成，覺得很有成就感。"
            ),
            "memory_refs": [
                "M1",
                "M2",
                "M3",
                "M4",
            ],
        },
        ensure_ascii=False,
    )


# ==================================================
# 輸出工具
# ==================================================

def heading(text: str) -> None:

    print("\n" + "=" * 70)
    print(text)
    print("=" * 70)


def print_json(data) -> None:

    print(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )


def get_memory_rows(db_path: str) -> list[dict]:

    with get_connection(db_path) as conn:

        rows = conn.execute(
            """
            SELECT *
            FROM memories
            WHERE user_id = ?
            ORDER BY logical_id, version
            """,
            (USER_ID,),
        ).fetchall()

        return [dict(row) for row in rows]


def print_memories(db_path: str) -> None:

    for memory in get_memory_rows(db_path):

        print(
            f"[{memory['status']}] "
            f"{memory['id']} "
            f"(v{memory['version']})"
        )

        print(
            f"  {memory['subject_id']} / "
            f"{memory['relation']} / "
            f"{memory['value']}"
        )

        print(
            f"  logical_id: {memory['logical_id']}"
        )


def print_diary(
    diary: dict,
    db_path: str,
) -> None:

    print(f"ID: {diary['diary_id']}")
    print(f"日期: {diary['entry_date']}")
    print(f"標題: {diary['title']}")
    print(f"版本: {diary['revision']}")
    print(f"Generator: {diary['generator']}")

    print("\n【日記正文】\n")
    print(diary["content"])

    print("\n【記憶關聯】\n")

    memory_map = {
        memory["id"]: memory
        for memory in get_memory_rows(db_path)
    }

    if not diary["memory_ids"]:
        print("(無)")

    for memory_id in diary["memory_ids"]:

        memory = memory_map[memory_id]

        print(
            f"{memory_id}: "
            f"{memory['relation']} / "
            f"{memory['value']}"
        )


def print_history(
    db_path: str,
    diary_id: str,
) -> None:

    with get_connection(db_path) as conn:

        rows = conn.execute(
            """
            SELECT *
            FROM diary_history
            WHERE user_id = ?
              AND diary_id = ?
            ORDER BY revision
            """,
            (USER_ID, diary_id),
        ).fetchall()

    for row in rows:

        print(f"\n版本 {row['revision']}")
        print(row["content"])
        print(f"記憶關聯: {row['memory_ids']}")


def print_diary_sources(db_path: str) -> None:

    with get_connection(db_path) as conn:

        rows = conn.execute(
            """
            SELECT *
            FROM memory_diary_sources
            WHERE user_id = ?
            ORDER BY diary_revision, memory_id
            """,
            (USER_ID,),
        ).fetchall()

    print_json([dict(row) for row in rows])


# ==================================================
# 驗證資料庫狀態
# ==================================================

def verify_database(
    db_path: str,
    original: dict,
    edited: dict,
    *,
    mock: bool,
) -> None:

    assert edited["diary_id"] == original["diary_id"]

    assert edited["revision"] == (
        original["revision"] + 1
    )

    assert edited["content"] == NEW_CONTENT
    assert edited["generator"] == "manual"

    memory_ids = edited["memory_ids"]

    assert len(memory_ids) == len(set(memory_ids))

    memories = get_memory_rows(db_path)

    memory_map = {
        memory["id"]: memory
        for memory in memories
    }

    # 日記不能關聯不存在或已失效的記憶。
    for memory_id in memory_ids:

        assert memory_id in memory_map

        assert (
            memory_map[memory_id]["status"]
            != "corrected"
        )

    # 確認歷史版本正確保存。
    with get_connection(db_path) as conn:

        history = conn.execute(
            """
            SELECT *
            FROM diary_history
            WHERE user_id = ?
              AND diary_id = ?
              AND revision = ?
            """,
            (
                USER_ID,
                original["diary_id"],
                original["revision"],
            ),
        ).fetchone()

        assert history is not None

        assert history["content"] == original["content"]

        assert set(
            json.loads(history["memory_ids"])
        ) == set(original["memory_ids"])

        violations = conn.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        assert not violations, [
            dict(row) for row in violations
        ]

    # 只有 Mock 模式才強制驗證特定語意操作。
    if mock:

        # 未修改的記憶。
        assert memory_map["MEM_001"]["status"] == "current"
        assert "MEM_001" in memory_ids

        # 修正的舊記憶。
        assert memory_map["MEM_002"]["status"] == "corrected"
        assert "MEM_002" not in memory_ids

        # 解除關聯的記憶仍然有效。
        assert memory_map["MEM_004"]["status"] == "current"
        assert "MEM_004" not in memory_ids

        corrected = [
            memory
            for memory in memories
            if (
                memory["logical_id"] == "LOG_002"
                and memory["version"] == 2
            )
        ]

        assert len(corrected) == 1

        assert corrected[0]["status"] == "current"

        assert (
            corrected[0]["value"]
            == "與組員一起吃牛肉麵"
        )

        assert corrected[0]["id"] in memory_ids

        added = [
            memory
            for memory in memories
            if memory["value"] == "完成日記資料庫重構"
        ]

        assert len(added) == 1
        assert added[0]["id"] in memory_ids

        assert len(memories) == 6

        # 新增及修正的記憶均須具有日記來源。
        with get_connection(db_path) as conn:

            sources = conn.execute(
                """
                SELECT memory_id
                FROM memory_diary_sources
                WHERE user_id = ?
                  AND diary_id = ?
                  AND diary_revision = ?
                """,
                (
                    USER_ID,
                    edited["diary_id"],
                    edited["revision"],
                ),
            ).fetchall()

        assert {row["memory_id"] for row in sources} == {
            corrected[0]["id"],
            added[0]["id"],
        }

    print("\n所有資料庫一致性檢查通過。")


# ==================================================
# 整合測試
# ==================================================

def run_test(
    db_path: str,
    complete,
    *,
    mock: bool,
) -> None:

    seed_database(db_path)

    repository = DiaryRepository(db_path)

    generator = DiaryGenerator(
        complete=complete,
    )

    editor = DiaryEditor(
        complete=complete,
    )

    service = DiaryService(
        repository=repository,
        generator=generator,
        editor=editor,
    )

    heading("1. 初始記憶")

    print_memories(db_path)

    # --------------------------------------------------
    # 日記生成
    # --------------------------------------------------

    heading("2. 生成日記")

    # 固定測試資料已經完成記憶擷取，
    # 因此不再次執行 extraction pipeline。
    memory_map = {
        memory["id"]: memory
        for memory in get_memory_rows(db_path)
    }

    context = DiaryContext(
        day=DAY,
        messages=repository.get_day_messages(
            USER_ID,
            DAY,
        ),
        memories=[
            memory_map[memory["id"]]
            for memory in MEMORIES
        ],
        background=[],
    )

    generated = generator.generate(context)

    assert generated.content.strip(), "日記生成結果為空"

    print(generated.content)

    print("\n模型回傳的記憶 ID：")
    print_json(generated.memory_ids)

    # --------------------------------------------------
    # 儲存日記
    # --------------------------------------------------

    heading("3. 日記入庫")

    original = repository.save(
        USER_ID,
        DAY,
        generated,
        expected_revision=0,
    )

    # 重新從資料庫讀取，而非直接使用 save 回傳值。
    stored = repository.get_by_id(
        USER_ID,
        original["diary_id"],
    )

    assert stored is not None

    assert stored["content"] == generated.content

    assert set(stored["memory_ids"]) == set(
        generated.memory_ids
    )

    assert stored["revision"] == 1

    print_diary(stored, db_path)

    # --------------------------------------------------
    # 編輯日記
    # --------------------------------------------------

    heading("4. 編輯日記")

    print("【使用者修改後的全文】\n")
    print(NEW_CONTENT)

    edited = service.edit_diary(
        user_id=USER_ID,
        diary_id=original["diary_id"],
        new_content=NEW_CONTENT,
    )

    heading("5. LLM 判斷的記憶操作")

    print_json(edited["memory_changes"])

    # --------------------------------------------------
    # 重新查詢
    # --------------------------------------------------

    heading("6. 編輯後的日記")

    stored_edited = repository.get_by_id(
        USER_ID,
        original["diary_id"],
    )

    assert stored_edited is not None

    print_diary(stored_edited, db_path)

    heading("7. 編輯後的所有記憶")

    print_memories(db_path)

    heading("8. 日記歷史版本")

    print_history(
        db_path,
        original["diary_id"],
    )

    heading("9. 由日記建立的記憶來源")

    print_diary_sources(db_path)

    heading("10. 驗證資料庫")

    verify_database(
        db_path,
        original,
        stored_edited,
        mock=mock,
    )

    # --------------------------------------------------
    # 測試重複提交
    # --------------------------------------------------

    heading("11. 重複提交相同日記")

    repeated = service.edit_diary(
        user_id=USER_ID,
        diary_id=original["diary_id"],
        new_content=NEW_CONTENT,
    )

    assert repeated["state"] == "unchanged"

    assert repeated["revision"] == edited["revision"]

    assert repeated["memory_changes"] == []

    print("重複提交測試通過。")

    heading("TEST PASSED")


# ==================================================
# 程式入口
# ==================================================

def main() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--mock",
        action="store_true",
        help="使用固定 LLM 輸出",
    )

    parser.add_argument(
        "--provider",
        default="ollama",
    )

    parser.add_argument(
        "--model",
        default=None,
    )

    parser.add_argument(
        "--db",
        default=None,
        help="指定保留的測試資料庫路徑",
    )

    args = parser.parse_args()

    if args.mock:

        complete = mock_complete

    else:

        router = ModelRouter(
            provider=args.provider,
            model=args.model,
        )

        complete = router.complete

    # Mock 模式同時避免呼叫 embedding API。
    embedding_context = (
        patch(
            "backend.memory.pipeline.safe_embedding",
            return_value=(
                [1.0, 0.0, 0.0, 0.0],
                "mock-diary-test",
            ),
        )
        if args.mock
        else nullcontext()
    )

    # Mock 模式不測試語意檢索，
    # 因為測試記憶均已事先提供。
    retrieval_context = (
        patch(
            "backend.diary.service.hybrid_search",
            return_value=[],
        )
        if args.mock
        else nullcontext()
    )

    with embedding_context, retrieval_context:

        if args.db:

            path = Path(args.db)

            if path.exists():
                raise FileExistsError(
                    f"測試資料庫已存在：{path}"
                )

            path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            run_test(
                str(path),
                complete,
                mock=args.mock,
            )

            print(f"\n測試資料庫：{path}")

        else:

            with tempfile.TemporaryDirectory() as directory:

                db_path = str(
                    Path(directory) / "diary_test.db"
                )

                run_test(
                    db_path,
                    complete,
                    mock=args.mock,
                )


if __name__ == "__main__":
    main()