"""一般聊天的讀取、永久保存及可選 AI 回覆。"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from typing import Callable
from uuid import UUID

from .database import get_connection

SESSION_ID = "main"
MOCK_REPLY = "收到，我把這則訊息留在聊天紀錄裡了。"


def load_messages(db_path: str) -> list[dict]:
    with closing(get_connection(db_path)) as conn:
        rows = conn.execute(
            """SELECT id, session_id, role, text, sent_at
               FROM messages WHERE session_id = ? ORDER BY rowid""",
            (SESSION_ID,),
        )
        return [dict(row) for row in rows]


def _existing_messages(conn, user_id: str, assistant_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT id, session_id, role, text, sent_at FROM messages
           WHERE session_id = ? AND id IN (?, ?) ORDER BY rowid""",
        (SESSION_ID, user_id, assistant_id),
    ).fetchall()
    return [dict(row) for row in rows]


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

    text = text.strip()
    user_id, assistant_id = f"U-{turn_id}", f"A-{turn_id}"

    # 先檢查 request_id，重送相同請求不會重複呼叫 Gemini 或新增訊息。
    with closing(get_connection(db_path)) as conn:
        existing = _existing_messages(conn, user_id, assistant_id)
        if existing:
            return _check_duplicate(existing, text)
        recent = conn.execute(
            """SELECT role, text FROM messages WHERE session_id = ?
               ORDER BY rowid DESC LIMIT 12""",
            (SESSION_ID,),
        ).fetchall()
        history = [dict(row) for row in reversed(recent)]

    # API 呼叫放在資料庫交易外面，避免網路等待時鎖住 SQLite。
    # 失敗時不儲存新訊息，讓前端能以同一 request_id 重試。
    reply = reply_generator(history, text) if reply_generator else MOCK_REPLY
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Mori 沒有產生有效回覆。")

    sent_at = datetime.now(timezone.utc).isoformat()
    with closing(get_connection(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = _existing_messages(conn, user_id, assistant_id)
        if existing:
            return _check_duplicate(existing, text)
        conn.execute(
            "INSERT OR IGNORE INTO conversations (id, started_at) VALUES (?, ?)",
            (SESSION_ID, sent_at),
        )
        messages = [
            dict(id=user_id, session_id=SESSION_ID, role="user", text=text, sent_at=sent_at),
            dict(id=assistant_id, session_id=SESSION_ID, role="assistant", text=reply.strip(), sent_at=sent_at),
        ]
        conn.executemany(
            """INSERT INTO messages (id, session_id, role, text, sent_at)
               VALUES (:id, :session_id, :role, :text, :sent_at)""",
            messages,
        )
        return messages
