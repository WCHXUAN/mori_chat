# -*- coding: utf-8 -*-
"""Mori 單一 SQLite 資料庫與資料存取層。

所有帳號、Session、聊天、記憶、筆記與修訂資料都放在同一個資料庫檔案。
資料表皆以 user_id 作為租戶範圍；跨表關聯使用 (record_id, user_id)，
避免不同使用者以猜測到的 ID 讀取或關聯彼此的資料。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
import uuid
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
    PRIMARY KEY (claim_id, user_id),
    UNIQUE (user_id, note_id, paragraph_no, sentence_no),
    FOREIGN KEY (note_id, user_id)
        REFERENCES notes(note_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claim_refs (
    user_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    PRIMARY KEY (user_id, claim_id, memory_id),
    FOREIGN KEY (claim_id, user_id)
        REFERENCES note_claims(claim_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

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
"""

# 舊程式相容名稱；聊天資料表不再使用另一個 DB。
CHAT_SCHEMA_SQL = SCHEMA_SQL

_USER_TABLES = (
    "conversations", "messages", "memories", "memory_sources", "notes",
    "note_claims", "claim_refs", "revisions", "memory_search",
    "memory_recurrences",
)


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """建立唯一資料庫的連線。呼叫端不得自行 sqlite3.connect。"""
    path = db_path or DEFAULT_DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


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


def init_db(db_path: str | None = None, *, schema: str | None = None) -> None:
    """初始化單一 DB。先 users，再 sessions，再建立所有 user_id 業務資料表。"""
    with get_connection(db_path) as conn:
        _execute_script(conn, AUTH_SCHEMA_SQL)
        _migrate_user_columns(conn)
        _execute_script(conn, SCHEMA_SQL)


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

def db_load_chat_messages(db_path: str | None, user_id: str, session_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.id, m.session_id, m.role, m.text, m.sent_at
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.session_id = ? AND u.is_active = 1
               ORDER BY m.sent_at, CASE m.role WHEN 'user' THEN 0 ELSE 1 END, m.id""",
            (user_id, session_id),
        ).fetchall()
        return [dict(row) for row in rows]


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
        return messages




def db_store_memory(db_path: str | None, user_id: str, memory: dict,
                    search_record: dict) -> dict:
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
            conn.execute(
                """INSERT INTO memories (
                   id, user_id, logical_id, version, topic_id, subject_id,
                   event_id, relation, value, modality, status, valid_from,
                   valid_to, recorded_at
                   ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?)""",
                (memory["id"], user_id, memory["logical_id"], memory["topic_id"],
                 memory["subject_id"], memory["event_id"], memory["relation"],
                 memory["value"], memory["modality"], memory["valid_from"],
                 memory["recorded_at"]),
            )
            conn.execute(
                """INSERT INTO memory_search (
                   user_id, memory_id, search_text, text_hash, tokens_json,
                   vector_json, embedding_model, dimension, prep_version
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, memory["id"], search_record["search_text"],
                 search_record["text_hash"], search_record["tokens_json"],
                 search_record["vector_json"], search_record["embedding_model"],
                 search_record["dimension"], search_record["prep_version"]),
            )
            conn.commit()
            return {**memory, "user_id": user_id, "version": 1,
                    "status": "current", "valid_to": None}
        except Exception:
            conn.rollback()
            raise


