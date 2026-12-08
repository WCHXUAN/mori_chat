# -*- coding: utf-8 -*-
"""Mori 單一 SQLite 資料庫與資料存取層。

所有帳號、Session、聊天、記憶、筆記與修訂資料都放在同一個資料庫檔案。
資料表皆以 user_id 作為租戶範圍；跨表關聯使用 (record_id, user_id)，
避免不同使用者以猜測到的 ID 讀取或關聯彼此的資料。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from .temporal import active_at, local_instant, reference_time, successor_start
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "data" / "mori.db")
LEGACY_USER_ID = "legacy"


# 必須先建立 users，再建立 sessions，最後才建立所有使用者資料表。
AUTH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, started_at);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    local_sent_at TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (session_id, user_id)
        REFERENCES conversations(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_user_session
    ON messages(user_id, session_id, sent_at);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL,
    logical_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    content TEXT NOT NULL CHECK(length(trim(content)) > 0),
    kind TEXT NOT NULL CHECK(kind IN ('event','status')),
    status TEXT NOT NULL DEFAULT 'current' CHECK(status IN ('current','historical','corrected','pending')),
    recorded_at TEXT NOT NULL,
    UNIQUE(id,user_id), UNIQUE(user_id,logical_id,version),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_memories_user_status ON memories(user_id,status,kind);

CREATE TABLE IF NOT EXISTS memory_sources (
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    quote TEXT,
    PRIMARY KEY (user_id, memory_id, message_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notes (
    note_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    title TEXT NOT NULL,
    event_date TEXT DEFAULT '2026-04-10',
    source_hash TEXT,
    source_manifest TEXT NOT NULL DEFAULT '[]',
    memory_count INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    generator TEXT,
    dropped_sentences INTEGER NOT NULL DEFAULT 0,
    generated_at TEXT,
    PRIMARY KEY (note_id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notes_user_topic ON notes(user_id, topic_id);

CREATE TABLE IF NOT EXISTS note_claims (
    claim_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    note_id TEXT NOT NULL,
    paragraph_no INTEGER NOT NULL,
    sentence_no INTEGER NOT NULL,
    sentence TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    origin TEXT NOT NULL DEFAULT 'generated',
    PRIMARY KEY (claim_id, user_id),
    UNIQUE (user_id, note_id, paragraph_no, sentence_no),
    FOREIGN KEY (note_id, user_id)
        REFERENCES notes(note_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claim_sources (
    user_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    memory_id TEXT,
    message_id TEXT,
    PRIMARY KEY (user_id, claim_id, memory_id, message_id),
    CHECK ((memory_id IS NOT NULL AND message_id IS NULL) OR
           (memory_id IS NULL AND message_id IS NOT NULL)),
    FOREIGN KEY (claim_id, user_id)
        REFERENCES note_claims(claim_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_sources_memory
    ON claim_sources(user_id, claim_id, memory_id) WHERE memory_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_sources_message
    ON claim_sources(user_id, claim_id, message_id) WHERE message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS revisions (
    user_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (user_id, request_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_search (
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    search_text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    tokens_json TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    prep_version TEXT NOT NULL,
    PRIMARY KEY (user_id, memory_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS event_time (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL UNIQUE,
    frequency TEXT CHECK(frequency IN ('WEEKLY', 'MONTHLY')),
    interval_value INTEGER NOT NULL DEFAULT 1 CHECK(interval_value >= 1),
    weekdays_json TEXT,
    day_of_month INTEGER,
    start_date TEXT NOT NULL,
    end_date TEXT,
    start_at_utc TEXT,
    end_at_utc TEXT,
    local_time TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    CHECK (end_date IS NULL OR end_date > start_date),
    CHECK ((frequency IS NULL AND interval_value=1 AND weekdays_json IS NULL AND day_of_month IS NULL AND end_date IS NULL)
        OR (frequency IS NOT NULL AND ((frequency='WEEKLY' AND weekdays_json IS NOT NULL AND day_of_month IS NULL)
        OR (frequency='MONTHLY' AND weekdays_json IS NULL AND day_of_month IS NOT NULL AND day_of_month BETWEEN 1 AND 31)))),
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_event_time_user_memory
    ON event_time(user_id, memory_id);

CREATE TRIGGER IF NOT EXISTS event_time_kind_insert BEFORE INSERT ON event_time
WHEN NOT EXISTS(SELECT 1 FROM memories WHERE id=NEW.memory_id AND user_id=NEW.user_id AND kind='event')
BEGIN SELECT RAISE(ABORT,'event_time requires event memory'); END;
CREATE TRIGGER IF NOT EXISTS event_time_kind_update BEFORE UPDATE ON event_time
WHEN NOT EXISTS(SELECT 1 FROM memories WHERE id=NEW.memory_id AND user_id=NEW.user_id AND kind='event')
BEGIN SELECT RAISE(ABORT,'event_time requires event memory'); END;
CREATE TRIGGER IF NOT EXISTS event_memory_kind_update BEFORE UPDATE OF kind ON memories
WHEN NEW.kind!='event' AND EXISTS(SELECT 1 FROM event_time WHERE memory_id=OLD.id)
BEGIN SELECT RAISE(ABORT,'event_time exists'); END;

CREATE TABLE IF NOT EXISTS extraction_state (
    user_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('done', 'skipped')),
    facts_found INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, message_id),
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS extraction_failures (
    user_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, message_id),
    FOREIGN KEY (message_id, user_id) REFERENCES messages(id, user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS diary_failures (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    entry_date TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    PRIMARY KEY (user_id, entry_date)
);

CREATE TABLE IF NOT EXISTS memory_reviews (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('uncertain', 'update_suspect', 'conflict')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('open', 'accepted', 'replaced', 'corrected', 'kept_both', 'rejected', 'resolved')),
    question TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    existing_memory_id TEXT,
    source_message_id TEXT,
    quote TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reviews_user_status
    ON memory_reviews(user_id, status, created_at);

CREATE TABLE IF NOT EXISTS note_history (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    note_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    title TEXT NOT NULL,
    contents TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id,note_id,revision)
);
CREATE TABLE IF NOT EXISTS correction_drafts (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    claim_id TEXT NOT NULL,
    data TEXT NOT NULL,
    preview_id TEXT,
    PRIMARY KEY (user_id,claim_id)
);
"""

