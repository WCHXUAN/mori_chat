"""一般聊天的讀取、永久保存及可選 AI 回覆。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable
from uuid import UUID

from .database import (
    db_load_chat_messages, db_find_existing_chat_messages,
    db_recent_chat_messages, db_save_chat_turn,
)

SESSION_ID = "main"
MOCK_REPLY = "收到，我把這則訊息留在聊天紀錄裡了。"


def load_messages(db_path: str, user_id: str) -> list[dict]:
    return db_load_chat_messages(db_path, user_id, f"{user_id}:{SESSION_ID}")


def _check_duplicate(rows: list[dict], text: str) -> list[dict]:
    user_row = next((m for m in rows if m["role"] == "user"), None)
    if not user_row or user_row["text"] != text:
        raise ValueError("這個送出識別碼已用於另一則訊息。")
    return rows


def save_chat_turn(
    db_path: str,
    text: str,
    request_id: str,
    reply_generator: Callable[[list[dict], str], str] | None = None,
    user_id: str = "",
) -> list[dict]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("請輸入訊息。")
    if len(text) > 4000:
        raise ValueError("單則訊息最多 4000 個字元。")
    if not isinstance(request_id, str):
        raise ValueError("缺少有效的送出識別碼。")
    try:
        turn_id = UUID(request_id).hex
    except ValueError:
        raise ValueError("送出識別碼格式有誤。") from None
    if not user_id:
        raise ValueError("缺少登入使用者識別。")

    text = text.strip()
    user_message_id, assistant_id = f"U-{turn_id}", f"A-{turn_id}"
    conversation_id = f"{user_id}:{SESSION_ID}"

    existing = db_find_existing_chat_messages(
        db_path, user_id, conversation_id, user_message_id, assistant_id
    )
    if existing:
        return _check_duplicate(existing, text)

    history = db_recent_chat_messages(db_path, user_id, conversation_id, 12)
    reply = reply_generator(history, text) if reply_generator else MOCK_REPLY
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Mori 沒有產生有效回覆。")

    sent_at = datetime.now(timezone.utc).isoformat()
    messages = [
        dict(id=user_message_id, user_id=user_id, session_id=conversation_id,
             role="user", text=text, sent_at=sent_at),
        dict(id=assistant_id, user_id=user_id, session_id=conversation_id,
             role="assistant", text=reply.strip(), sent_at=sent_at),
    ]
    # 最終重複檢查與兩筆訊息寫入在 database.py 的單一交易內完成。
    return db_save_chat_turn(db_path, user_id, conversation_id, sent_at, messages)