def db_fetch_memory_search_rows(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*, ms.search_text, ms.text_hash, ms.tokens_json, ms.vector_json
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
                "claim_refs", "note_claims", "notes", "memory_recurrences",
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
                    "INSERT INTO claim_refs (user_id, claim_id, memory_id) VALUES (?, ?, ?)",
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
            """SELECT cr.memory_id FROM claim_refs AS cr
               INNER JOIN users AS u ON u.id = cr.user_id
               WHERE cr.user_id = ? AND cr.claim_id = ? AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchall()
        if not refs:
            return dict(claim), [], None, []
        selected_id = target_memory_id or refs[0]["memory_id"]
        target = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
            (user_id, selected_id),
        ).fetchone()
        if not target and selected_id != refs[0]["memory_id"]:
            target = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
                (user_id, refs[0]["memory_id"]),
            ).fetchone()
        direct = []
        if target:
            direct = conn.execute(
                """SELECT nc.* FROM note_claims AS nc
                   INNER JOIN claim_refs AS cr
                     ON nc.claim_id = cr.claim_id AND nc.user_id = cr.user_id
                   INNER JOIN users AS u ON u.id = nc.user_id
                   WHERE nc.user_id = ? AND cr.memory_id = ? AND u.is_active = 1
                   ORDER BY nc.note_id, nc.paragraph_no, nc.sentence_no LIMIT 4""",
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
            if not cur_mem or cur_mem["version"] != draft["target"]["expected_version"]:
                raise RuntimeError("VERSION_CONFLICT: 目標記憶版本已改變，請重新產生預覽")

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
            correction_message_id = "U_CORR_" + uuid.uuid4().hex[:6].upper()
            conn.execute(
                """INSERT INTO messages
                   (id, user_id, session_id, role, text, sent_at)
                   VALUES (?, ?, ?, 'user', ?, ?)""",
                (correction_message_id, user_id, session_id, draft["correction_text"], now_str),
            )

            operation = draft["operation"]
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
                       SET search_text = ?, text_hash = ?, tokens_json = ?, vector_json = ?
                       WHERE memory_id = ? AND user_id = ?""",
                    (search_data["search_text"], search_data["text_hash"],
                     search_data["tokens_json"], search_data["vector_json"],
                     cur_mem["id"], user_id),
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
                       relation, value, modality, status, valid_from, valid_to, recorded_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?)""",
                    (new_memory_id, user_id, cur_mem["logical_id"], next_version,
                     cur_mem["topic_id"], draft["after"]["subject_id"], cur_mem["event_id"],
                     draft["after"]["relation"], draft["after"]["value"],
                     draft["after"]["modality"], draft["after"]["valid_from"], now_str),
                )
                if simulate_failure_step == "after_memory_insert":
                    raise RuntimeError("SIMULATED_FAILURE: 記憶寫入後模擬中斷，測試交易回滾")
                conn.execute(
                    """INSERT INTO memory_search (
                       user_id, memory_id, search_text, text_hash, tokens_json, vector_json,
                       embedding_model, dimension, prep_version
                       ) VALUES (?, ?, ?, ?, ?, ?, 'text-embedding-3-small', ?, 'jieba-v1')""",
                    (user_id, new_memory_id, search_data["search_text"],
                     search_data["text_hash"], search_data["tokens_json"],
                     search_data["vector_json"], search_data["dimension"]),
                )
                conn.execute(
                    "INSERT INTO memory_sources (user_id, memory_id, message_id) VALUES (?, ?, ?)",
                    (user_id, new_memory_id, correction_message_id),
                )

            if simulate_failure_step == "before_claims_update":
                raise RuntimeError("SIMULATED_FAILURE: 搜尋列寫入後、筆記更新前模擬例外")
            updated_count = 0
            for claim in draft["claims"]:
                if claim["decision"] != "rewrite":
                    continue
                conn.execute(
                    """UPDATE note_claims SET sentence = ?, version = version + 1
                       WHERE claim_id = ? AND version = ? AND user_id = ?""",
                    (claim["after_sentence"], claim["claim_id"],
                     claim["expected_version"], user_id),
                )
                updated_count += 1
                if new_memory_id != cur_mem["id"]:
                    conn.execute(
                        """UPDATE claim_refs SET memory_id = ?
                           WHERE claim_id = ? AND memory_id = ? AND user_id = ?""",
                        (new_memory_id, claim["claim_id"], cur_mem["id"], user_id),
                    )

            conn.execute(
                """INSERT INTO revisions
                   (user_id, request_id, before_json, after_json, reason, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, request_id, json.dumps(draft["before"], ensure_ascii=False),
                 json.dumps({**draft["after"], "new_memory_id": new_memory_id,
                             "method": draft["method"]}, ensure_ascii=False),
                 draft["reason"], now_str),
            )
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