# 舊程式相容名稱；聊天資料表不再使用另一個 DB。
CHAT_SCHEMA_SQL = SCHEMA_SQL

_USER_TABLES = (
    "conversations", "messages", "memories", "memory_sources", "notes",
    "note_claims", "claim_sources", "revisions", "memory_search",
    "event_time", "extraction_state", "memory_reviews",
    "memory_review_members", "memory_review_resolutions",
    "diaries", "diary_memories", "diary_messages", "diary_history", "memory_diary_sources",
)


@contextmanager
def get_connection(db_path: str | None = None):
    """建立唯一資料庫的連線。呼叫端不得自行 sqlite3.connect。"""
    path = db_path or DEFAULT_DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 20000")
        with conn:
            yield conn
    finally:
        conn.close()


def _execute_script(conn: sqlite3.Connection, script: str) -> None:
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        conn.execute(statement)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _refresh_keyword_index(conn) -> None:
    from .memory.embedding import tokenize_chinese, tokenization_version

    version = tokenization_version()
    older = conn.execute(
        "SELECT user_id,memory_id,search_text FROM memory_search WHERE prep_version != ?", (version,)
    ).fetchall()
    conn.executemany(
        "UPDATE memory_search SET tokens_json=?,prep_version=? WHERE user_id=? AND memory_id=?",
        ((json.dumps(tokenize_chinese(row["search_text"]), ensure_ascii=False), version,
          row["user_id"], row["memory_id"]) for row in older),
    )


