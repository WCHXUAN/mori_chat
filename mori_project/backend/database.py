# -*- coding: utf-8 -*-
"""
SQLite 資料存取與短交易模組 (對應提案「貳、一、(三) 資料表與來源模型」表 4 與「(十) 交易、版本與基本錯誤處理」)
完整實作 10 張必要資料表：
1. conversations       - 聊天次別與開始時間
2. messages            - 原始對話訊息（唯讀保存原文與修正說明）
3. memories            - 記憶版本、主體、事件、關係、值、語氣、狀態(current/historical/corrected)與有效期間(valid_from/valid_to)
4. memory_sources      - 記憶版本與原始訊息之多對多來源連結
5. notes               - 主題與日期筆記主表
6. note_claims         - 筆記內可選取的事實句單位 (含 paragraph_no, sentence_no, version)
7. claim_refs          - 事實句直接引用的記憶版本 (一層直接依賴檢查依據)
8. revisions           - 修改沿革與 request_id 唯一限制 (防止重複送出)
9. memory_search       - 記憶版本的搜尋文字模板、text_hash、分詞 tokens_json 與向量 vector_json
10. memory_recurrences - 每週或每月重複型事件的週期規則
"""

import sqlite3
import json
import hashlib
from pathlib import Path
from typing import Dict, Any, List, Optional

#聊天專用的資料表
CHAT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES conversations(id) ON DELETE CASCADE
);
"""

SCHEMA_SQL = CHAT_SCHEMA_SQL + """
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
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
    UNIQUE(logical_id, version)
);

CREATE TABLE IF NOT EXISTS memory_sources (
    memory_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    PRIMARY KEY (memory_id, message_id),
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notes (
    note_id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL,
    title TEXT NOT NULL,
    event_date TEXT DEFAULT '2026-04-10'
);

CREATE TABLE IF NOT EXISTS note_claims (
    claim_id TEXT PRIMARY KEY,
    note_id TEXT NOT NULL,
    paragraph_no INTEGER NOT NULL,
    sentence_no INTEGER NOT NULL,
    sentence TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(note_id, paragraph_no, sentence_no),
    FOREIGN KEY (note_id) REFERENCES notes(note_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claim_refs (
    claim_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    PRIMARY KEY (claim_id, memory_id),
    FOREIGN KEY (claim_id) REFERENCES note_claims(claim_id) ON DELETE CASCADE,
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS revisions (
    request_id TEXT PRIMARY KEY,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_search (
    memory_id TEXT PRIMARY KEY,
    search_text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    tokens_json TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    prep_version TEXT NOT NULL,
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_recurrences (
    id TEXT PRIMARY KEY,
    memory_id TEXT NOT NULL,
    frequency TEXT NOT NULL CHECK(frequency IN ('WEEKLY', 'MONTHLY')),
    interval_value INTEGER NOT NULL DEFAULT 1,
    weekdays_json TEXT,
    day_of_month INTEGER,
    start_date TEXT NOT NULL,
    end_date TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
"""


def get_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str, *, schema: str = SCHEMA_SQL) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(schema)


def compute_text_hash(search_text: str) -> str:
    return "sha256_" + hashlib.sha256(search_text.encode("utf-8")).hexdigest()[:16]


def build_search_text(mem: Dict[str, Any]) -> str:
    return (
        f"人物：{mem['subject_id']}；事件：{mem['event_id']}；"
        f"關係：{mem['relation']}；值：{mem['value']}；語氣：{mem.get('modality', '已確定')}"
    )


def export_snapshot(db_path: str) -> Dict[str, List[Dict[str, Any]]]:
    """讀取全部 10 張資料表的完整狀態，供前端或實驗評分核對"""
    tables = [
        "conversations", "messages", "memories", "memory_sources",
        "notes", "note_claims", "claim_refs", "revisions",
        "memory_search", "memory_recurrences"
    ]
    result = {}
    with get_connection(db_path) as conn:
        for t in tables:
            rows = conn.execute(f"SELECT * FROM {t}").fetchall()
            result[t] = [dict(r) for r in rows]
    return result
