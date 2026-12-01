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
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (session_id, user_id)
        REFERENCES conversations(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_user_session
    ON messages(user_id, session_id, sent_at);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    logical_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    topic_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    value TEXT NOT NULL,
    modality TEXT NOT NULL DEFAULT '已確定',
    status TEXT NOT NULL CHECK(status IN ('current', 'historical', 'corrected')),
    valid_from TEXT,
    valid_to TEXT,
    recorded_at TEXT NOT NULL,
    temporal_scope TEXT NOT NULL DEFAULT '未知',
    PRIMARY KEY (id, user_id),
    UNIQUE (user_id, logical_id, version),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_memories_user_status
    ON memories(user_id, status, valid_from, valid_to);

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

CREATE TABLE IF NOT EXISTS memory_recurrences (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    frequency TEXT NOT NULL CHECK(frequency IN ('WEEKLY', 'MONTHLY')),
    interval_value INTEGER NOT NULL DEFAULT 1,
    weekdays_json TEXT,
    day_of_month INTEGER,
    start_date TEXT NOT NULL,
    end_date TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_recurrences_user_memory
    ON memory_recurrences(user_id, memory_id);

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
    kind TEXT NOT NULL CHECK(kind IN ('uncertain', 'update_suspect')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('open', 'accepted', 'replaced', 'corrected', 'kept_both', 'rejected')),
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
    "memory_recurrences", "extraction_state", "memory_reviews",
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
    for statement in script.split(";"):
        statement = statement.strip()
        if statement:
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


def _create_legacy_owner(conn: sqlite3.Connection) -> None:
    # 舊資料不應被任意併入第一個註冊者；放在停用的 legacy 帳號下保留。
    conn.execute(
        """INSERT OR IGNORE INTO users
           (id, email, display_name, password_hash, created_at, is_active)
           VALUES (?, ?, ?, ?, datetime('now'), 0)""",
        (LEGACY_USER_ID, "legacy@local.invalid", "舊版匯入資料", "!DISABLED!"),
    )


def _migrate_user_columns(conn: sqlite3.Connection) -> None:
    """將舊版沒有 user_id 的十張資料表搬到新版結構，舊資料歸屬停用 legacy 帳號。"""
    existing = [t for t in _USER_TABLES if _table_exists(conn, t)]
    if not existing:
        return
    needs_migration = any("user_id" not in _columns(conn, t) for t in existing)
    if not needs_migration:
        return

    _create_legacy_owner(conn)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        renamed = {}
        for table in existing:
            old_name = f"_mori_old_{table}"
            if _table_exists(conn, old_name):
                conn.execute(f'DROP TABLE "{old_name}"')
            conn.execute(f'ALTER TABLE "{table}" RENAME TO "{old_name}"')
            renamed[table] = old_name

        _execute_script(conn, SCHEMA_SQL)

        # 依外鍵依賴順序搬移。僅複製新舊 schema 都存在的欄位。
        for table in _USER_TABLES:
            old_name = renamed.get(table)
            if not old_name:
                continue
            old_cols = _columns(conn, old_name)
            new_cols = _columns(conn, table)
            common = [c for c in old_cols if c in new_cols and c != "user_id"]
            has_user = "user_id" in old_cols
            insert_cols = common + ["user_id"]
            select_cols = [f'"{c}"' for c in common]
            if has_user:
                select_cols.append(
                    f"""CASE WHEN EXISTS (
                        SELECT 1 FROM users u WHERE u.id = "{old_name}".user_id
                    ) THEN "{old_name}".user_id ELSE '{LEGACY_USER_ID}' END"""
                )
            else:
                select_cols.append(f"'{LEGACY_USER_ID}'")
            if insert_cols:
                cols_sql = ", ".join(f'"{c}"' for c in insert_cols)
                vals_sql = ", ".join(select_cols)
                conn.execute(
                    f'INSERT OR IGNORE INTO "{table}" ({cols_sql}) '
                    f'SELECT {vals_sql} FROM "{old_name}"'
                )

        for old_name in renamed.values():
            conn.execute(f'DROP TABLE IF EXISTS "{old_name}"')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _ensure_added_columns(conn: sqlite3.Connection) -> None:
    """既有資料庫補上後來新增的欄位（CREATE TABLE IF NOT EXISTS 不會改舊表）。"""
    if "temporal_scope" not in _columns(conn, "memories"):
        conn.execute("ALTER TABLE memories ADD COLUMN temporal_scope TEXT NOT NULL DEFAULT '未知'")
    if "quote" not in _columns(conn, "memory_sources"):
        conn.execute("ALTER TABLE memory_sources ADD COLUMN quote TEXT")
    if "origin" not in _columns(conn, "note_claims"):
        conn.execute("ALTER TABLE note_claims ADD COLUMN origin TEXT NOT NULL DEFAULT 'generated'")
    if "source_manifest" not in _columns(conn, "notes"):
        conn.execute("ALTER TABLE notes ADD COLUMN source_manifest TEXT NOT NULL DEFAULT '[]'")


def _migrate_reviews_check(conn: sqlite3.Connection) -> None:
    """舊版 memory_reviews 的 status CHECK 不含 'corrected'；重建資料表（量很小）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_reviews'"
    ).fetchone()
    if not row or "'corrected'" in row["sql"]:
        return
    conn.execute("ALTER TABLE memory_reviews RENAME TO _mori_old_memory_reviews")
    conn.execute("DROP INDEX IF EXISTS idx_reviews_user_status")
    _execute_script(conn, SCHEMA_SQL)
    conn.execute("INSERT INTO memory_reviews SELECT * FROM _mori_old_memory_reviews")
    conn.execute("DROP TABLE _mori_old_memory_reviews")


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


def init_db(db_path: str | None = None, *, schema: str | None = None) -> None:
    """初始化單一 DB。先 users，再 sessions，再建立所有 user_id 業務資料表。"""
    with get_connection(db_path) as conn:
        _execute_script(conn, AUTH_SCHEMA_SQL)
        _migrate_user_columns(conn)
        _execute_script(conn, SCHEMA_SQL)
        _ensure_added_columns(conn)
        _migrate_reviews_check(conn)
        _refresh_keyword_index(conn)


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


def build_search_text(mem: dict[str, Any]) -> str:
    return (
        f"人物：{mem['subject_id']}；事件：{mem['event_id']}；"
        f"關係：{mem['relation']}；值：{mem['value']}；"
        f"語氣：{mem.get('modality', '已確定')}"
    )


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
            """SELECT m.id, m.session_id, m.role, m.text, m.sent_at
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
        """SELECT m.id, m.session_id, m.role, m.text, m.sent_at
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


def db_recent_chat_messages(db_path: str | None, user_id: str, session_id: str, limit: int = 12):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.role, m.text FROM messages AS m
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
               (id, user_id, session_id, role, text, sent_at)
               VALUES (:id, :user_id, :session_id, :role, :text, :sent_at)""",
            messages,
        )
        return db_existing_chat_messages(conn, user_id, session_id, messages[0]["id"], messages[1]["id"])




def _store_recurrence(conn, user_id: str, memory_id: str, rule: dict | None) -> None:
    if rule:
        conn.execute(
            """INSERT INTO memory_recurrences (id,user_id,memory_id,frequency,interval_value,weekdays_json,
                day_of_month,start_date,end_date) VALUES (?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, user_id, memory_id, rule["frequency"], rule.get("interval_value", 1),
             json.dumps(rule["weekdays"]) if "weekdays" in rule else None, rule.get("day_of_month"),
             rule["start_date"], rule.get("end_date")))


def _insert_memory(conn, user_id: str, memory: dict, search_record: dict, sources) -> None:
    """呼叫端先驗證所有權並開啟交易，記憶、索引及來源一併保存。"""
    conn.execute(
        """INSERT INTO memories (
           id, user_id, logical_id, version, topic_id, subject_id,
           event_id, relation, value, modality, status, valid_from,
           valid_to, recorded_at, temporal_scope
           ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
        (memory["id"], user_id, memory["logical_id"], memory["topic_id"],
         memory["subject_id"], memory["event_id"], memory["relation"],
         memory["value"], memory["modality"], memory["valid_from"],
         memory["recorded_at"], memory.get("temporal_scope", "未知")),
    )
    for src in sources or []:
        conn.execute(
            "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
            "VALUES (?, ?, ?, ?)",
            (user_id, memory["id"], src["message_id"], src.get("quote")),
        )
    _store_recurrence(conn, user_id, memory["id"], memory.get("recurrence"))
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
                    "status": "current", "valid_to": None}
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
               WHERE m.user_id = ? AND u.is_active = 1""",
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def db_fetch_recurrences(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT r.* FROM memory_recurrences AS r
               INNER JOIN users AS u ON u.id = r.user_id
               WHERE r.user_id = ? AND r.memory_id = ? AND u.is_active = 1""",
            (user_id, memory_id),
        ).fetchall()
        return [dict(row) for row in rows]


