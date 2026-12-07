"""一般聊天的讀取、永久保存及可選 AI 回覆。"""

from __future__ import annotations

from datetime import datetime, timezone
from threading import Lock
from typing import Callable
from uuid import NAMESPACE_URL, UUID, uuid5

from .database import (
    db_load_chat_messages, db_find_existing_chat_messages,
    db_recent_chat_messages, db_save_chat_turn, db_last_user_message,
)

from .temporal import chat_clock
from zoneinfo import ZoneInfo

SESSION_ID = "main"
MOCK_REPLY = "收到，我把這則訊息留在聊天紀錄裡了。"
TURN_LOCKS = tuple(Lock() for _ in range(32))


def conversation_id(user_id: str, session: str | None = None) -> str:
    if session in (None, SESSION_ID):
        return f"{user_id}:{SESSION_ID}"
    if not isinstance(session, str):
        raise ValueError("會話識別碼格式有誤。")
    return f"{user_id}:{UUID(session).hex}"


def load_messages(db_path: str, user_id: str, session: str | None = None, *, timeline=False) -> list[dict]:
    return db_load_chat_messages(db_path, user_id, None if timeline else conversation_id(user_id, session))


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
    session: str | None = None,
    local_sent_at: str | None = None,
    timezone_name: str | None = None,
    timed_reply_generator=None,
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
    conv_id = conversation_id(user_id, session)
    if session not in (None, SESSION_ID):
        turn_id = uuid5(NAMESPACE_URL, f"{conv_id}:{turn_id}").hex
    # 同一會話的重送等待正在執行的請求，避免重複呼叫模型。
    with TURN_LOCKS[hash((db_path, conv_id)) % len(TURN_LOCKS)]:
        return _save_turn(db_path, user_id, conv_id, turn_id, text, reply_generator, chat_clock(local_sent_at, timezone_name), timed_reply_generator)


def _save_turn(db_path, user_id, conv_id, turn_id, text, reply_generator, clock, timed_reply_generator):
    user_message_id, assistant_id = f"U-{turn_id}", f"A-{turn_id}"
    existing = db_find_existing_chat_messages(
        db_path, user_id, conv_id, user_message_id, assistant_id
    )
    if existing:
        return _check_duplicate(existing, text)

    history = db_recent_chat_messages(db_path, user_id, conv_id, 12)
    sent_at, local_sent_at, zone = clock
    reply = ""
    if timed_reply_generator:
        reply = timed_reply_generator(history, text, local_sent_at, zone, db_last_user_message(db_path,user_id))
    elif reply_generator:
        reply = reply_generator(history, text)
    else:
        reply = MOCK_REPLY
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Mori 沒有產生有效回覆。")

    assistant_at = datetime.now(timezone.utc)
    messages = [
        dict(id=user_message_id, user_id=user_id, session_id=conv_id,
             role="user", text=text, sent_at=sent_at, local_sent_at=local_sent_at, timezone=zone),
        dict(id=assistant_id, user_id=user_id, session_id=conv_id,
             role="assistant", text=reply.strip(), sent_at=assistant_at.isoformat(), local_sent_at=assistant_at.astimezone(ZoneInfo(zone)).isoformat(), timezone=zone),
    ]
    # 最終重複檢查與兩筆訊息寫入在 database.py 的單一交易內完成。
    return db_save_chat_turn(db_path, user_id, conv_id, sent_at, messages)