DIARY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS diaries (
 diary_id TEXT NOT NULL, user_id TEXT NOT NULL, entry_date TEXT NOT NULL,
 title TEXT NOT NULL, content TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 needs_refresh INTEGER NOT NULL DEFAULT 0, generator TEXT NOT NULL,
 generated_at TEXT NOT NULL, updated_at TEXT NOT NULL, source_hash TEXT NOT NULL DEFAULT '',
 timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
 PRIMARY KEY(diary_id,user_id), UNIQUE(user_id,entry_date),
 FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS diary_memories (
 user_id TEXT NOT NULL, diary_id TEXT NOT NULL, memory_id TEXT NOT NULL,
 PRIMARY KEY(user_id,diary_id,memory_id),
 FOREIGN KEY(diary_id,user_id) REFERENCES diaries(diary_id,user_id) ON DELETE CASCADE,
 FOREIGN KEY(memory_id,user_id) REFERENCES memories(id,user_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_diary_memory ON diary_memories(user_id,memory_id);
CREATE TABLE IF NOT EXISTS diary_messages (
 user_id TEXT NOT NULL, diary_id TEXT NOT NULL, message_id TEXT NOT NULL,
 PRIMARY KEY(user_id,diary_id,message_id),
 FOREIGN KEY(diary_id,user_id) REFERENCES diaries(diary_id,user_id) ON DELETE CASCADE,
 FOREIGN KEY(message_id,user_id) REFERENCES messages(id,user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_diary_message ON diary_messages(user_id,message_id);
CREATE TABLE IF NOT EXISTS diary_history (
 user_id TEXT NOT NULL, diary_id TEXT NOT NULL, revision INTEGER NOT NULL,
 title TEXT NOT NULL, content TEXT NOT NULL, memory_ids TEXT NOT NULL,
 generator TEXT NOT NULL, generated_at TEXT NOT NULL, archived_at TEXT NOT NULL,
 message_ids TEXT NOT NULL DEFAULT '[]',
 PRIMARY KEY(user_id,diary_id,revision),
 FOREIGN KEY(diary_id,user_id) REFERENCES diaries(diary_id,user_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS memory_diary_sources (
 user_id TEXT NOT NULL, memory_id TEXT NOT NULL, diary_id TEXT NOT NULL, diary_revision INTEGER NOT NULL,
 PRIMARY KEY(user_id,memory_id,diary_id,diary_revision),
 FOREIGN KEY(memory_id,user_id) REFERENCES memories(id,user_id) ON DELETE CASCADE,
 FOREIGN KEY(diary_id,user_id) REFERENCES diaries(diary_id,user_id) ON DELETE CASCADE
);
"""

MEMORY_CONFLICT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memory_review_members (
 user_id TEXT NOT NULL, review_id TEXT NOT NULL, memory_id TEXT NOT NULL,
 PRIMARY KEY(user_id,review_id,memory_id),
 FOREIGN KEY(review_id,user_id) REFERENCES memory_reviews(id,user_id) ON DELETE CASCADE,
 FOREIGN KEY(memory_id,user_id) REFERENCES memories(id,user_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_memory_review_member ON memory_review_members(user_id,memory_id);
CREATE TABLE IF NOT EXISTS memory_review_resolutions (
 user_id TEXT NOT NULL, review_id TEXT NOT NULL, memory_id TEXT NOT NULL,
 decisions_json TEXT NOT NULL,
 PRIMARY KEY(user_id,review_id),
 FOREIGN KEY(review_id,user_id) REFERENCES memory_reviews(id,user_id) ON DELETE CASCADE,
 FOREIGN KEY(memory_id,user_id) REFERENCES memories(id,user_id) ON DELETE RESTRICT
);
"""

def init_db(db_path: str | None = None, *, schema: str | None = None) -> None:
    """初始化單一 DB。先 users，再 sessions，再建立所有 user_id 業務資料表。"""
    with get_connection(db_path) as conn:
        if _table_exists(conn,"memories") and "content" not in _columns(conn,"memories"):
            raise ValueError("本版不支援舊資料庫，請使用新資料庫。")
        _execute_script(conn, AUTH_SCHEMA_SQL)
        _execute_script(conn, SCHEMA_SQL)
        for table, columns in {'messages': {'local_sent_at':'TEXT', 'timezone':"TEXT NOT NULL DEFAULT 'Asia/Taipei'"}, 'event_time': {'start_at_utc':'TEXT','end_at_utc':'TEXT','local_time':'TEXT'}}.items():
            for name, decl in columns.items():
                if name not in _columns(conn, table):
                    conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {decl}')
        _execute_script(conn, DIARY_SCHEMA_SQL)
        if 'timezone' not in _columns(conn,'diaries'):
            conn.execute("ALTER TABLE diaries ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Taipei'")
        from zoneinfo import ZoneInfo
        from .memory.event_time import normalize_rule
        # Legacy v2 stored UTC message timestamps and source-local event dates.
        for row in conn.execute('SELECT id,user_id,sent_at,timezone FROM messages WHERE local_sent_at IS NULL').fetchall():
            point=datetime.fromisoformat(row['sent_at'])
            if point.tzinfo is None: point=point.replace(tzinfo=timezone.utc)
            conn.execute('UPDATE messages SET sent_at=?,local_sent_at=? WHERE id=? AND user_id=?',
                (point.astimezone(timezone.utc).isoformat(),point.astimezone(ZoneInfo(row['timezone'])).isoformat(),row['id'],row['user_id']))
        for row in conn.execute('SELECT * FROM event_time WHERE start_at_utc IS NULL').fetchall():
            rule={k:row[k] for k in ('frequency','interval_value','weekdays_json','day_of_month','start_date','end_date','timezone','local_time')}
            if rule['weekdays_json'] is not None: rule['weekdays_json']=json.loads(rule['weekdays_json'])
            rule=normalize_rule(rule)
            conn.execute('UPDATE event_time SET start_at_utc=?,end_at_utc=? WHERE memory_id=?',(rule['start_at_utc'],rule['end_at_utc'],row['memory_id']))
        if "message_ids" not in {row["name"] for row in conn.execute("PRAGMA table_info(diary_history)")}:
            conn.execute("ALTER TABLE diary_history ADD COLUMN message_ids TEXT NOT NULL DEFAULT '[]'")
        _execute_script(conn, MEMORY_CONFLICT_SCHEMA_SQL)

# ---------------------------------------------------------------------
# 帳號 / Session 資料存取。密碼雜湊由 auth.py 計算，SQL 留在本模組。
# ---------------------------------------------------------------------

def db_insert_user(db_path: str | None, user: dict, password_hash: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO users
               (id, email, display_name, password_hash, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user["id"], user["email"], user["display_name"],
             password_hash, user["created_at"]),
        )


def db_find_user_by_email(db_path: str | None, email: str):
    with get_connection(db_path) as conn:
        return conn.execute(
            """SELECT id, email, display_name, password_hash, is_active
               FROM users WHERE email = ? COLLATE NOCASE""",
            (email,),
        ).fetchone()


def db_insert_session(
    db_path: str | None, session_id: str, user_id: str,
    token_hash: str, created_at: str, expires_at: str
) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO sessions
               (id, user_id, token_hash, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, user_id, token_hash, created_at, expires_at),
        )


def db_get_user_for_token(db_path: str | None, token_hash: str, now: str):
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        # Session 必須 JOIN 使用者，並確認帳號仍啟用。
        row = conn.execute(
            """SELECT u.id, u.email, u.display_name
               FROM sessions AS s
               INNER JOIN users AS u ON u.id = s.user_id
               WHERE s.token_hash = ?
                 AND s.expires_at > ?
                 AND u.is_active = 1""",
            (token_hash, now),
        ).fetchone()
        return dict(row) if row else None


def db_delete_session(db_path: str | None, token_hash: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def compute_text_hash(search_text: str) -> str:
    return "sha256_" + hashlib.sha256(search_text.encode("utf-8")).hexdigest()[:16]


def build_search_text(mem):
    return mem['content']

def export_snapshot(
    db_path: str | None, user_id: str
) -> dict[str, list[dict[str, Any]]]:
    """只匯出指定 user_id 的資料；每個 SELECT 都與 users JOIN 驗證所有權。"""
    tables = list(_USER_TABLES)
    result: dict[str, list[dict[str, Any]]] = {}
    with get_connection(db_path) as conn:
        for table in tables:
            rows = conn.execute(
                f"""SELECT t.* FROM "{table}" AS t
                    INNER JOIN users AS u ON u.id = t.user_id
                    WHERE t.user_id = ? AND u.is_active = 1""",
                (user_id,),
            ).fetchall()
            result[table] = [dict(row) for row in rows]
    return result


# ---------------------------------------------------------------------
# 領域資料存取 API：其餘模組不得自行撰寫 SQL。
# ---------------------------------------------------------------------

def db_load_chat_messages(db_path: str | None, user_id: str, session_id: str | None):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.id, m.session_id, m.role, m.text, m.sent_at, m.local_sent_at, m.timezone
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND (? IS NULL OR m.session_id = ?) AND u.is_active = 1
                 AND m.id NOT GLOB 'U_CORR_*'
               ORDER BY m.sent_at, CASE m.role WHEN 'user' THEN 0 ELSE 1 END, m.id""",
            (user_id, session_id, session_id),
        ).fetchall()
        return [dict(row) for row in rows]


def db_list_chat_sessions(db_path: str, user_id: str) -> list[dict]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT c.id,c.started_at,
                 (SELECT substr(m.text,1,32) FROM messages m WHERE m.user_id=c.user_id
                  AND m.session_id=c.id AND m.role='user' AND m.id LIKE 'U-%' ORDER BY m.sent_at,m.id LIMIT 1) AS title
               FROM conversations c WHERE c.user_id=? ORDER BY c.started_at DESC""", (user_id,))
        return [{"id": row["id"].split(":", 1)[1], "title": row["title"]} for row in rows if row["title"]]


def db_existing_chat_messages(conn, user_id: str, session_id: str,
                              user_message_id: str, assistant_message_id: str):
    rows = conn.execute(
        """SELECT m.id, m.session_id, m.role, m.text, m.sent_at, m.local_sent_at, m.timezone
           FROM messages AS m
           INNER JOIN users AS u ON u.id = m.user_id
           WHERE m.user_id = ? AND m.session_id = ? AND m.id IN (?, ?)
             AND u.is_active = 1
           ORDER BY m.sent_at, CASE m.role WHEN 'user' THEN 0 ELSE 1 END, m.id""",
        (user_id, session_id, user_message_id, assistant_message_id),
    ).fetchall()
    return [dict(row) for row in rows]


def db_find_existing_chat_messages(db_path: str | None, user_id: str, session_id: str,
                                    user_message_id: str, assistant_message_id: str):
    with get_connection(db_path) as conn:
        return db_existing_chat_messages(
            conn, user_id, session_id, user_message_id, assistant_message_id
        )


def db_last_user_message(db_path,user_id):
    with get_connection(db_path) as conn:
        row=conn.execute("SELECT sent_at,local_sent_at,timezone FROM messages WHERE user_id=? AND role='user' AND id NOT GLOB 'U_CORR_*' ORDER BY sent_at DESC,id DESC LIMIT 1",(user_id,)).fetchone()
        return dict(row) if row else None


def db_recent_chat_messages(db_path: str | None, user_id: str, session_id: str, limit: int = 12):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.id, m.role, m.text, m.sent_at, m.local_sent_at, m.timezone FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.session_id = ? AND u.is_active = 1
                 AND m.id NOT GLOB 'U_CORR_*'
               ORDER BY m.sent_at DESC,
                        CASE m.role WHEN 'user' THEN 1 ELSE 0 END,
                        m.id DESC LIMIT ?""",
            (user_id, session_id, limit),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]


def db_save_chat_turn(db_path: str | None, user_id: str, session_id: str,
                      sent_at: str, messages: list[dict]):
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = db_existing_chat_messages(
            conn, user_id, session_id, messages[0]["id"], messages[1]["id"]
        )
        if existing:
            user_row = next((row for row in existing if row["role"] == "user"), None)
            if not user_row or user_row["text"] != messages[0]["text"]:
                raise ValueError("這個送出識別碼已用於另一則訊息。")
            return existing
        conn.execute(
            "INSERT OR IGNORE INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
            (session_id, user_id, sent_at),
        )
        conn.executemany(
            """INSERT INTO messages
               (id, user_id, session_id, role, text, sent_at, local_sent_at, timezone)
               VALUES (:id, :user_id, :session_id, :role, :text, :sent_at, :local_sent_at, :timezone)""",
            messages,
        )
        return db_existing_chat_messages(conn, user_id, session_id, messages[0]["id"], messages[1]["id"])




def _store_event_time(conn,user_id,memory_id,rule):
    if rule is not None:
        conn.execute("""INSERT INTO event_time(id,user_id,memory_id,frequency,interval_value,weekdays_json,day_of_month,start_date,end_date,timezone,start_at_utc,end_at_utc,local_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex,user_id,memory_id,rule['frequency'],rule['interval_value'],json.dumps(rule['weekdays_json']) if rule['weekdays_json'] is not None else None,rule['day_of_month'],rule['start_date'],rule['end_date'],rule['timezone'],rule['start_at_utc'],rule['end_at_utc'],rule['local_time']))

def memory_row(conn,row):
    if row is None: return None
    m=dict(row)
    r=conn.execute('SELECT * FROM event_time WHERE user_id=? AND memory_id=?',(m['user_id'],m['id'])).fetchone()
    if r:
        rule={k:r[k] for k in ('frequency','interval_value','weekdays_json','day_of_month','start_date','end_date','timezone','local_time','start_at_utc','end_at_utc')}
        if rule['weekdays_json'] is not None: rule['weekdays_json']=json.loads(rule['weekdays_json'])
        from .memory.event_time import normalize_rule
        m['event_time']=normalize_rule(rule)
        # Persisted UTC bounds were validated against the original local rule.
    else: m['event_time']=None
    return m

def _insert_memory(conn, user_id: str, memory: dict, search_record: dict, sources) -> None:
    """呼叫端先驗證所有權並開啟交易，記憶、索引及來源一併保存。"""
    from .memory.event_time import validate_fields
    fields=validate_fields({k:memory[k] for k in ('content','kind','event_time') if k in memory})
    recorded=datetime.fromisoformat(memory['recorded_at'])
    if recorded.tzinfo is None: raise ValueError('recorded_at 必須包含時區。')
    conn.execute("INSERT INTO memories(id,user_id,logical_id,version,content,kind,status,recorded_at) VALUES (?,?,?,?,?,?,?,?)",
        (memory['id'],user_id,memory['logical_id'],memory.get('version',1),fields['content'],fields['kind'],memory.get('status','current'),recorded.astimezone(timezone.utc).isoformat()))
    for src in sources or []:
        conn.execute(
            "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
            "VALUES (?, ?, ?, ?)",
            (user_id, memory["id"], src["message_id"], src.get("quote")),
        )
    _store_event_time(conn, user_id, memory["id"], fields["event_time"])
    conn.execute(
        """INSERT INTO memory_search (user_id, memory_id, search_text, text_hash, tokens_json,
           vector_json, embedding_model, dimension, prep_version)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, memory["id"], search_record["search_text"], search_record["text_hash"],
         search_record["tokens_json"], search_record["vector_json"], search_record["embedding_model"],
         search_record["dimension"], search_record["prep_version"]),
    )


def db_store_memory(db_path: str | None, user_id: str, memory: dict,
                    search_record: dict, sources: list[dict] | None = None, *,
                    review_resolution: tuple | None = None) -> dict:
    """以單一交易寫入一筆使用者記憶及其搜尋索引。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute(
                "SELECT id FROM users WHERE id = ? AND is_active = 1",
                (user_id,),
            ).fetchone()
            if not user:
                raise ValueError("使用者不存在或帳號已停用。")
            _insert_memory(conn, user_id, memory, search_record, sources)
            if review_resolution:
                _close_review(conn, user_id, *review_resolution, memory_id=memory["id"])
            conn.commit()
            return {**memory, "user_id": user_id, "version": 1,
                    "status": "current"}
        except Exception:
            conn.rollback()
            raise


def db_fetch_memory_search_rows(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*, ms.search_text, ms.text_hash, ms.tokens_json, ms.vector_json,
                      ms.embedding_model, ms.dimension, ms.prep_version
               FROM memories AS m
               INNER JOIN memory_search AS ms
                 ON m.id = ms.memory_id AND m.user_id = ms.user_id
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status != 'pending'""",
            (user_id,),
        ).fetchall()
        return [memory_row(conn,row) for row in rows]


def db_fetch_recurrences(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT r.* FROM event_time AS r
               INNER JOIN users AS u ON u.id = r.user_id
               WHERE r.user_id = ? AND r.memory_id = ? AND u.is_active = 1""",
            (user_id, memory_id),
        ).fetchall()
        return [dict(row) for row in rows]


def db_import_case_rows(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_get_correction_context(db_path: str | None, user_id: str, claim_id: str,
                              target_memory_id: str | None = None):
    with get_connection(db_path) as conn:
        claim = conn.execute(
            """SELECT nc.* FROM note_claims AS nc
               INNER JOIN users AS u ON u.id = nc.user_id
               WHERE nc.user_id = ? AND nc.claim_id = ? AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchone()
        if not claim:
            return None, [], None, []
        refs = conn.execute(
            """SELECT cr.memory_id FROM claim_sources AS cr
               INNER JOIN users AS u ON u.id = cr.user_id
               WHERE cr.user_id = ? AND cr.claim_id = ? AND cr.memory_id IS NOT NULL AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchall()
        if not refs:
            return dict(claim), [], None, []
        selected_id = target_memory_id or refs[0]["memory_id"]
        if selected_id not in {r["memory_id"] for r in refs}:
            return dict(claim), [dict(r) for r in refs], None, []
        target = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
            (user_id, selected_id),
        ).fetchone()
        direct = []
        if target:
            direct = conn.execute(
                """SELECT nc.* FROM note_claims AS nc
                   INNER JOIN claim_sources AS cr
                     ON nc.claim_id = cr.claim_id AND nc.user_id = cr.user_id
                   INNER JOIN users AS u ON u.id = nc.user_id
                   WHERE nc.user_id = ? AND cr.memory_id = ? AND u.is_active = 1
                   ORDER BY nc.note_id, nc.paragraph_no, nc.sentence_no""",
                (user_id, target["id"]),
            ).fetchall()
        return dict(claim), [dict(r) for r in refs], dict(target) if target else None, [dict(r) for r in direct]


def db_get_revision(db_path: str | None, user_id: str, request_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            """SELECT r.* FROM revisions AS r
               INNER JOIN users AS u ON u.id = r.user_id
               WHERE r.user_id = ? AND r.request_id = ? AND u.is_active = 1""",
            (user_id, request_id),
        ).fetchone()
        return dict(row) if row else None


class VersionConflict(ValueError):
    pass


def db_commit_correction(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_user_exists(db_path: str | None, user_id: str) -> bool:
    with get_connection(db_path) as conn:
        return conn.execute(
            "SELECT 1 FROM users WHERE id = ?", (user_id,)
        ).fetchone() is not None


def db_eval_memory(db_path: str | None, user_id: str, logical_id: str,
                  status: str | None = None, version: int | None = None):
    sql = """SELECT m.* FROM memories AS m
             INNER JOIN users AS u ON u.id = m.user_id
             WHERE m.user_id = ? AND m.logical_id = ? AND u.is_active = 1"""
    params: list[Any] = [user_id, logical_id]
    if status is not None:
        sql += " AND m.status = ?"
        params.append(status)
    if version is not None:
        sql += " AND m.version = ?"
        params.append(version)
    with get_connection(db_path) as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


def db_eval_claim(db_path: str | None, user_id: str, claim_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            """SELECT nc.* FROM note_claims AS nc
               INNER JOIN users AS u ON u.id = nc.user_id
               WHERE nc.user_id = ? AND nc.claim_id = ? AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------
# 批次擷取：待處理訊息、處理狀態、待確認清單、記憶版本更新
# ---------------------------------------------------------------------

def db_pending_user_messages(db_path: str | None, user_id: str, limit: int = 200, *,
                             min_attempts: int = 0, max_attempts: int = 2, message_ids=None):
    """尚未擷取的使用者訊息（依時間排序）。"""
    with get_connection(db_path) as conn:
        if message_ids is not None and not message_ids:
            return []
        source_filter = "" if message_ids is None else f"AND m.id IN ({','.join('?' for _ in message_ids)})"
        rows = conn.execute(
            f"""SELECT m.id, m.session_id, m.text, m.sent_at, m.local_sent_at, m.timezone, COALESCE(f.attempts,0) AS attempts
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               LEFT JOIN extraction_failures f ON f.user_id=m.user_id AND f.message_id=m.id
               WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1
                 AND COALESCE(f.attempts,0) BETWEEN ? AND ? {source_filter}
                 AND NOT EXISTS (
                   SELECT 1 FROM extraction_state AS e
                   WHERE e.user_id = m.user_id AND e.message_id = m.id)
               ORDER BY COALESCE(f.attempts,0), m.sent_at, m.id LIMIT ?""",
            (user_id, min_attempts, max_attempts, *(message_ids or ()), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def db_extraction_context(db_path: str, user_id: str, message: dict, *, with_ids=False, include_assistant=False, limit=4) -> list:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT id,role,text,sent_at,local_sent_at,timezone FROM messages WHERE user_id=? AND session_id=?
               AND (sent_at<? OR (sent_at=? AND rowid<(SELECT rowid FROM messages WHERE user_id=? AND id=?)))
               AND (role='user' OR (? AND role='assistant')) AND id NOT GLOB 'U_CORR_*' ORDER BY sent_at DESC,rowid DESC LIMIT ?""",
            (user_id, message["session_id"], message["sent_at"],
             message["sent_at"], user_id, message["id"], include_assistant, limit)).fetchall()
    from .temporal import message_local
    return [dict(row) for row in reversed(rows)] if with_ids else [f"[{message_local(row)}｜{row['timezone']}] {row['text'][:220]}" for row in reversed(rows)]


def db_users_with_pending_messages(db_path: str | None):
    """每位有待擷取訊息的使用者：未處理則數與最後一則的時間。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.user_id AS user_id, COUNT(*) AS pending, MAX(m.sent_at) AS last_sent_at
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id AND u.is_active = 1
               LEFT JOIN extraction_failures f ON f.user_id=m.user_id AND f.message_id=m.id
               WHERE m.role = 'user' AND NOT EXISTS (
                   SELECT 1 FROM extraction_state AS e
                   WHERE e.user_id = m.user_id AND e.message_id = m.id)
                 AND COALESCE(f.attempts,0)<3
               GROUP BY m.user_id""",
        ).fetchall()
        return [dict(r) for r in rows]


def db_mark_messages_extracted(db_path: str | None, user_id: str,
                               rows: list[tuple[str, str, int]], processed_at: str) -> None:
    """rows: (message_id, 'done' | 'skipped', 擷取到的資訊筆數)。"""
    with get_connection(db_path) as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO extraction_state
               (user_id, message_id, status, facts_found, processed_at)
               VALUES (?, ?, ?, ?, ?)""",
            [(user_id, mid, status, found, processed_at) for mid, status, found in rows],
        )
        conn.executemany("DELETE FROM extraction_failures WHERE user_id=? AND message_id=?",
                         [(user_id, mid) for mid, _, _ in rows])


def db_record_extraction_failures(db_path, user_id, message_ids):
    with get_connection(db_path) as conn:
        conn.executemany(
            """INSERT INTO extraction_failures(user_id,message_id) VALUES (?,?)
               ON CONFLICT(user_id,message_id) DO UPDATE SET attempts=attempts+1""",
            [(user_id, mid) for mid in message_ids],
        )


def db_find_current_memories(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_get_memory(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM memories WHERE user_id = ? AND id = ?", (user_id, memory_id)
        ).fetchone()
        return memory_row(conn,row)


def db_list_memories(db_path: str | None, user_id: str) -> list[dict]:
    """列出指定使用者的所有記憶版本，並附上各筆記憶的聊天來源。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*
               FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status != 'pending'
               ORDER BY m.recorded_at DESC, m.logical_id, m.version DESC""",
            (user_id,),
        ).fetchall()
        memories = [memory_row(conn,row) for row in rows]
        if not memories:
            return []
        sources = conn.execute(
            """SELECT ms.memory_id, ms.message_id, ms.quote,
                      msg.role, msg.text AS message_text, msg.sent_at, msg.local_sent_at, msg.timezone
               FROM memory_sources AS ms
               INNER JOIN messages AS msg
                 ON msg.id = ms.message_id AND msg.user_id = ms.user_id
               WHERE ms.user_id = ?
               ORDER BY msg.sent_at, ms.message_id""",
            (user_id,),
        ).fetchall()
        by_memory: dict[str, list[dict]] = {}
        for source in sources:
            item = dict(source)
            memory_id = item.pop("memory_id")
            by_memory.setdefault(memory_id, []).append(item)
        for memory in memories:
            memory["sources"] = by_memory.get(memory["id"], [])
        return memories


def db_add_memory_source(db_path: str | None, user_id: str, memory_id: str,
                         message_id: str, quote: str | None = None) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
            "VALUES (?, ?, ?, ?)",
            (user_id, memory_id, message_id, quote),
        )


def db_record_tool_source(db_path: str, user_id: str, text: str, sent_at: str, local_sent_at=None, timezone_name="Asia/Taipei") -> str:
    """記錄聊天代理收到的使用者原話，讓重試能重用同一條來源。"""
    session_id = f"{user_id}:tool-sources"
    digest = hashlib.sha256(f"{user_id}\0{sent_at}\0{timezone_name}\0{text}".encode()).hexdigest()
    message_id = "U_CORR_TOOL_" + digest
    with get_connection(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO conversations(id,user_id,started_at) VALUES (?,?,?)",
                     (session_id, user_id, sent_at))
        conn.execute("INSERT OR IGNORE INTO messages(id,user_id,session_id,role,text,sent_at,local_sent_at,timezone) VALUES (?,?,?,'user',?,?,?,?)",
                     (message_id, user_id, session_id, text, sent_at, local_sent_at, timezone_name))
    return message_id


def db_insert_review(db_path: str | None, user_id: str, review: dict) -> None:
    with get_connection(db_path) as conn:
        _insert_review(conn, user_id, review)


def _insert_review(conn, user_id: str, review: dict) -> None:
    conn.execute(
            """INSERT INTO memory_reviews
               (id, user_id, kind, status, question, candidate_json,
                existing_memory_id, source_message_id, quote, created_at)
               VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)""",
            (review["id"], user_id, review["kind"], review["question"],
             review["candidate_json"], review.get("existing_memory_id"),
             review.get("source_message_id"), review.get("quote"), review["created_at"]),
    )


def db_list_reviews(db_path: str | None, user_id: str, status: str | None = "open"):
    with get_connection(db_path) as conn:
        sql = """SELECT r.* FROM memory_reviews AS r
                 INNER JOIN users AS u ON u.id = r.user_id
                 WHERE r.user_id = ? AND u.is_active = 1"""
        params: list = [user_id]
        if status:
            sql += " AND r.status = ?"
            params.append(status)
        sql += " ORDER BY r.created_at, r.id"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def db_get_review(db_path: str | None, user_id: str, review_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM memory_reviews WHERE user_id = ? AND id = ?", (user_id, review_id)
        ).fetchone()
        return dict(row) if row else None


def db_resolve_review(db_path: str | None, user_id: str, review_id: str,
                      status: str, resolved_at: str) -> bool:
    """只會把 open 的項目改成已處理；回傳是否真的更新（避免重複處理）。"""
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """UPDATE memory_reviews SET status = ?, resolved_at = ?
               WHERE user_id = ? AND id = ? AND status = 'open'""",
            (status, resolved_at, user_id, review_id),
        )
        return cur.rowcount == 1


def _close_review(conn, user_id: str, review_id: str, status: str, resolved_at: str, *, memory_id: str) -> None:
    review = conn.execute("SELECT candidate_json FROM memory_reviews WHERE user_id=? AND id=?",
                          (user_id, review_id)).fetchone()
    changed = conn.execute(
        "UPDATE memory_reviews SET status=?,resolved_at=? WHERE user_id=? AND id=? AND status='open'",
        (status, resolved_at, user_id, review_id))
    if changed.rowcount != 1:
        raise VersionConflict("待確認項目已重新處理。")
    candidate = json.loads(review["candidate_json"])
    if not candidate.get("diary_claim"):
        return
    claim_id, version = candidate["diary_claim"]
    claim = conn.execute("SELECT note_id FROM note_claims WHERE user_id=? AND claim_id=? AND version=?",
                         (user_id, claim_id, version)).fetchone()
    if claim:
        _archive_note(conn, user_id, claim["note_id"])
        conn.execute("INSERT OR IGNORE INTO claim_sources(user_id,claim_id,memory_id) VALUES (?,?,?)",
                     (user_id, claim_id, memory_id))
        conn.execute("UPDATE notes SET revision=revision+1 WHERE user_id=? AND note_id=?",
                     (user_id, claim["note_id"]))


def _sync_review_claims(*args,**kwargs):
    raise ValueError('舊句子層級修正已停用。')

def db_replace_memory_version(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_memories_needing_embedding(db_path: str | None, user_id: str | None, model_name: str):
    """embedding_model 與目前設定不同（或補算失敗標為 none）的記憶，供重新建立向量。"""
    with get_connection(db_path) as conn:
        sql = """SELECT ms.user_id, ms.memory_id, ms.search_text
                 FROM memory_search AS ms WHERE ms.embedding_model != ?"""
        params: list = [model_name]
        if user_id:
            sql += " AND ms.user_id = ?"
            params.append(user_id)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def db_update_memory_embedding(db_path: str | None, user_id: str, memory_id: str,
                               vector_json: str, embedding_model: str, dimension: int) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """UPDATE memory_search SET vector_json = ?, embedding_model = ?, dimension = ?
               WHERE user_id = ? AND memory_id = ?""",
            (vector_json, embedding_model, dimension, user_id, memory_id),
        )


# ---------------------------------------------------------------------
# 日記：沿用 notes / note_claims，所有來源統一存於 claim_sources
# ---------------------------------------------------------------------

def diary_timezone_tx(conn,user_id,day=None):
    day=day.isoformat() if hasattr(day,'isoformat') else day
    if day:
        row=conn.execute('SELECT timezone FROM diaries WHERE user_id=? AND entry_date=?',(user_id,day)).fetchone()
        if row: return row['timezone']
    sql="SELECT timezone FROM messages WHERE user_id=? AND role='user' AND id NOT GLOB 'U_CORR_*'"
    args=[user_id]
    if day:
        sql+=" AND COALESCE(substr(local_sent_at,1,10),date(sent_at,'+8 hours'))<=?"
        args.append(day)
    row=conn.execute(sql+' ORDER BY sent_at DESC,id DESC LIMIT 1',args).fetchone()
    return row['timezone'] if row else 'Asia/Taipei'


def day_memories_tx(conn,user_id,day):
    from .memory.event_time import matches_day
    rows=[memory_row(conn,r) for r in conn.execute("SELECT m.* FROM memories m JOIN users u ON u.id=m.user_id WHERE m.user_id=? AND u.is_active=1 AND m.status='current' AND m.kind='event' ORDER BY m.recorded_at,m.id",(user_id,))]
    zone=diary_timezone_tx(conn,user_id,day)
    return [m for m in rows if matches_day(m['event_time'],day,zone)]

def db_day_memories(db_path,user_id,day):
    with get_connection(db_path) as conn:
        out=day_memories_tx(conn,user_id,day)
        for m in out:
            m['sources']=[dict(r) for r in conn.execute('SELECT message_id,quote FROM memory_sources WHERE user_id=? AND memory_id=?',(user_id,m['id']))]
        return out

def db_user_messages_by_date_prefix(db_path: str | None, user_id: str, prefixes: list[str]):
    """sent_at 前 10 碼落在 prefixes 的使用者訊息（呼叫端再依時區精確篩選）。"""
    marks = ",".join("?" for _ in prefixes)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""SELECT m.id, m.text, m.sent_at, m.local_sent_at, m.timezone FROM messages AS m
                INNER JOIN users AS u ON u.id = m.user_id
                WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1
                  AND substr(m.sent_at, 1, 10) IN ({marks})
                ORDER BY m.sent_at, m.id""",
            (user_id, *prefixes),
        ).fetchall()
        return [dict(r) for r in rows]


def db_user_message_times(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.sent_at, m.local_sent_at FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1""",
            (user_id,),
        ).fetchall()
        from .temporal import message_local
        return [message_local(r) for r in rows]


def db_get_memories_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM memories WHERE user_id = ? AND id IN ({marks})", (user_id, *ids)
        ).fetchall()
        return [memory_row(conn,r) for r in rows]


def db_get_messages_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, role, text, sent_at, local_sent_at, timezone FROM messages WHERE user_id = ? AND id IN ({marks})",
            (user_id, *ids),
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_diary(db_path: str | None, user_id: str, entry_date: str):
    """日記即 topic_id=DIARY 的 note；句子來源統一由 claim_sources 表示。"""
    note_id = f"DIARY_{entry_date}"
    with get_connection(db_path) as conn:
        note = conn.execute(
            """SELECT n.* FROM notes AS n INNER JOIN users AS u ON u.id=n.user_id
               WHERE n.user_id=? AND n.note_id=? AND u.is_active=1""",
            (user_id, note_id),
        ).fetchone()
        if not note:
            return None
        claims = [dict(r) for r in conn.execute(
            "SELECT * FROM note_claims WHERE user_id=? AND note_id=? ORDER BY paragraph_no, sentence_no",
            (user_id, note_id),
        ).fetchall()]
        for claim in claims:
            sources = conn.execute(
                "SELECT memory_id, message_id FROM claim_sources WHERE user_id=? AND claim_id=?",
                (user_id, claim["claim_id"]),
            ).fetchall()
            claim["memory_ids"] = sorted(r["memory_id"] for r in sources if r["memory_id"])
            claim["message_ids"] = sorted(r["message_id"] for r in sources if r["message_id"])
        entry = {
            "user_id": user_id, "entry_date": entry_date, "note_id": note_id,
            **{k: note[k] for k in ("source_hash", "source_manifest", "memory_count", "message_count", "revision",
                                   "generator", "dropped_sentences", "generated_at")}
        }
        return {"entry": entry, "note": dict(note), "claims": claims}


def db_diary_failure(db_path, user_id, entry_date, source_hash, *, failed=None):
    with get_connection(db_path) as conn:
        if failed is True:
            conn.execute("""INSERT INTO diary_failures VALUES (?,?,?)
                            ON CONFLICT(user_id,entry_date) DO UPDATE SET source_hash=excluded.source_hash""",
                         (user_id, entry_date, source_hash))
        elif failed is False:
            conn.execute("DELETE FROM diary_failures WHERE user_id=? AND entry_date=?", (user_id, entry_date))
        else:
            return bool(conn.execute(
                "SELECT 1 FROM diary_failures WHERE user_id=? AND entry_date=? AND source_hash=?",
                (user_id, entry_date, source_hash),
            ).fetchone())


def db_reconcile_diary_sources(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_list_diary_entries(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT event_date AS entry_date, generated_at, revision FROM notes
               WHERE user_id=? AND topic_id='DIARY' AND generated_at IS NOT NULL
               ORDER BY event_date DESC""", (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def db_related_diaries(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def _archive_note(conn, user_id: str, note_id: str) -> None:
    note = conn.execute("SELECT title, revision FROM notes WHERE user_id=? AND note_id=?",
                        (user_id, note_id)).fetchone()
    if note is None:
        return
    claims = [dict(row) for row in conn.execute(
        """SELECT claim_id, paragraph_no, sentence_no, sentence, version FROM note_claims
           WHERE user_id=? AND note_id=? ORDER BY paragraph_no,sentence_no""", (user_id, note_id))]
    for claim in claims:
        claim["sources"] = [dict(row) for row in conn.execute(
            "SELECT memory_id,message_id FROM claim_sources WHERE user_id=? AND claim_id=?",
            (user_id, claim["claim_id"]))]
    conn.execute("INSERT OR IGNORE INTO note_history (user_id,note_id,revision,title,contents) VALUES (?,?,?,?,?)",
                 (user_id, note_id, note["revision"], note["title"], json.dumps(claims, ensure_ascii=False)))


def db_note_history(db_path: str, user_id: str, note_id: str) -> list[dict]:
    with get_connection(db_path) as conn:
        return [{**dict(row), "contents": json.loads(row["contents"])} for row in conn.execute(
            """SELECT revision,title,contents,recorded_at FROM note_history
               WHERE user_id=? AND note_id=? ORDER BY revision DESC""", (user_id, note_id))]


def db_save_diary(db_path: str | None, user_id: str, entry_date: str, title: str,
                  paragraphs: list[list[dict]], meta: dict, *, expected_revision: int | None = None,
                  append: bool = False, manual: bool = False) -> dict:
    """生成、追加與手寫共用同一個儲存交易。手寫保留未修改句子的識別碼與來源。"""
    for para in paragraphs:
        for sentence in para:
            if not manual and (not sentence["text"].strip()
                               or not (sentence.get("memory_ids") or sentence.get("message_ids"))):
                raise ValueError("日記的每一句都必須關聯至少一則記憶或聊天。")
    note_id = f"DIARY_{entry_date}"
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        prev = conn.execute("SELECT * FROM notes WHERE user_id=? AND note_id=?", (user_id, note_id)).fetchone()
        revision = (prev["revision"] if prev else 0)
        if expected_revision is not None and expected_revision != revision:
            raise VersionConflict("日記已更新，請重新載入後再儲存。")
        _archive_note(conn, user_id, note_id)
        revision += 1
        props = dict(prev) if prev else {"source_hash": None, "source_manifest": "[]", "memory_count": 0, "message_count": 0,
                                         "generator": None, "dropped_sentences": 0, "generated_at": None}
        props.update(meta)
        props["generated_at"] = props["generated_at"] or datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO notes
               (note_id,user_id,topic_id,title,event_date,source_hash,memory_count,message_count,revision,generator,dropped_sentences,generated_at,source_manifest)
               VALUES (?,?,'DIARY',?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(note_id,user_id) DO UPDATE SET title=excluded.title, source_hash=excluded.source_hash,
                   memory_count=excluded.memory_count,message_count=excluded.message_count,revision=excluded.revision,
                   generator=excluded.generator,dropped_sentences=excluded.dropped_sentences,
                   generated_at=excluded.generated_at,source_manifest=excluded.source_manifest""",
            (note_id,user_id,title,entry_date,props["source_hash"],props["memory_count"],props["message_count"],
             revision,props["generator"],props["dropped_sentences"],props["generated_at"],props["source_manifest"]),
        )
        offset = 0
        if append:
            offset = conn.execute("SELECT COALESCE(MAX(paragraph_no),0) FROM note_claims WHERE user_id=? AND note_id=?",
                                  (user_id,note_id)).fetchone()[0]
        else:
            conn.execute("DELETE FROM note_claims WHERE user_id=? AND note_id=?", (user_id, note_id))
        for p_no, para in enumerate(paragraphs, offset + 1):
            for s_no, sentence in enumerate(para, 1):
                claim_id = sentence.get("claim_id") or f"DC_{uuid.uuid4().hex}"
                conn.execute(
                    """INSERT INTO note_claims (claim_id,user_id,note_id,paragraph_no,sentence_no,sentence,version,origin)
                       VALUES (?,?,?,?,?,?,?,?)""", (claim_id,user_id,note_id,p_no,s_no,sentence["text"],revision,
                                                      sentence.get("origin", "manual" if manual else "generated")))
                for memory_id in sentence.get("memory_ids", []):
                    conn.execute("INSERT OR IGNORE INTO claim_sources (user_id,claim_id,memory_id) VALUES (?,?,?)",
                                 (user_id,claim_id,memory_id))
                for message_id in sentence.get("message_ids", []):
                    conn.execute("INSERT OR IGNORE INTO claim_sources (user_id,claim_id,message_id) VALUES (?,?,?)",
                                 (user_id,claim_id,message_id))
        return {"note_id": note_id, "revision": revision}


def db_get_draft(db_path: str, user_id: str, *, claim_id: str = "", preview_id: str = "") -> dict | None:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT data FROM correction_drafts WHERE user_id=? AND (claim_id=? OR preview_id=?)",
            (user_id, claim_id, preview_id)).fetchone()
        return json.loads(row["data"]) if row else None


def db_save_draft(db_path: str, user_id: str, claim_id: str, data: dict, previous: dict | None) -> None:
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM correction_drafts WHERE user_id=? AND claim_id=?",
                           (user_id, claim_id)).fetchone()
        if (json.loads(row["data"]) if row else None) != previous:
            raise VersionConflict("草稿已更新，請重新載入。")
        draft = data.get("draft") or {}
        conn.execute(
            """INSERT INTO correction_drafts(user_id,claim_id,data,preview_id) VALUES (?,?,?,?)
               ON CONFLICT(user_id,claim_id) DO UPDATE SET data=excluded.data,preview_id=excluded.preview_id""",
            (user_id, claim_id, json.dumps(data, ensure_ascii=False), draft.get("preview_id")))


def db_cancel_draft(db_path: str, user_id: str, claim_id: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM correction_drafts WHERE user_id=? AND claim_id=?", (user_id, claim_id))


def db_topic_claims(db_path,user_id,*,materialize=False):
    return [dict(memory_id=m['id'],sentence=m['content'],claim_id=None) for m in db_list_memories(db_path,user_id) if m['status']=='current']

def db_topic_generation(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

def db_confirm_diary_facts(*args,**kwargs):
    raise ValueError('舊版記憶結構介面已停用；請使用 MemoryService。')