def db_import_case_rows(db_path: str | None, user_id: str, case_data: dict,
                        search_records: dict[str, dict]):
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in (
                "claim_sources", "note_claims", "notes", "memory_recurrences",
                "memory_search", "memory_sources", "memories", "messages",
                "conversations", "revisions",
            ):
                conn.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (user_id,))

            for c in case_data.get("conversations", []):
                conn.execute(
                    "INSERT INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
                    (f"{user_id}:{c['id']}", user_id, c["started_at"]),
                )

            for msg in case_data.get("messages", []):
                conn.execute(
                    """INSERT INTO messages
                       (id, user_id, session_id, role, text, sent_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (msg["id"], user_id, f"{user_id}:{msg['session_id']}",
                     msg["role"], msg["text"], msg["sent_at"]),
                )

            for mem in case_data.get("memories", []):
                conn.execute(
                    """INSERT INTO memories (
                       id, user_id, logical_id, version, topic_id, subject_id,
                       event_id, relation, value, modality, status, valid_from,
                       valid_to, recorded_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (mem["id"], user_id, mem["logical_id"], mem["version"],
                     mem["topic_id"], mem["subject_id"], mem["event_id"],
                     mem["relation"], mem["value"], mem.get("modality", "已確定"),
                     mem.get("status", "current"), mem.get("valid_from"),
                     mem.get("valid_to"), mem["recorded_at"]),
                )
                sr = search_records[mem["id"]]
                conn.execute(
                    """INSERT INTO memory_search (
                       user_id, memory_id, search_text, text_hash, tokens_json,
                       vector_json, embedding_model, dimension, prep_version
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, mem["id"], sr["search_text"], sr["text_hash"],
                     sr["tokens_json"], sr["vector_json"], sr["embedding_model"],
                     sr["dimension"], sr["prep_version"]),
                )

            for row in case_data.get("memory_sources", []):
                conn.execute(
                    "INSERT INTO memory_sources (user_id, memory_id, message_id) VALUES (?, ?, ?)",
                    (user_id, row["memory_id"], row["message_id"]),
                )
            for note in case_data.get("notes", []):
                conn.execute(
                    """INSERT INTO notes
                       (note_id, user_id, topic_id, title, event_date)
                       VALUES (?, ?, ?, ?, ?)""",
                    (note["note_id"], user_id, note["topic_id"], note["title"],
                     note.get("event_date", "2026-04-10")),
                )
            for claim in case_data.get("note_claims", []):
                conn.execute(
                    """INSERT INTO note_claims
                       (claim_id, user_id, note_id, paragraph_no, sentence_no, sentence, version)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (claim["claim_id"], user_id, claim["note_id"], claim["paragraph_no"],
                     claim["sentence_no"], claim["sentence"], claim.get("version", 1)),
                )
            for ref in case_data.get("claim_refs", []):
                conn.execute(
                    "INSERT INTO claim_sources (user_id, claim_id, memory_id) VALUES (?, ?, ?)",
                    (user_id, ref["claim_id"], ref["memory_id"]),
                )
            for rec in case_data.get("memory_recurrences", []):
                conn.execute(
                    """INSERT INTO memory_recurrences (
                       id, user_id, memory_id, frequency, interval_value, weekdays_json,
                       day_of_month, start_date, end_date, timezone
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (rec["id"], user_id, rec["memory_id"], rec["frequency"],
                     rec.get("interval_value", 1), rec.get("weekdays_json"),
                     rec.get("day_of_month"), rec["start_date"], rec.get("end_date"),
                     rec.get("timezone", "Asia/Taipei")),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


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


def db_commit_correction(
    db_path: str | None, user_id: str, draft: dict, request_id: str,
    search_data: dict, now_str: str, simulate_failure_step: str | None = None
):
    if draft.get("user_id") != user_id:
        raise ValueError("找不到預覽草稿。")
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            already_done = conn.execute(
                """SELECT r.* FROM revisions AS r
                   INNER JOIN users AS u ON u.id = r.user_id
                   WHERE r.user_id = ? AND r.request_id = ? AND u.is_active = 1""",
                (user_id, request_id),
            ).fetchone()
            if already_done:
                return {
                    "status": "idempotent_replay",
                    "request_id": request_id,
                    "message": "此 request_id 已完成提交，直接返回原結果（未重複寫入）",
                    "revision": dict(already_done),
                }
            cur_mem = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
                (user_id, draft["target"]["memory_id"]),
            ).fetchone()
            expected = draft["target"]
            if (not cur_mem or cur_mem["version"] != expected["expected_version"]
                    or cur_mem["status"] != expected.get("expected_status", "current")
                    or cur_mem["value"] != draft["before"]["value"]):
                raise VersionConflict("目標記憶已改變，請重新產生預覽。")
            if draft.get("check_all_refs"):
                actual = {(r["claim_id"], r["version"]) for r in conn.execute(
                    """SELECT nc.claim_id, nc.version FROM note_claims nc JOIN claim_sources cs
                       ON cs.user_id=nc.user_id AND cs.claim_id=nc.claim_id
                       WHERE cs.user_id=? AND cs.memory_id=?""", (user_id, cur_mem["id"]))}
                reviewed = {(c["claim_id"], c["expected_version"]) for c in draft["claims"]}
                if actual != reviewed:
                    raise VersionConflict("引用的筆記已改變，請重新產生預覽。")

            last_conv = conn.execute(
                """SELECT c.id FROM conversations AS c
                   INNER JOIN users AS u ON u.id = c.user_id
                   WHERE c.user_id = ? AND u.is_active = 1
                   ORDER BY c.started_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
            session_id = last_conv["id"] if last_conv else f"{user_id}:S01"
            conn.execute(
                "INSERT OR IGNORE INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
                (session_id, user_id, now_str),
            )
            correction_message_id = "U_CORR_" + uuid.uuid4().hex
            conn.execute(
                """INSERT INTO messages
                   (id, user_id, session_id, role, text, sent_at)
                   VALUES (?, ?, ?, 'user', ?, ?)""",
                (correction_message_id, user_id, session_id, draft["correction_text"], now_str),
            )

            operation = draft["operation"]
            if operation == "successor":
                draft = {**draft, "after": {**draft["after"], "valid_from": successor_start(
                    draft["after"]["valid_from"], cur_mem["valid_from"], observed=now_str)}}
            if draft.get("persistent"):
                pending = conn.execute(
                    "SELECT 1 FROM correction_drafts WHERE user_id=? AND preview_id=?",
                    (user_id, draft["preview_id"]),
                ).fetchone()
                if not pending:
                    raise VersionConflict("草稿已取消或更新。")
            saved_notes = set()
            for claim in draft["claims"]:
                if claim["decision"] == "rewrite" and claim["note_id"] not in saved_notes:
                    _archive_note(conn, user_id, claim["note_id"])
                    saved_notes.add(claim["note_id"])
            new_memory_id = cur_mem["id"]
            if operation == "reword":
                pass
            elif operation == "direct_overwrite_B":
                conn.execute(
                    """UPDATE memories SET subject_id = ?, value = ?, valid_from = ?, recorded_at = ?
                       WHERE id = ? AND user_id = ?""",
                    (draft["after"]["subject_id"], draft["after"]["value"],
                     draft["after"]["valid_from"], now_str, cur_mem["id"], user_id),
                )
                conn.execute(
                    """UPDATE memory_search
                       SET search_text = ?, text_hash = ?, tokens_json = ?, vector_json = ?,
                           embedding_model = ?, dimension = ?, prep_version = ?
                       WHERE memory_id = ? AND user_id = ?""",
                    (search_data["search_text"], search_data["text_hash"],
                     search_data["tokens_json"], search_data["vector_json"],
                     search_data["embedding_model"], search_data["dimension"],
                     search_data.get("prep_version", "legacy"), cur_mem["id"], user_id),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO memory_sources
                       (user_id, memory_id, message_id) VALUES (?, ?, ?)""",
                    (user_id, cur_mem["id"], correction_message_id),
                )
            else:
                if operation == "correct":
                    conn.execute(
                        "UPDATE memories SET status = 'corrected' WHERE id = ? AND user_id = ?",
                        (cur_mem["id"], user_id),
                    )
                elif operation == "successor":
                    conn.execute(
                        """UPDATE memories SET status = 'historical', valid_to = ?
                           WHERE id = ? AND user_id = ?""",
                        (draft["after"]["valid_from"], cur_mem["id"], user_id),
                    )

                next_version = int(cur_mem["version"]) + 1
                prefix = cur_mem["id"].split("_v")[0]
                new_memory_id = f"{prefix}_v{next_version}"
                conn.execute(
                    """INSERT INTO memories (
                       id, user_id, logical_id, version, topic_id, subject_id, event_id,
                       relation, value, modality, status, valid_from, valid_to, recorded_at, temporal_scope
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
                    (new_memory_id, user_id, cur_mem["logical_id"], next_version,
                     cur_mem["topic_id"], draft["after"]["subject_id"], cur_mem["event_id"],
                     draft["after"]["relation"], draft["after"]["value"],
                     draft["after"]["modality"], draft["after"]["valid_from"], now_str, cur_mem["temporal_scope"]),
                )
                if simulate_failure_step == "after_memory_insert":
                    raise RuntimeError("SIMULATED_FAILURE: 記憶寫入後模擬中斷，測試交易回滾")
                conn.execute(
                    """INSERT INTO memory_search (
                       user_id, memory_id, search_text, text_hash, tokens_json, vector_json,
                       embedding_model, dimension, prep_version
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, new_memory_id, search_data["search_text"],
                     search_data["text_hash"], search_data["tokens_json"],
                     search_data["vector_json"],
                     search_data.get("embedding_model", "mock-8d"), search_data["dimension"],
                     search_data.get("prep_version", "legacy")),
                )
                conn.execute(
                    "INSERT INTO memory_sources (user_id, memory_id, message_id) VALUES (?, ?, ?)",
                    (user_id, new_memory_id, correction_message_id),
                )
                if draft.get("recurrence"):
                    _store_recurrence(conn, user_id, new_memory_id, draft["recurrence"])
                elif not draft.get("stop_recurrence"):
                    # 地點或措辭更正不應改變原週期的起算點。
                    rules = conn.execute(
                        "SELECT * FROM memory_recurrences WHERE user_id=? AND memory_id=?",
                        (user_id, cur_mem["id"])).fetchall()
                    for rule in rules:
                        copy_rule = dict(rule)
                        if rule["weekdays_json"]:
                            copy_rule["weekdays"] = json.loads(rule["weekdays_json"])
                        _store_recurrence(conn, user_id, new_memory_id, copy_rule)

            if operation != "reword":
                for source_id in draft.get("research_source_ids", []):
                    inserted = conn.execute(
                        """INSERT OR IGNORE INTO memory_sources (user_id,memory_id,message_id)
                           SELECT user_id,?,id FROM messages WHERE user_id=? AND id=? AND role='user'""",
                        (new_memory_id, user_id, source_id),
                    )
                    if inserted.rowcount == 0 and not conn.execute(
                        "SELECT 1 FROM memory_sources WHERE user_id=? AND memory_id=? AND message_id=?",
                        (user_id, new_memory_id, source_id),
                    ).fetchone():
                        raise ValueError("修正計畫的原始來源不存在。")

            if simulate_failure_step == "before_claims_update":
                raise RuntimeError("SIMULATED_FAILURE: 搜尋列寫入後、筆記更新前模擬例外")
            updated_count = 0
            for claim in draft["claims"]:
                rewrite = claim["decision"] == "rewrite"
                relink = (
                    new_memory_id != cur_mem["id"]
                    and (claim.get("reference") == "updated" or (rewrite and "reference" not in claim))
                )
                if not (rewrite or relink):
                    continue
                if claim["note_id"] not in saved_notes:
                    _archive_note(conn, user_id, claim["note_id"])
                    saved_notes.add(claim["note_id"])
                changed = conn.execute(
                    """UPDATE note_claims SET sentence = COALESCE(?, sentence), version = version + 1
                       WHERE claim_id = ? AND version = ? AND user_id = ?""",
                    (claim["after_sentence"] if rewrite else None, claim["claim_id"],
                     claim["expected_version"], user_id),
                )
                if changed.rowcount != 1:
                    raise VersionConflict("筆記句子已改變，請重新產生預覽。")
                conn.execute("UPDATE notes SET revision=revision+1 WHERE user_id=? AND note_id=?",
                             (user_id, claim["note_id"]))
                updated_count += 1
                if relink:
                    conn.execute(
                        """UPDATE claim_sources SET memory_id = ?
                           WHERE claim_id = ? AND memory_id = ? AND user_id = ?""",
                        (new_memory_id, claim["claim_id"], cur_mem["id"], user_id),
                    )

            conn.execute(
                """INSERT INTO revisions
                   (user_id, request_id, before_json, after_json, reason, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, request_id, json.dumps(draft["before"], ensure_ascii=False),
                 json.dumps({**draft["after"], "new_memory_id": new_memory_id,
                             "preview_id": draft["preview_id"],
                             "method": draft["method"]}, ensure_ascii=False),
                 draft["reason"], now_str),
            )
            if draft.get("persistent"):
                conn.execute("DELETE FROM correction_drafts WHERE user_id=? AND preview_id=?",
                             (user_id, draft["preview_id"]))
            conn.commit()
            return {
                "status": "committed",
                "request_id": request_id,
                "new_memory_id": new_memory_id,
                "updated_claims_count": updated_count,
            }
        except Exception:
            conn.rollback()
            raise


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
            f"""SELECT m.id, m.session_id, m.text, m.sent_at, COALESCE(f.attempts,0) AS attempts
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


def db_extraction_context(db_path: str, user_id: str, message: dict, *, with_ids=False) -> list:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT id,text FROM messages WHERE user_id=? AND session_id=?
               AND (sent_at<? OR (sent_at=? AND rowid<(SELECT rowid FROM messages WHERE user_id=? AND id=?)))
               AND role='user' AND id NOT GLOB 'U_CORR_*' ORDER BY sent_at DESC,rowid DESC LIMIT 4""",
            (user_id, message["session_id"], message["sent_at"],
             message["sent_at"], user_id, message["id"])).fetchall()
    return [dict(row) for row in reversed(rows)] if with_ids else [row["text"][:220] for row in reversed(rows)]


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


def db_find_current_memories(db_path: str | None, user_id: str, subject_id: str,
                             event_id: str, relation: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status = 'current'
                 AND m.subject_id = ? AND m.event_id = ? AND m.relation = ?
               ORDER BY m.recorded_at""",
            (user_id, subject_id, event_id, relation),
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_memory(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM memories WHERE user_id = ? AND id = ?", (user_id, memory_id)
        ).fetchone()
        return dict(row) if row else None


def db_list_memories(db_path: str | None, user_id: str) -> list[dict]:
    """列出指定使用者的所有記憶版本，並附上各筆記憶的聊天來源。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*
               FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1
               ORDER BY m.recorded_at DESC, m.logical_id, m.version DESC""",
            (user_id,),
        ).fetchall()
        memories = [dict(row) for row in rows]
        if not memories:
            return []
        sources = conn.execute(
            """SELECT ms.memory_id, ms.message_id, ms.quote,
                      msg.role, msg.text AS message_text, msg.sent_at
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


def db_record_tool_source(db_path: str, user_id: str, text: str, sent_at: str) -> str:
    """記錄聊天代理收到的使用者原話，讓重試能重用同一條來源。"""
    session_id = f"{user_id}:tool-sources"
    day = local_instant(sent_at).date().isoformat()
    digest = hashlib.sha256(f"{user_id}\0{day}\0{text}".encode()).hexdigest()
    message_id = "U_CORR_TOOL_" + digest
    with get_connection(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO conversations(id,user_id,started_at) VALUES (?,?,?)",
                     (session_id, user_id, sent_at))
        conn.execute("INSERT OR IGNORE INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,'user',?,?)",
                     (message_id, user_id, session_id, text, sent_at))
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


def _sync_review_claims(conn, user_id: str, old, new: dict, mode: str) -> None:
    """只安全改寫可定位的生成敘述。複合句可從原頁提出模型修正。"""
    rows = conn.execute(
        """SELECT nc.*, n.event_date,
                 (SELECT COUNT(*) FROM claim_sources s WHERE s.claim_id=nc.claim_id
                  AND s.user_id=nc.user_id AND s.memory_id IS NOT NULL) AS memory_count
           FROM note_claims nc JOIN claim_sources cs ON cs.claim_id=nc.claim_id AND cs.user_id=nc.user_id
           JOIN notes n ON n.note_id=nc.note_id AND n.user_id=nc.user_id
           WHERE nc.user_id=? AND cs.memory_id=? AND nc.origin='generated'""", (user_id, old["id"])).fetchall()
    for claim in rows:
        note_id = claim["note_id"]
        if mode == "successor" and note_id.startswith("TOPIC_") and local_instant(new["valid_from"]) > reference_time():
            continue
        if (mode == "successor" and note_id.startswith("DIARY_") and claim["event_date"]
                and claim["event_date"] < new["valid_from"][:10]):
            continue
        sentence = claim["sentence"]
        if old["subject_id"] == new["subject_id"] and old["value"] and sentence.count(old["value"]) == 1:
            rewritten = sentence.replace(old["value"], new["value"], 1)
        elif claim["memory_count"] == 1:
            who = "我" if new["subject_id"] == "使用者" else new["subject_id"]
            modality = "" if new["modality"] == "已確定" else f"（{new['modality']}）"
            rewritten = f"{who}的{new['relation']}是{new['value']}{modality}。"
        else:
            continue
        _archive_note(conn, user_id, note_id)
        conn.execute("UPDATE note_claims SET sentence=?,version=version+1 WHERE user_id=? AND claim_id=?",
                     (rewritten, user_id, claim["claim_id"]))
        conn.execute("UPDATE claim_sources SET memory_id=? WHERE user_id=? AND claim_id=? AND memory_id=?",
                     (new["id"], user_id, claim["claim_id"], old["id"]))
        conn.execute("UPDATE notes SET revision=revision+1 WHERE user_id=? AND note_id=?", (user_id, note_id))


def db_replace_memory_version(db_path: str | None, user_id: str, old_memory_id: str,
                              new_memory: dict, search_record: dict,
                              sources: list[dict] | None = None, mode: str = "successor", *,
                              review_resolution: tuple | None = None) -> dict:
    """單一交易：新增同 logical_id 的下一個版本。

    mode="successor"（狀態改變）：舊版改為 historical 並設 valid_to，新版從 new_memory["valid_from"] 起生效。
    mode="correct"（理解錯誤）：舊版標為 corrected（檢索排除），新版沿用舊版的 valid_from，
        因為更正的是「當時就理解錯了」，不是之後才改變。
    """
    if mode not in ("successor", "correct"):
        raise ValueError("不支援的更新類型。")
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND m.status = 'current' AND u.is_active = 1""",
                (user_id, old_memory_id),
            ).fetchone()
            if not old:
                raise ValueError("找不到可更新的目前有效記憶。")
            version = old["version"] + 1
            if mode == "correct":
                new_memory = {**new_memory, "valid_from": old["valid_from"] or new_memory["valid_from"]}
                conn.execute(
                    "UPDATE memories SET status = 'corrected' WHERE user_id = ? AND id = ?",
                    (user_id, old_memory_id),
                )
            else:
                source_time = new_memory.get("effective_observed_at") or new_memory["recorded_at"]
                new_memory = {**new_memory, "valid_from": successor_start(
                    new_memory["valid_from"], old["valid_from"], observed=source_time)}
                conn.execute(
                    "UPDATE memories SET status = 'historical', valid_to = ? WHERE user_id = ? AND id = ?",
                    (new_memory["valid_from"], user_id, old_memory_id),
                )
            conn.execute(
                """INSERT INTO memories (
                   id, user_id, logical_id, version, topic_id, subject_id,
                   event_id, relation, value, modality, status, valid_from,
                   valid_to, recorded_at, temporal_scope
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
                (new_memory["id"], user_id, old["logical_id"], version, new_memory["topic_id"],
                 new_memory["subject_id"], new_memory["event_id"], new_memory["relation"],
                 new_memory["value"], new_memory["modality"], new_memory["valid_from"],
                 new_memory["recorded_at"], new_memory.get("temporal_scope", "未知")),
            )
            conn.execute(
                """INSERT INTO memory_search (
                   user_id, memory_id, search_text, text_hash, tokens_json,
                   vector_json, embedding_model, dimension, prep_version
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, new_memory["id"], search_record["search_text"],
                 search_record["text_hash"], search_record["tokens_json"],
                 search_record["vector_json"], search_record["embedding_model"],
                 search_record["dimension"], search_record["prep_version"]),
            )
            for src in sources or []:
                conn.execute(
                    "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, new_memory["id"], src["message_id"], src.get("quote")),
                )
            _store_recurrence(conn, user_id, new_memory["id"], new_memory.get("recurrence"))
            if review_resolution:
                _sync_review_claims(conn, user_id, old, new_memory, mode)
                _close_review(conn, user_id, *review_resolution, memory_id=new_memory["id"])
            conn.commit()
            return {**new_memory, "user_id": user_id, "logical_id": old["logical_id"],
                    "version": version, "status": "current", "valid_to": None}
        except Exception:
            conn.rollback()
            raise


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

def db_day_memories(db_path: str | None, user_id: str, day: str):
    """valid_from 落在該日（沒有 valid_from 則用 recorded_at 日期）且未被『理解錯誤』更正的記憶。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status != 'corrected'
               ORDER BY m.recorded_at, m.id""",
            (user_id,),
        ).fetchall()
        out = [dict(r) for r in rows
               if local_instant(r["valid_from"] or r["recorded_at"]).date().isoformat() == day]
        if out:
            src_rows = conn.execute(
                "SELECT memory_id, message_id, quote FROM memory_sources WHERE user_id = ? ORDER BY rowid",
                (user_id,),
            ).fetchall()
            by_mem: dict[str, list[dict]] = {}
            for s in src_rows:
                by_mem.setdefault(s["memory_id"], []).append({"message_id": s["message_id"], "quote": s["quote"]})
            for m in out:
                m["sources"] = by_mem.get(m["id"], [])
        return out


def db_user_messages_by_date_prefix(db_path: str | None, user_id: str, prefixes: list[str]):
    """sent_at 前 10 碼落在 prefixes 的使用者訊息（呼叫端再依時區精確篩選）。"""
    marks = ",".join("?" for _ in prefixes)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""SELECT m.id, m.text, m.sent_at FROM messages AS m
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
            """SELECT m.sent_at FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1""",
            (user_id,),
        ).fetchall()
        return [r["sent_at"] for r in rows]


def db_get_memories_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM memories WHERE user_id = ? AND id IN ({marks})", (user_id, *ids)
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_messages_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, role, text, sent_at FROM messages WHERE user_id = ? AND id IN ({marks})",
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


def db_reconcile_diary_sources(db_path, user_id, stored, memories, source_hash, known):
    """延後擷取只補能逐字證明的引用，保留手寫與歷史；與修正預覽共用版本鎖。"""
    note_id = stored["note"]["note_id"]
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        note = conn.execute("SELECT revision FROM notes WHERE user_id=? AND note_id=?", (user_id, note_id)).fetchone()
        if not note or note["revision"] != stored["entry"]["revision"]:
            raise VersionConflict("日記已改變，請重新載入。")
        changed = False
        for claim in stored["claims"]:
            if claim["origin"] == "manual":
                continue
            for memory in memories:
                if memory["id"] in claim["memory_ids"]:
                    continue
                live = conn.execute("SELECT status FROM memories WHERE user_id=? AND id=?", (user_id, memory["id"])).fetchone()
                if not live or live["status"] == "corrected":
                    raise VersionConflict("記憶已改變，請重新整理。")
                safe = any(s["message_id"] in claim["message_ids"] and s["quote"]
                           and s["quote"] in claim["sentence"] and memory["value"] in s["quote"]
                           and (memory["subject_id"] in s["quote"] or
                                memory["subject_id"] == "使用者" and s["quote"].startswith("我"))
                           for s in memory["sources"])
                if safe:
                    if not changed:
                        _archive_note(conn, user_id, note_id)
                    conn.execute("INSERT OR IGNORE INTO claim_sources(user_id,claim_id,memory_id) VALUES (?,?,?)",
                                 (user_id, claim["claim_id"], memory["id"]))
                    conn.execute("UPDATE note_claims SET version=version+1 WHERE user_id=? AND claim_id=?",
                                 (user_id, claim["claim_id"]))
                    changed = True
        conn.execute("UPDATE notes SET revision=revision+?,source_hash=COALESCE(?,source_hash),source_manifest=? WHERE user_id=? AND note_id=?",
                     (int(changed), source_hash, json.dumps(sorted(known) +
                      [row for row in json.loads(stored["entry"]["source_manifest"]) if len(row)>2]), user_id, note_id))


def db_list_diary_entries(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT event_date AS entry_date, generated_at, revision FROM notes
               WHERE user_id=? AND topic_id='DIARY' AND generated_at IS NOT NULL
               ORDER BY event_date DESC""", (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def db_related_diaries(db_path, user_id, entry_date):
    with get_connection(db_path) as conn:
        return [dict(row) for row in conn.execute(
            """WITH events AS (
                   SELECT DISTINCT m.event_id FROM note_claims nc
                   JOIN claim_sources cs USING (user_id,claim_id)
                   JOIN memories m ON m.user_id=cs.user_id AND m.id=cs.memory_id
                   WHERE nc.user_id=? AND nc.note_id=? AND m.event_id!='GENERAL'
               )
               SELECT DISTINCT n.title,n.event_date AS date FROM notes n
               JOIN note_claims nc USING (user_id,note_id)
               JOIN claim_sources cs USING (user_id,claim_id)
               JOIN memories m ON m.user_id=cs.user_id AND m.id=cs.memory_id
               WHERE n.user_id=? AND n.topic_id='DIARY' AND n.event_date!=?
                 AND m.event_id IN (SELECT event_id FROM events)
               ORDER BY n.event_date DESC LIMIT 5""", (user_id, f"DIARY_{entry_date}", user_id, entry_date))]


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


def db_topic_claims(db_path: str, user_id: str, *, materialize: bool = False) -> list[dict]:
    """用相同 note_claims 保存個人紀錄的可修正句子，依記憶主題與人物閱讀。"""
    with get_connection(db_path) as conn:
        if materialize:
            conn.execute("BEGIN IMMEDIATE")
        point = reference_time()
        rows = conn.execute("SELECT * FROM memories WHERE user_id=? AND status!='corrected' ORDER BY recorded_at,logical_id",
                            (user_id,)).fetchall()
        active = {row["id"]: row for row in rows if active_at(row, point)}
        if materialize:
            for mem in active.values():
                group = mem["event_id"] if mem["event_id"] != "GENERAL" else mem["topic_id"]
                note_id = "TOPIC_" + hashlib.sha256(group.encode()).hexdigest()[:24]
                claim_id = "TC_" + hashlib.sha256(mem["logical_id"].encode()).hexdigest()[:24]
                conn.execute(
                    "INSERT OR IGNORE INTO notes(note_id,user_id,topic_id,title) VALUES (?,?,'TOPIC',?)",
                    (note_id, user_id, group))
                old_ref = conn.execute(
                    """SELECT cs.memory_id,m.status FROM claim_sources cs
                       JOIN memories m ON m.user_id=cs.user_id AND m.id=cs.memory_id
                       WHERE cs.user_id=? AND cs.claim_id=?""", (user_id, claim_id)).fetchone()
                if old_ref and old_ref["memory_id"] == mem["id"]:
                    continue
                if old_ref:
                    _archive_note(conn, user_id, note_id)
                    conn.execute("DELETE FROM claim_sources WHERE user_id=? AND claim_id=?", (user_id, claim_id))
                number = conn.execute("SELECT COALESCE(MAX(sentence_no),0)+1 FROM note_claims WHERE user_id=? AND note_id=?",
                                      (user_id,note_id)).fetchone()[0]
                who = "我" if mem["subject_id"] == "使用者" else mem["subject_id"]
                qualifier = "" if mem["modality"] == "已確定" else f"（{mem['modality']}）"
                relation = mem["relation"]
                val = mem["value"]
                event_id = mem["event_id"] or "GENERAL"
                event_name = "" if event_id == "GENERAL" or event_id.startswith("EVENT_") else event_id.split("@")[0]
                if relation in {"喜歡", "不喜歡", "習慣", "偏好", "常喝", "平時喝", "想學", "正在學", "想購買"}:
                    sentence = f"{who}{relation}{val}{qualifier}。"
                elif relation in {"關係", "人物關係", "與使用者的關係", "身分", "身份", "人物身份", "人物身分"} and mem["subject_id"] != "使用者":
                    clean_val = val.removeprefix("使用者的").removeprefix("我的")
                    sentence = f"{who}是我的{clean_val}{qualifier}。"
                elif relation in {"認識時間", "認識多久"} and mem["subject_id"] != "使用者":
                    sentence = f"我和{who}認識{val}了{qualifier}。"
                elif relation in {"互動習慣", "日常互動", "相處習慣"} and mem["subject_id"] != "使用者":
                    clean_val = val.removeprefix("平常")
                    sentence = f"我和{who}平常{clean_val}{qualifier}。"
                elif relation in {"同行人物", "同行者", "參與者"} and mem["subject_id"] != "使用者":
                    sentence = f"我和{who}一起{event_name}{qualifier}。" if event_name else f"{who}與我同行{qualifier}。"
                elif relation in {"查詢事項", "意向", "待辦事項"} and mem["subject_id"] != "使用者" and re.match(r"^(?:會|晚點|要去|想|打算|準備)", val):
                    sentence = f"{who}{val}{qualifier}。"
                elif relation == "飲品選擇":
                    sentence = f"{who}點了{val}{qualifier}。"
                elif relation in {"購買意向", "購買目標"} and who == "我":
                    sentence = f"我{val}{qualifier}。" if re.match(r"^(?:想|打算|希望|計畫|準備)", val) else f"我想買{val}{qualifier}。"
                elif relation == "場所評價":
                    sentence = f"{who}覺得{val}{qualifier}。"
                elif event_name and event_name not in relation and event_name not in val and val not in event_name:
                    if relation in {"活動時間", "學習頻率"}:
                        sentence = f"{who}{val}會去{event_name}{qualifier}。"
                    elif relation in {"學習進度", "持續時間"}:
                        sentence = f"{who}{event_name}{val}{qualifier}。"
                    elif relation in {"未來計畫日期", "活動日期"}:
                        sentence = f"{who}預計在{val}{event_name}{qualifier}。"
                    elif re.search(r"價格|票價|費用", relation):
                        clean_rel = relation.removesuffix("確認")
                        sentence = f"{event_name}的{clean_rel}為{val}{qualifier}。"
                    else:
                        sentence = f"{who}在{event_name}的{relation}是{val}{qualifier}。"
                elif who == "我" and re.match(r"^(?:想|希望|每個?星期|每週|每天|平常|平時|最近)", val):
                    sentence = f"我{val}{qualifier}。"
                else:
                    sentence = f"{who}的{relation}是{val}{qualifier}。"
                conn.execute(
                    """INSERT INTO note_claims (claim_id,user_id,note_id,paragraph_no,sentence_no,sentence)
                       VALUES (?,?,?,1,?,?)
                       ON CONFLICT(claim_id,user_id) DO UPDATE SET sentence=excluded.sentence,version=version+1""",
                    (claim_id,user_id,note_id,number,sentence))
                conn.execute("INSERT INTO claim_sources (user_id,claim_id,memory_id) VALUES (?,?,?)",
                             (user_id,claim_id,mem["id"]))
                conn.execute("UPDATE notes SET revision=revision+1 WHERE user_id=? AND note_id=?",
                             (user_id,note_id))
        return [dict(row) for row in conn.execute(
            """SELECT n.title,n.note_id,nc.claim_id,nc.sentence,nc.version,nc.origin,cs.memory_id
               FROM notes n JOIN note_claims nc ON nc.note_id=n.note_id AND nc.user_id=n.user_id
               JOIN claim_sources cs ON cs.claim_id=nc.claim_id AND cs.user_id=nc.user_id
               WHERE n.user_id=? AND n.topic_id='TOPIC' ORDER BY n.title,nc.sentence_no""", (user_id,))
                if row["memory_id"] in active]


def db_topic_generation(db_path, user_id, note_id, fingerprint, claims=None, sentences=None):
    """主題段落沿用原句子與記憶；模型在交易外生成，提交重新核對版本及來源。"""
    with get_connection(db_path) as conn:
        if claims is None:
            row = conn.execute("SELECT source_hash FROM notes WHERE user_id=? AND note_id=?", (user_id,note_id)).fetchone()
            return bool(row and row["source_hash"] == fingerprint)
        conn.execute("BEGIN IMMEDIATE")
        for claim in claims:
            row = conn.execute("SELECT version,sentence FROM note_claims WHERE user_id=? AND claim_id=?",
                               (user_id,claim["claim_id"])).fetchone()
            mem = conn.execute("SELECT status FROM memories WHERE user_id=? AND id=?", (user_id,claim["memory_id"])).fetchone()
            if not row or row["version"] != claim["version"] or row["sentence"] != claim["sentence"] or not mem or mem["status"] != "current":
                raise VersionConflict("個人紀錄已更新，請重新整理。")
        _archive_note(conn,user_id,note_id)
        for claim, sentence in zip(claims,sentences):
            conn.execute("UPDATE note_claims SET sentence=?,version=version+1 WHERE user_id=? AND claim_id=?",
                         (sentence,user_id,claim["claim_id"]))
        conn.execute("UPDATE notes SET source_hash=?,generator='topics-supported-v1',revision=revision+1 WHERE user_id=? AND note_id=?",
                     (fingerprint,user_id,note_id))


def db_confirm_diary_facts(db_path: str, user_id: str, draft: dict, prepared: list, now: str) -> dict:
    """確認日記的新事實時重新核對手寫句及記憶，避免來源失效或覆蓋既有紀錄。"""
    request_id = draft["request_id"]
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        done = conn.execute("SELECT 1 FROM revisions WHERE user_id=? AND request_id=?",
                            (user_id, request_id)).fetchone()
        if done:
            return {"status": "idempotent_replay", "request_id": request_id}
        pending = conn.execute("SELECT 1 FROM correction_drafts WHERE user_id=? AND preview_id=?",
                               (user_id, draft["preview_id"])).fetchone()
        claim = conn.execute("SELECT * FROM note_claims WHERE user_id=? AND claim_id=?",
                             (user_id, draft["claim_id"])).fetchone()
        if not pending or not claim or claim["version"] != draft["version"] or claim["sentence"] != draft["sentence"]:
            raise VersionConflict("手寫句已改變，請重新預覽。")
        _archive_note(conn, user_id, claim["note_id"])
        session_id = f"{user_id}:journal"
        conn.execute("INSERT OR IGNORE INTO conversations(id,user_id,started_at) VALUES (?,?,?)",
                     (session_id, user_id, now))
        source_id = "U_CORR_" + uuid.uuid4().hex
        conn.execute("INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,'user',?,?)",
                     (source_id, user_id, session_id, claim["sentence"], now))
        ids = []
        reviews = []
        for memory, search, quote in prepared:
            existing = conn.execute(
                """SELECT id,value FROM memories WHERE user_id=? AND status='current'
                   AND subject_id=? AND event_id=? AND relation=? ORDER BY recorded_at,id""",
                (user_id, memory["subject_id"], memory["event_id"], memory["relation"])).fetchall()
            same = next((row for row in existing if row["value"] == memory["value"]), None)
            if existing and same is None:
                review_id = "REV_" + uuid.uuid4().hex
                candidate = {**memory, "message_id": source_id, "quote": quote,
                             "diary_claim": [claim["claim_id"], claim["version"] + 1]}
                _insert_review(conn, user_id, {
                    "id": review_id, "kind": "update_suspect", "existing_memory_id": existing[-1]["id"],
                    "source_message_id": source_id, "quote": quote, "created_at": now,
                    "candidate_json": json.dumps(candidate, ensure_ascii=False),
                    "question": f"手寫日記提到「{quote}」。原先記錄的是「{existing[-1]['value']}」。要如何處理？",
                })
                reviews.append(review_id)
                continue
            if same:
                mid = same["id"]
                conn.execute("INSERT OR IGNORE INTO memory_sources(user_id,memory_id,message_id,quote) VALUES (?,?,?,?)",
                             (user_id, mid, source_id, quote))
            else:
                mid = memory["id"]
                _insert_memory(conn, user_id, memory, search, [{"message_id": source_id, "quote": quote}])
            ids.append(mid)
            conn.execute("INSERT OR IGNORE INTO claim_sources(user_id,claim_id,memory_id) VALUES (?,?,?)",
                         (user_id, claim["claim_id"], mid))
        conn.execute("UPDATE note_claims SET version=version+1 WHERE user_id=? AND claim_id=?",
                     (user_id, claim["claim_id"]))
        conn.execute("UPDATE notes SET revision=revision+1 WHERE user_id=? AND note_id=?",
                     (user_id, claim["note_id"]))
        conn.execute(
            """INSERT INTO revisions (user_id,request_id,before_json,after_json,reason,recorded_at)
               VALUES (?,?,?,?,?,?)""",
            (user_id, request_id, "{}", json.dumps({"preview_id": draft["preview_id"], "memory_ids": ids,
                                                   "pending_reviews": reviews}),
             "使用者確認日記新事實", now))
        conn.execute("DELETE FROM correction_drafts WHERE user_id=? AND preview_id=?", (user_id, draft["preview_id"]))
        return {"status": "committed", "request_id": request_id, "memory_ids": ids, "pending_reviews": reviews}
