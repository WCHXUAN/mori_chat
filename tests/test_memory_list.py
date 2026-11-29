# -*- coding: utf-8 -*-
"""列出使用者所有記憶 API 資料層測試。"""
import os
import tempfile
import unittest

from backend.database import db_list_memories, get_connection, init_db


class TestListMemories(unittest.TestCase):
    def setUp(self):
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        init_db(self.db)
        with get_connection(self.db) as conn:
            conn.execute(
                "INSERT INTO users (id,email,display_name,password_hash,created_at) VALUES (?,?,?,?,?)",
                ("u1", "u1@example.test", "U1", "hash", "2026-01-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO conversations (id,user_id,started_at) VALUES (?,?,?)",
                ("c1", "u1", "2026-01-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO messages (id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)",
                ("msg1", "u1", "c1", "user", "我喜歡美式咖啡", "2026-01-01T00:00:00Z"),
            )
            conn.execute(
                """INSERT INTO memories (id,user_id,logical_id,version,topic_id,subject_id,event_id,
                   relation,value,modality,status,valid_from,valid_to,recorded_at,temporal_scope)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("m1", "u1", "l1", 1, "偏好", "使用者", "咖啡", "喜歡", "美式咖啡",
                 "已確定", "current", None, None, "2026-01-01T00:00:00Z", "長期"),
            )
            conn.execute(
                "INSERT INTO memory_sources (user_id,memory_id,message_id,quote) VALUES (?,?,?,?)",
                ("u1", "m1", "msg1", "我喜歡美式咖啡"),
            )
            # 另一個帳號的記憶不得出現在結果中。
            conn.execute(
                "INSERT INTO users (id,email,display_name,password_hash,created_at) VALUES (?,?,?,?,?)",
                ("u2", "u2@example.test", "U2", "hash", "2026-01-01T00:00:00Z"),
            )
            conn.execute(
                """INSERT INTO memories (id,user_id,logical_id,version,topic_id,subject_id,event_id,
                   relation,value,modality,status,valid_from,valid_to,recorded_at,temporal_scope)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("m2", "u2", "l2", 1, "偏好", "使用者", "茶", "喜歡", "綠茶",
                 "已確定", "current", None, None, "2026-01-01T00:00:00Z", "長期"),
            )

    def tearDown(self):
        os.unlink(self.db)

    def test_lists_all_user_memories_with_sources_and_tenant_isolation(self):
        rows = db_list_memories(self.db, "u1")
        self.assertEqual([row["id"] for row in rows], ["m1"])
        self.assertEqual(rows[0]["sources"][0]["message_id"], "msg1")
        self.assertEqual(rows[0]["sources"][0]["quote"], "我喜歡美式咖啡")
        self.assertEqual(db_list_memories(self.db, "unknown"), [])


if __name__ == "__main__":
    unittest.main()
