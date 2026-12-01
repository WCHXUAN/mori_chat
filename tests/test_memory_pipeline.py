# -*- coding: utf-8 -*-
"""批次擷取 → 長期記憶、保守合併、本地 embedding 的離線測試（不需 API Key，也不需 Ollama）。

    python -m unittest -v test_memory_pipeline
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from backend.memory import pipeline as mp
from backend.database import (
    db_insert_user, db_list_reviews, db_save_chat_turn, get_connection, init_db,
)
from backend.memory.embedding import (
    EmbeddingError, embedding_model_name, get_embedding, safe_embedding,
)
from backend.memory.retrieval import hybrid_search

SESSION = "S1"


def fact(value="美式咖啡", relation="喜歡", subject="我", event=None, modality="已確定",
         quote=None, time_expression=None, fact_type="偏好", scope="長期性"):
    return {"fact_type": fact_type, "subject": subject, "event": event, "relation": relation,
            "value": value, "modality": modality, "time_expression": time_expression,
            "temporal_scope": scope, "source_quote": quote or f"我{relation}{value}"}


class FakeExtractor:
    """依文字回傳預先設定好的資訊；記錄被呼叫幾次。"""
    def __init__(self, facts_by_substring=None, error=None):
        self.map = facts_by_substring or {}
        self.error = error
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        if self.error:
            raise self.error
        facts = [f for key, fs in self.map.items() if key in text for f in fs]
        return {"facts": facts}


class StatusError(Exception):
    status = 502


class PipelineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        self.env = patch.dict(os.environ, {"EMBEDDING_PROVIDER": "mock"})
        self.env.start()
        init_db(self.db)
        self.uid = "U1"
        db_insert_user(self.db, {"id": self.uid, "email": "a@b.co", "display_name": "a",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.n = 0

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def say(self, text, sent_at="2026-11-26T04:00:00+00:00"):
        self.n += 1
        mid = f"U-{self.n}"
        db_save_chat_turn(self.db, self.uid, SESSION, sent_at, [
            dict(id=mid, user_id=self.uid, session_id=SESSION, role="user", text=text, sent_at=sent_at),
            dict(id=f"A-{self.n}", user_id=self.uid, session_id=SESSION, role="assistant",
                 text="好的", sent_at=sent_at)])
        return mid

    def rows(self, sql, *params):
        with get_connection(self.db) as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]


class TestHelpers(unittest.TestCase):
    def test_resolve_valid_from(self):
        sent = "2026-11-26T20:00:00+00:00"  # 台北已是 11/27 04:00
        self.assertEqual(mp.resolve_valid_from("昨天", sent), "2026-11-26")
        self.assertEqual(mp.resolve_valid_from("明天", sent), "2026-11-28")
        self.assertEqual(mp.resolve_valid_from("前天", sent), "2026-11-25")
        self.assertEqual(mp.resolve_valid_from("2026/12/05", sent), "2026-12-05")
        self.assertEqual(mp.resolve_valid_from("12月5日", sent), "2026-12-05")
        self.assertEqual(mp.resolve_valid_from("下週三", sent), "2026-12-02")
        self.assertEqual(mp.resolve_valid_from(None, sent), "2026-11-27")
        self.assertEqual(mp.resolve_valid_from("2026-02-31", sent), "2026-11-27")

    def test_prefilter(self):
        for text in ("你好", "謝謝!", "ok", "嗯嗯", "好", "哈哈哈", "hi"):
            self.assertFalse(mp.should_extract(text), text)
        self.assertTrue(mp.should_extract("我昨天很累"))

    def test_normalize_subject(self):
        self.assertEqual(mp.normalize_subject("我"), "使用者")
        self.assertEqual(mp.normalize_subject(" 小安 "), "小安")

    def test_due_reason(self):
        now = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(minutes=1)).isoformat()
        old = (now - timedelta(minutes=11)).isoformat()
        self.assertIsNone(mp.due_reason(3, recent, now))
        self.assertEqual(mp.due_reason(3, old, now), "idle")
        self.assertEqual(mp.due_reason(8, recent, now), "count")
        self.assertIsNone(mp.due_reason(0, old, now))


class TestBatchExtraction(PipelineBase):
    def test_cafe_partial_sources_retry_without_duplicate_memories(self):
        cafe = "今天跟小安去喝咖啡，她點了抹茶拿鐵，我還是喝無糖拿鐵，我平常比較不喜歡喝甜的飲料。"
        appointment = "我們約好12月5日去駁二看展，下午兩點在入口集合。"
        mid = self.say(cafe)
        other = self.say(appointment)
        good = {**fact("甜的飲料", "不喜歡", quote="我平常比較不喜歡喝甜的飲料"), "source_message_id": mid}
        swaps = [
            {**fact("抹茶拿鐵", "點了", quote="她點了抹茶拿鐵", fact_type="事件"), "source_message_id": mid},
            {**fact("無糖拿鐵", quote="我還是喝無糖拿鐵,我平常"), "source_message_id": mid},
            {**fact("無糖拿鐵", quote="我還是喝無糖拿鐵"), "source_message_id": other},
            {**fact("回答內容", quote="好的"), "source_message_id": mid},
        ]
        bad = lambda _: {"facts": [good, *swaps]}
        first = mp.run_extraction_batch(self.db, self.uid, extractor=bad)
        self.assertEqual((first["stored"], first["discarded"], first["processed"]), (1, 4, 0))
        for _ in range(2):
            mp.run_extraction_batch(self.db, self.uid, extractor=bad)
        fresh = self.say("小安是我大學同學，我們認識三年了")
        next_fact = {**fact("大學同學", "關係", subject="小安", quote="小安是我大學同學",
                             fact_type="人物關係"), "source_message_id": fresh}
        fresh_batch = FakeExtractor({"三年": [next_fact]})
        result = mp.run_extraction_batch(self.db, self.uid, extractor=fresh_batch)
        self.assertEqual((result["stored"], result["incomplete"], len(fresh_batch.calls)), (1, 2, 1))
        result = mp.run_extraction_batch(self.db, self.uid, extractor=lambda _: {"facts": [good]}, retry=True)
        # 單則續跑不可用另一則訊息的資訊宣告完成；看展訊息仍待處理。
        self.assertEqual((result["duplicates"], result["incomplete"]), (1, 1))
        self.assertEqual(len(self.rows("SELECT * FROM memories")), 2)
        self.assertEqual(len(self.rows("SELECT * FROM memory_sources")), 2)

    def test_greetings_skipped_without_calling_model(self):
        self.say("你好"); self.say("謝謝")
        ex = FakeExtractor()
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["skipped"], s["processed"]), (2, 0))
        self.assertEqual(ex.calls, [])
        self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=ex)["pending"], 0)

    def test_stores_fact_with_scope_source_and_real_model_name(self):
        mid = self.say("我昨天很累", "2026-11-26T20:00:00+00:00")
        ex = FakeExtractor({"很累": [fact("很累", "情緒狀態", quote="我昨天很累", time_expression="昨天",
                                          fact_type="情緒", scope="暫時性")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(s["stored"], 1)
        mem = self.rows("SELECT * FROM memories")[0]
        self.assertEqual((mem["subject_id"], mem["event_id"], mem["topic_id"]), ("使用者", "GENERAL", "情緒"))
        self.assertEqual((mem["temporal_scope"], mem["valid_from"], mem["status"]), ("暫時性", "2026-11-26", "current"))
        src = self.rows("SELECT * FROM memory_sources")[0]
        self.assertEqual((src["message_id"], src["quote"]), (mid, "我昨天很累"))
        self.assertEqual(self.rows("SELECT embedding_model FROM memory_search")[0]["embedding_model"], "mock-8d")

    def test_duplicate_adds_source_only(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"美式咖啡": [fact()]})
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        m2 = self.say("對了，我喜歡美式咖啡")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["duplicates"]), (0, 1))
        self.assertEqual(len(self.rows("SELECT * FROM memories")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM memory_sources")), 2)
        self.assertIn(m2, [r["message_id"] for r in self.rows("SELECT * FROM memory_sources")])

    def test_conflict_creates_review_and_never_overwrites(self):
        self.say("我喜歡美式咖啡")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.say("我喜歡無糖烏龍茶")
        ex = FakeExtractor({"烏龍": [fact("無糖烏龍茶")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["reviews"]), (0, 1))
        mems = self.rows("SELECT value, status FROM memories")
        self.assertEqual(mems, [{"value": "美式咖啡", "status": "current"}])
        review = db_list_reviews(self.db, self.uid)[0]
        self.assertEqual(review["kind"], "update_suspect")
        self.assertIn("美式咖啡", review["question"]); self.assertIn("無糖烏龍茶", review["question"])
        # 同一個衝突再出現，不重複建立待確認項目
        self.say("真的，我喜歡無糖烏龍茶")
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(len(db_list_reviews(self.db, self.uid)), 1)

    def test_uncertain_goes_to_review_not_memory(self):
        self.say("我好像下週要去看展")
        ex = FakeExtractor({"看展": [fact("看展", "計畫", modality="不確定", quote="我好像下週要去看展")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["reviews"]), (0, 1))
        self.assertEqual(self.rows("SELECT * FROM memories"), [])
        self.assertEqual(db_list_reviews(self.db, self.uid)[0]["kind"], "uncertain")

    def test_intention_is_stored(self):
        self.say("我想買相機")
        ex = FakeExtractor({"相機": [fact("相機", "想購買", modality="意向", quote="我想買相機")]})
        self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=ex)["stored"], 1)

    def test_quote_not_found_is_discarded(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"美式": [fact(quote="我超愛拿鐵")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["discarded"], s["stored"]), (1, 0))
        self.assertEqual(self.rows("SELECT * FROM memories"), [])

    def test_extractor_failure_keeps_messages_pending_then_retries(self):
        self.say("我喜歡美式咖啡")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(error=StatusError("服務忙碌")))
        self.assertEqual(s["error"], "服務忙碌")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(error=RuntimeError("secret-key-xyz")))
        self.assertEqual(s["error"], "資訊擷取失敗。")  # 非預期錯誤不外洩細節
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.assertEqual((s["stored"], s["error"]), (1, None))

    def test_long_input_is_split_into_batches(self):
        for i in range(3):
            self.say(f"第{i}則：" + "我喜歡美式咖啡" * 5)
        ex = FakeExtractor()
        with patch.object(mp, "BATCH_MAX_CHARS", 60):
            mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertGreaterEqual(len(ex.calls), 2)

    def test_users_are_isolated(self):
        db_insert_user(self.db, {"id": "U2", "email": "c@d.co", "display_name": "b",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.say("我喜歡美式咖啡")
        self.assertEqual(mp.run_extraction_batch(self.db, "U2", extractor=FakeExtractor())["pending"], 0)

    def test_process_due_users(self):
        for i in range(8):
            self.say(f"這是第{i}則比較長的訊息內容")
        out = mp.process_due_users(self.db, extractor=FakeExtractor())
        self.assertEqual([(o["user_id"], o["reason"]) for o in out], [("U1", "count")])
        self.say("又一則比較長的訊息")
        late = datetime.now(timezone.utc) + timedelta(minutes=30)
        out = mp.process_due_users(self.db, now=late, extractor=FakeExtractor())
        self.assertEqual(out[0]["reason"], "count")  # 空結果未將先前八則宣告完成
        for _ in range(15):
            mp.process_due_users(self.db, now=late, extractor=FakeExtractor())
        self.assertEqual(mp.process_due_users(self.db, extractor=FakeExtractor()), [])


class TestReviewResolution(PipelineBase):
    def _conflict(self):
        self.say("我喜歡美式咖啡")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.say("我喜歡無糖烏龍茶")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"烏龍": [fact("無糖烏龍茶")]}))
        return db_list_reviews(self.db, self.uid)[0]["id"]

    def test_replace_creates_next_version_and_keeps_history(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "replace")
        rows = self.rows("SELECT value, version, status, valid_to, logical_id FROM memories ORDER BY version")
        self.assertEqual([(r["value"], r["version"], r["status"]) for r in rows],
                         [("美式咖啡", 1, "historical"), ("無糖烏龍茶", 2, "current")])
        self.assertEqual(rows[0]["logical_id"], rows[1]["logical_id"])
        self.assertIsNotNone(rows[0]["valid_to"])
        self.assertEqual(self.rows("SELECT status FROM memory_reviews")[0]["status"], "replaced")
        self.assertEqual(len(self.rows("SELECT * FROM memory_search")), 2)
        with self.assertRaises(ValueError):  # 不可重複處理
            mp.resolve_review(self.db, self.uid, rid, "replace")

    def test_keep_both(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "keep_both")
        self.assertEqual(sorted(r["value"] for r in self.rows("SELECT value FROM memories WHERE status='current'")),
                         ["無糖烏龍茶", "美式咖啡"])

    def test_reject_changes_nothing(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "reject")
        self.assertEqual(len(self.rows("SELECT * FROM memories")), 1)
        self.assertEqual(self.rows("SELECT status FROM memory_reviews")[0]["status"], "rejected")

    def test_accept_uncertain_becomes_certain(self):
        self.say("我好像下週要去看展")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(
            {"看展": [fact("看展", "計畫", modality="待確認", quote="我好像下週要去看展")]}))
        rid = db_list_reviews(self.db, self.uid)[0]["id"]
        mp.resolve_review(self.db, self.uid, rid, "accept")
        self.assertEqual(self.rows("SELECT modality FROM memories")[0]["modality"], "已確定")

    def test_invalid_action_and_wrong_user(self):
        rid = self._conflict()
        with self.assertRaises(ValueError):
            mp.resolve_review(self.db, self.uid, rid, "accept")  # update_suspect 不能 accept
        with self.assertRaises(ValueError):
            mp.resolve_review(self.db, "U2", rid, "reject")      # 他人的項目
        reviews = mp.list_open_reviews(self.db, self.uid)
        self.assertEqual(reviews[0]["actions"], ["correct", "keep_both", "reject", "replace"])
        self.assertEqual(reviews[0]["existing"]["value"], "美式咖啡")


class FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(body)
        out = json.dumps({"embeddings": [[3.0, 4.0]]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class TestLocalEmbedding(PipelineBase):
    def _server(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
        srv.seen = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_port}"

    def test_ollama_provider_calls_local_api_and_normalizes(self):
        srv, host = self._server()
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": host}):
            self.assertEqual(get_embedding("你好"), [0.6, 0.8])
            self.assertEqual(embedding_model_name(), "ollama:bge-m3")
        self.assertEqual(srv.seen[0], {"model": "bge-m3", "input": "你好"})

    def test_unreachable_ollama_degrades_instead_of_crashing(self):
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            with self.assertRaises(EmbeddingError):
                get_embedding("你好")
            self.assertEqual(safe_embedding("你好"), ([], "none"))

    def test_provider_selection_rules(self):
        from backend.memory.embedding import embedding_provider
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "true"}):
            self.assertEqual(embedding_provider(), "mock")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "false", "OPENAI_API_KEY": ""}):
            self.assertEqual(embedding_provider(), "ollama")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "false", "OPENAI_API_KEY": "k"}):
            self.assertEqual(embedding_provider(), "openai")

    def test_memory_written_while_ollama_down_is_reindexed_later(self):
        self.say("我喜歡美式咖啡")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))["stored"], 1)
            row = self.rows("SELECT embedding_model, dimension FROM memory_search")[0]
            self.assertEqual((row["embedding_model"], row["dimension"]), ("none", 0))
            self.assertIsNotNone(mp.reindex_embeddings(self.db, self.uid)["error"])  # 仍連不上：不崩潰
        srv, host = self._server()
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": host}):
            self.assertEqual(mp.reindex_embeddings(self.db, self.uid), {"updated": 1, "remaining": 0, "error": None})
            row = self.rows("SELECT embedding_model, dimension FROM memory_search")[0]
            self.assertEqual((row["embedding_model"], row["dimension"]), ("ollama:bge-m3", 2))

    def test_retrieval_falls_back_to_keywords_when_embeddings_unusable(self):
        self.say("我喜歡美式咖啡"); self.say("我的同事是阿哲")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({
            "美式": [fact()], "阿哲": [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")]}))
        # 記憶是 mock-8d 向量；查詢時改用（連不上的）ollama → 不可比較，只能靠 BM25
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            hits = hybrid_search(self.db, "美式咖啡", user_id=self.uid, top_k=2)
        self.assertEqual(hits[0]["value"], "美式咖啡")
        self.assertEqual(hits[0]["cosine"], 0.0)


class TestMigration(PipelineBase):
    def test_keyword_migration_keeps_vectors_and_indexes_end_of_long_text(self):
        from backend.memory.embedding import tokenize_chinese
        text = "。".join(["前段內容"] * 40 + ["火星觀測站，待確認"])
        with patch("backend.memory.embedding._jieba_tokenizer", return_value=None):
            tokens = tokenize_chinese("甲，乙。咖啡，咖啡")
            self.assertNotIn("甲乙", tokens)
            self.assertEqual(tokens.count("咖啡"), 2)
            self.assertIn("觀測", tokenize_chinese(text))
            self.say("我喜歡" + text)
            mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(
                {"火星": [fact(text)]}))
            with get_connection(self.db) as conn:
                conn.execute("UPDATE memory_search SET tokens_json='[]',prep_version='legacy'")
            before = self.rows("SELECT vector_json,embedding_model FROM memory_search")
            with patch("backend.memory.embedding.get_embedding", side_effect=AssertionError("向量不得重算")):
                init_db(self.db)
                hits = hybrid_search(self.db, "火星觀測站", user_id=self.uid, ranking="bm25")
            self.assertTrue(hits)
            self.assertEqual(self.rows("SELECT vector_json,embedding_model FROM memory_search"), before)

    def test_three_intraday_versions_and_future_state(self):
        for hour, value in ((1, "熱咖啡"), (3, "冷咖啡"), (5, "烏龍茶")):
            utterance = f"我喜歡{value}"
            self.say(utterance, f"2026-11-26T{hour:02}:00:00+00:00")
            mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({utterance: [fact(value)]}))
            pending = db_list_reviews(self.db, self.uid)
            if pending:
                mp.resolve_review(self.db, self.uid, pending[0]["id"], "replace")
        def value_at(point, mode="at_date"):
            return hybrid_search(self.db, "喜歡", user_id=self.uid, mode=mode,
                                 ranking="bm25", query_date=point)[0]["value"]
        self.assertEqual(value_at("2026-11-26T10:00:00+08:00"), "熱咖啡")
        self.assertEqual(value_at("2026-11-26T03:00:00+00:00"), "冷咖啡")
        self.assertEqual(value_at("2026-11-26"), "烏龍茶")
        self.assertEqual(value_at("2026-11-26T05:01:00+00:00", "original"), "熱咖啡")
        self.assertEqual(value_at("2026-11-26T05:01:00+00:00", "current"), "烏龍茶")
        utterance = "明天我喜歡紅茶"
        self.say(utterance, "2026-11-26T06:00:00+00:00")
        extractor = FakeExtractor({utterance: [fact("紅茶", quote=utterance, time_expression="明天")]})
        mp.run_extraction_batch(self.db, self.uid, extractor=extractor)
        mp.resolve_review(self.db, self.uid, db_list_reviews(self.db, self.uid)[0]["id"], "replace")
        self.assertEqual(value_at("2026-11-26T07:00:00+00:00", "current"), "烏龍茶")
        self.assertEqual(value_at("2026-11-27"), "紅茶")
        self.assertEqual([r["version"] for r in self.rows("SELECT version FROM memories ORDER BY version")], [1, 2, 3, 4])

    def test_existing_db_gets_new_columns(self):
        with get_connection(self.db) as conn:
            conn.execute("ALTER TABLE memories DROP COLUMN temporal_scope")
            conn.execute("ALTER TABLE memory_sources DROP COLUMN quote")
        init_db(self.db)
        with get_connection(self.db) as conn:
            self.assertIn("temporal_scope", [r[1] for r in conn.execute("PRAGMA table_info(memories)")])
            self.assertIn("quote", [r[1] for r in conn.execute("PRAGMA table_info(memory_sources)")])
        init_db(self.db)  # 重複執行安全


class TestProductAcceptance(PipelineBase):
    def test_same_source_preserves_two_explicit_preferences_and_deduplicates_retries(self):
        source = "我喜歡蘋果和香蕉"
        self.say(source)
        rows = [fact(value, quote=source) for value in ("蘋果", "香蕉", "我喜歡香蕉")]
        result = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({source: rows}))
        self.assertEqual((result["stored"], result["duplicates"], result["reviews"]), (2, 1, 0))
        self.assertEqual({r["value"] for r in self.rows("SELECT value FROM memories")}, {"蘋果", "香蕉"})

    def test_same_quote_different_single_value_still_requires_review(self):
        source = "集合時間可能是下午兩點或下午三點"
        self.say(source)
        rows = [fact(value, "集合時間", quote=source, fact_type="日期",
                     modality="待確認", event="排練", scope="單次事件")
                for value in ("下午兩點", "下午三點")]
        result = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({source: rows}))
        self.assertEqual((result["stored"], result["duplicates"], result["reviews"]), (1, 0, 1))
        self.assertIn("下午三點", self.rows("SELECT candidate_json FROM memory_reviews")[0]["candidate_json"])

    def test_extraction_overlap_within_clause_is_not_full_coverage(self):
        source = "我喜歡蘋果和香蕉"
        apple = {"quote": source, "relation": "喜歡", "value": "蘋果"}
        self.assertEqual(list(mp._uncovered_clauses({"text": source}, [apple])), [source])
        self.assertFalse(list(mp._uncovered_clauses({"text": source}, [apple, dict(apple, value="香蕉")])))

    def test_role_cannot_be_inferred_and_duration_uses_explicit_person(self):
        text = "阿青是我的同事，我們認識兩年了"
        message = {"id": "m", "text": text, "sent_at": "2026-11-26T04:00:00+00:00"}
        invented = fact("阿青", "朋友", quote="阿青是我的同事", fact_type="人物關係")
        self.assertEqual(mp.validate_fact(invented, [message])[1], "attribution")
        duration = fact("兩年", "期間", event="認識", quote="我們認識兩年了", fact_type="事件")
        candidate, failure = mp.validate_fact(duration, [message])
        self.assertIsNone(failure)
        self.assertEqual((candidate["subject_id"], candidate["relation"]), ("阿青", "認識時間"))

    def test_unknown_cost_joins_only_a_verified_earlier_event(self):
        first = self.say("下週去台南工作坊", "2026-11-26T04:00:00+00:00")
        second = self.say("報名費用還不確定", "2026-11-26T04:01:00+00:00")
        event = dict(fact("下週去台南工作坊", "計畫", fact_type="事件", scope="單次事件",
                          quote="下週去台南工作坊"), source_message_id=first)
        cost = dict(fact("報名費用還不確定", "報名費用", subject="台南工作坊", event="台南工作坊",
                         modality="待確認", quote="報名費用還不確定", fact_type="其他"), source_message_id=second)
        # 模型順序不可靠，先以訊息順序建立可驗證的行程。
        result = mp.run_extraction_batch(self.db, self.uid,
            extractor=FakeExtractor({"下週": [cost, dict(cost, relation="費用"), event]}))
        self.assertEqual(result["duplicates"], 1)
        found = self.rows("SELECT event_id,value,subject_id FROM memories ORDER BY value")
        self.assertEqual(len(found), 2)
        self.assertEqual({row["event_id"] for row in found}, {"EVENT_" + first})
        self.assertIn({"event_id": "EVENT_" + first, "value": "尚未確定", "subject_id": "使用者"}, found)

    def test_product_full_quote_does_not_hide_unrepresented_clause(self):
        from backend.memory.extraction import _parse_result

        source = "我喜歡烏龍茶，最近加入合唱團"
        mid = self.say(source)
        def extract(*rows):
            return lambda _: _parse_result(json.dumps({"facts": rows}), strict=False)
        tea = fact("烏龍茶", "喜歡", quote=source)
        partial = mp.run_extraction_batch(self.db, self.uid, extractor=extract(tea))
        self.assertEqual((partial["stored"], partial["processed"], partial["coverage_unverified"]), (1, 0, 1))
        self.assertFalse(self.rows("SELECT * FROM extraction_state"))
        choir = fact("最近加入合唱團", "活動", quote="最近加入合唱團", fact_type="事件")
        complete = mp.run_extraction_batch(self.db, self.uid, extractor=extract(choir))
        self.assertEqual((complete["stored"], complete["processed"]), (1, 1))
        self.assertEqual(self.rows("SELECT message_id FROM extraction_state"), [{"message_id": mid}])

    def test_partial_batch_with_unrepresented_message_does_not_complete_it(self):
        kept = self.say("我喜歡烏龍茶")
        missing = self.say("我每週四練習羽球")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(
            {"我喜歡烏龍茶": [fact("烏龍茶")]}))
        self.assertEqual(self.rows("SELECT message_id FROM extraction_state"), [{"message_id": kept}])
        self.assertEqual(self.rows("SELECT message_id FROM extraction_failures"), [{"message_id": missing}])

    def test_same_message_supports_time_and_subject_but_not_a_different_value(self):
        message = {"id": "m", "text": "阿青跟我12月8日排練，晚上七點集合。",
                   "sent_at": "2026-11-26T04:00:00+00:00"}
        item = fact("晚上七點", "集合時間", subject="阿青", event="排練",
                    quote="晚上七點集合", time_expression="12月8日", scope="單次事件", fact_type="日期")
        self.assertIsNone(mp.validate_fact(item, [message])[1])
        self.assertEqual(mp.validate_fact(dict(item, value="晚上八點"), [message])[1], "field")

    def test_preference_paraphrases_merge_without_another_vector(self):
        source = "我平常不喜歡吃太鹹的食物"
        self.say(source)
        rows = [fact("不喜歡太鹹的食物", "飲食偏好", quote=source),
                fact("不喜歡吃太鹹的食物", "口味偏好", quote=source)]
        result = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({source: rows}))
        self.assertEqual((result["stored"], result["duplicates"]), (1, 1))
        self.assertEqual(len(self.rows("SELECT * FROM memory_search")), 1)

    def test_empty_facts_remain_pending_then_park_but_smalltalk_skips(self):
        mid = self.say("我每週三晚上學吉他")
        ex = FakeExtractor()
        for _ in range(3): mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual(self.rows("SELECT * FROM extraction_state"),[])
        self.assertEqual(mp.extraction_status(self.db,self.uid)["parked"],1)
        mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual(len(ex.calls),3)
        self.say("謝謝你的回答")
        mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual(len(ex.calls),3)
        self.assertEqual(self.rows("SELECT status FROM extraction_state")[0]["status"],"skipped")

    def test_quote_exists_but_dates_numbers_negation_person_and_place_must_match(self):
        cases = [
            ("12月5日看展",fact("12月6日","日期",quote="12月5日看展",fact_type="日期")),
            ("門票300元",fact("500元","票價",quote="門票300元",fact_type="其他")),
            ("我不喜歡甜飲",fact("甜飲","喜歡",quote="我不喜歡甜飲")),
            ("小林喜歡咖啡",fact("咖啡","喜歡",subject="小陳",quote="小林喜歡咖啡")),
            ("在高雄集合",fact("台北","活動地點",quote="在高雄集合",fact_type="地點")),
        ]
        for text,item in cases:
            with self.subTest(text=text):
                self.assertIsNotNone(mp.validate_fact(item,[{"id":"m","text":text,"sent_at":"2026-11-26T04:00:00+00:00"}])[1])

    def test_chat_reschedule_reviews_existing_event_and_preserves_versions(self):
        self.say("12月5日去看展")
        first = fact("12月5日","日期",event="看展",scope="單次事件",fact_type="日期",quote="12月5日去看展",time_expression="12月5日")
        mp.run_extraction_batch(self.db,self.uid,extractor=FakeExtractor({"12月5日":[first]}))
        old = self.rows("SELECT * FROM memories")[0]
        self.say("看展改期到12月6日","2026-11-26T05:00:00+00:00")
        change = {**first,"value":"12月6日","source_quote":"看展改期到12月6日","time_expression":"12月6日"}
        mp.run_extraction_batch(self.db,self.uid,extractor=FakeExtractor({"改期":[change]}))
        review = db_list_reviews(self.db,self.uid)[0]
        self.assertEqual(review["existing_memory_id"],old["id"])
        self.assertEqual(len(self.rows("SELECT * FROM memories")),1)
        mp.resolve_review(self.db,self.uid,review["id"],"replace")
        versions = self.rows("SELECT * FROM memories ORDER BY version")
        self.assertEqual([m["status"] for m in versions],["historical","current"])
        self.assertEqual({m["event_id"] for m in versions},{old["event_id"]})
        self.assertTrue(versions[1]["valid_from"].startswith("2026-11-26"))

    def test_eight_messages_background_count_and_idle_are_observable(self):
        import app
        from types import SimpleNamespace
        text = [
            "今天跟小安去喝咖啡，她點了抹茶拿鐵，我還是喝無糖拿鐵，我平常比較不喜歡喝甜的飲料。",
            "小安是我大學同學，我們認識三年了，平常有空就會一起出去。",
            "我們約好12月5日去駁二看展，下午兩點在入口集合。",
            "不過門票多少錢還不確定，小安說她晚點再查。",
            "我最近也開始學攝影，想存錢買一台相機。",
            "今天那家咖啡廳很安靜，我覺得很適合帶筆電去寫程式。",
            "我每個星期三晚上都會去學吉他，已經持續兩個月了。",
            "最近課業有點忙，不過我還是希望每天留一點時間休息。",
        ]
        now = datetime(2026,11,26,4,0,tzinfo=timezone.utc)
        for line in text[:7]: self.say(line,now.isoformat())
        server = SimpleNamespace(router_lock=threading.Lock(),user_routers={},model_router=SimpleNamespace(provider="gemini"))
        ex = FakeExtractor({"無糖拿鐵":[fact("無糖拿鐵","飲品偏好",quote="我還是喝無糖拿鐵")]})
        with patch.object(app,"product_extractor",return_value=ex):
            self.assertEqual(app._auto_extract_tick(server,self.db,now=now+timedelta(minutes=9,seconds=59)),[])
            self.say(text[7],now.isoformat())
            with self.assertLogs("mori.extraction",level="INFO") as log:
                results = app._auto_extract_tick(server,self.db,now=now)
            self.assertEqual((results[0]["processed"], results[0]["incomplete"]), (1, 7))
            self.assertEqual(len(ex.calls),1)
            self.assertIn("reason=count"," ".join(log.output))
            self.assertNotIn("抹茶拿鐵"," ".join(log.output))
            self.assertEqual(mp.extraction_status(self.db,self.uid)["pending"],7)
            self.assertEqual(app._auto_extract_tick(server,self.db,now=now),[])
            self.assertEqual(app._auto_extract_tick(server,self.db,now=now+timedelta(minutes=9)),[])
            with self.assertLogs("mori.extraction",level="INFO") as idle_log:
                self.assertEqual(len(app._auto_extract_tick(server,self.db,now=now+timedelta(minutes=10))),1)
            self.assertIn("reason=idle"," ".join(idle_log.output))

    def test_single_message_recovery_keeps_valid_facts_and_deduplicates(self):
        mid = self.say("我喜歡美式咖啡，也喜歡烏龍茶")
        good = fact(quote="我喜歡美式咖啡")
        bad = {**fact("烏龍茶",quote="我很愛烏龍茶"),"source_message_id":mid}
        ex = FakeExtractor({"美式咖啡":[good,bad]})
        ex.recover = FakeExtractor({"美式咖啡":[good,fact("烏龍茶",quote="也喜歡烏龍茶")]})
        result = mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual((result["stored"],result["duplicates"],result["recovery_calls"]),(2,1,1))
        self.assertIsNone(result["error"])
        self.assertEqual(result["rejections"]["quote"],1)
        self.assertEqual(len(self.rows("SELECT * FROM memories")),2)
        self.assertEqual(len(self.rows("SELECT * FROM extraction_state")),1)

    def test_failure_categories_and_recovery_budget_do_not_complete_bad_messages(self):
        messages = []
        for i in range(5):
            mid = self.say(f"我今天喝飲料第{i}杯")
            messages.append({"id":mid,"text":f"我今天喝飲料第{i}杯","sent_at":"2026-11-26T04:00:00+00:00"})
        ex = FakeExtractor({"我今天":[{**fact(quote="不存在的引文"),"source_message_id":m["id"]} for m in messages]})
        ex.recover = FakeExtractor()
        result = mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual(result["recovery_calls"],2)
        self.assertEqual(self.rows("SELECT * FROM extraction_state"),[])
        cases = [({**fact(),"source_message_id":"wrong"},"message_id"),
                 (fact(quote="沒有這句"),"quote"),
                 (fact("學吉他","學習頻率",quote=messages[0]["text"],fact_type="其他"),"field")]
        for item, reason in cases:
            self.assertEqual(mp.validate_fact(item,messages)[1],reason)
        self.assertEqual(mp.validate_fact(fact("拿鐵",quote="她點了拿鐵"),
                         [{**messages[0],"text":"她點了拿鐵"}])[1],"attribution")

    def test_independent_events_supplements_and_explicit_uncertainty(self):
        self.say("今天在咖啡廳喝咖啡")
        self.say("12月5日去駁二看展")
        self.say("看展門票還不確定")
        ex = FakeExtractor({
            "今天在咖啡廳":[fact("咖啡廳","活動地點",quote="今天在咖啡廳喝咖啡",scope="單次事件",fact_type="地點")],
            "12月5日":[fact("駁二","活動地點",event="駁二看展",quote="12月5日去駁二看展",time_expression="12月5日",scope="單次事件",fact_type="地點")],
            "門票還":[fact("尚未確定","票價",event="駁二看展",quote="看展門票還不確定",scope="單次事件",fact_type="事件",modality="待確認")],
        })
        result = mp.run_extraction_batch(self.db,self.uid,extractor=ex)
        self.assertEqual((result["stored"],result["reviews"]),(3,0))
        memories = self.rows("SELECT * FROM memories")
        self.assertEqual(len({m["event_id"] for m in memories}),2)
        self.assertEqual(next(m["event_id"] for m in memories if m["relation"]=="票價"),"駁二看展@2026-12-05")
        self.assertEqual(next(m["modality"] for m in memories if m["relation"]=="票價"),"待確認")

    def test_background_manual_overlap_runs_only_once_and_exposes_running(self):
        self.say("我喜歡美式咖啡")
        entered, release = threading.Event(), threading.Event()
        calls = []
        def extractor(text):
            calls.append(text); entered.set(); release.wait(3)
            return {"facts":[fact()]}
        threads = [threading.Thread(target=mp.run_extraction_batch,args=(self.db,self.uid),kwargs={"extractor":extractor}) for _ in range(2)]
        threads[0].start(); self.assertTrue(entered.wait(3))
        self.assertEqual(mp.extraction_status(self.db,self.uid)["state"],"running")
        threads[1].start(); release.set()
        for thread in threads: thread.join(5)
        self.assertEqual(len(calls),1)
        self.assertEqual(len(self.rows("SELECT * FROM memories")),1)

    def test_single_event_drink_choice_and_compound_subject_and_venue_evaluation(self):
        from backend.memory.extraction import _parse_result

        m1 = self.say("今天跟阿哲去聚餐，他點了燕麥拿鐵，我還是喝熱美式，我平常比較不喜歡喝太酸的咖啡。")
        m2 = self.say("阿哲是我研究所同學，平常週末有空就會一起去爬山。")
        m3 = self.say("下週日我們要去科博館聽講座，約上午十點在正門集合。")
        m4 = self.say("今天那間圖書館很安靜，我覺得很適合帶書去準備考試。")
        batch_facts = [
            {"fact_type": "事件", "subject": "使用者", "event": "聚餐", "relation": "活動參與", "value": "聚餐",
             "modality": "已確定", "time_expression": "今天", "temporal_scope": "單次事件",
             "source_quote": "今天跟阿哲去聚餐", "source_message_id": m1},
            {"fact_type": "人物關係", "subject": "阿哲", "event": "聚餐", "relation": "同行人物", "value": "同行",
             "modality": "已確定", "time_expression": "今天", "temporal_scope": "單次事件",
             "source_quote": "今天跟阿哲去聚餐", "source_message_id": m1},
            {"fact_type": "偏好", "subject": "阿哲", "event": "聚餐", "relation": "飲品偏好", "value": "燕麥拿鐵",
             "modality": "已確定", "time_expression": "今天", "temporal_scope": "單次事件",
             "source_quote": "他點了燕麥拿鐵", "source_message_id": m1},
            {"fact_type": "偏好", "subject": "使用者", "event": "聚餐", "relation": "飲品偏好", "value": "熱美式",
             "modality": "已確定", "time_expression": "今天", "temporal_scope": "暫時性",
             "source_quote": "我還是喝熱美式", "source_message_id": m1},
            {"fact_type": "偏好", "subject": "使用者", "event": "聚餐", "relation": "飲品選擇", "value": "熱美式",
             "modality": "已確定", "time_expression": "今天", "temporal_scope": "單次事件",
             "source_quote": "我還是喝熱美式", "source_message_id": m1},
            {"fact_type": "偏好", "subject": "使用者", "event": None, "relation": "口味偏好",
             "value": "使用者平常比較不喜歡喝太酸的咖啡", "modality": "已確定",
             "time_expression": None, "temporal_scope": "未知",
             "source_quote": "我平常比較不喜歡喝太酸的咖啡", "source_message_id": m1},
            {"fact_type": "人物關係", "subject": "阿哲", "event": None, "relation": "與使用者的關係",
             "value": "研究所同學", "modality": "已確定", "time_expression": None, "temporal_scope": "長期性",
             "source_quote": "阿哲是我研究所同學", "source_message_id": m2},
            {"fact_type": "偏好", "subject": "阿哲與使用者", "event": None, "relation": "互動習慣",
             "value": "週末有空一起去爬山", "modality": "已確定", "time_expression": "平常", "temporal_scope": "長期性",
             "source_quote": "平常週末有空就會一起去爬山", "source_message_id": m2},
            {"fact_type": "事件", "subject": "使用者與阿哲", "event": "聽講座", "relation": "活動地點",
             "value": "科博館聽講座", "modality": "已確定", "time_expression": "下週日", "temporal_scope": "單次事件",
             "source_quote": "下週日我們要去科博館聽講座", "source_message_id": m3},
            {"fact_type": "時間", "subject": "使用者與阿哲", "event": "聽講座", "relation": "集合時間",
             "value": "上午十點", "modality": "已確定", "time_expression": "下週日", "temporal_scope": "單次事件",
             "source_quote": "約上午十點在正門集合", "source_message_id": m3},
            {"fact_type": "情緒", "subject": "使用者", "event": None, "relation": "感受",
             "value": "今天那間圖書館很安靜，適合帶書去準備考試", "modality": "已確定",
             "time_expression": "今天", "temporal_scope": "單次事件",
             "source_quote": "今天那間圖書館很安靜，我覺得很適合帶書去準備考試", "source_message_id": m4},
            {"fact_type": "偏好", "subject": "使用者", "event": None, "relation": "活動偏好",
             "value": "準備考試", "modality": "已確定", "time_expression": "今天", "temporal_scope": "暫時性",
             "source_quote": "我覺得很適合帶書去準備考試", "source_message_id": m4},
        ]
        ex = lambda _: _parse_result(json.dumps({"facts": batch_facts}), strict=False)
        res = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(res["reviews"], 0)
        self.assertEqual(res["duplicates"], 1)  # 熱美式去重
        self.assertEqual(res["discarded"], 1)   # 準備考試錯誤偏好被拒
        mems = self.rows("SELECT topic_id, subject_id, event_id, relation, value, temporal_scope FROM memories")
        self.assertIn({"topic_id": "事件", "subject_id": "阿哲", "event_id": "聚餐@2026-11-26",
                       "relation": "飲品選擇", "value": "燕麥拿鐵", "temporal_scope": "單次事件"}, mems)
        self.assertEqual(sum(1 for m in mems if m["value"] == "熱美式"), 1)
        self.assertIn({"topic_id": "偏好", "subject_id": "使用者", "event_id": "GENERAL",
                       "relation": "不喜歡", "value": "太酸的咖啡", "temporal_scope": "長期性"}, mems)
        self.assertIn({"topic_id": "人物關係", "subject_id": "阿哲", "event_id": "GENERAL",
                       "relation": "互動習慣", "value": "週末有空一起去爬山", "temporal_scope": "長期性"}, mems)
        self.assertIn({"topic_id": "地點", "subject_id": "使用者", "event_id": "EVENT_" + m4,
                       "relation": "場所評價", "value": "今天那間圖書館很安靜，適合帶書去準備考試",
                       "temporal_scope": "單次事件"}, mems)
        self.assertFalse(any(m["topic_id"] == "情緒" for m in mems))
        done_ids = {r["message_id"] for r in self.rows("SELECT message_id FROM extraction_state WHERE status='done'")}
        self.assertNotIn(m1, done_ids)  # 飲品名稱已保存，但無法單憑詞元核對整則。

    def test_relationship_deduplication_and_ticket_inquiry_event_linking(self):
        from backend.memory.extraction import _parse_result

        m1 = self.say("林姿吟是我高中同學，我們認識五年了。")
        m2 = self.say("12月12日我們要去聽音樂會。")
        m3 = self.say("不過門票多少錢還不確定，林姿吟說她晚點再查。")
        batch_facts = [
            {"fact_type": "人物關係", "subject": "林姿吟", "event": None, "relation": "與使用者的關係",
             "value": "高中同學", "modality": "已確定", "source_quote": "林姿吟是我高中同學", "source_message_id": m1},
            {"fact_type": "人物", "subject": "林姿吟", "event": None, "relation": "人物身份",
             "value": "使用者的同學", "modality": "已確定", "source_quote": "林姿吟是我高中同學", "source_message_id": m1},
            {"fact_type": "人物", "subject": "使用者", "event": None, "relation": "關係",
             "value": "林姿吟是使用者的高中同學", "modality": "已確定", "source_quote": "林姿吟是我高中同學，我們認識五年了",
             "source_message_id": m1},
            {"fact_type": "事件", "subject": "使用者", "event": "認識", "relation": "期間",
             "value": "五年", "modality": "已確定", "source_quote": "我們認識五年了", "source_message_id": m1},
            {"fact_type": "日期", "subject": "使用者", "event": "音樂會", "relation": "未來計畫日期",
             "value": "12月12日", "modality": "已確定", "time_expression": "12月12日", "temporal_scope": "單次事件",
             "source_quote": "12月12日我們要去聽音樂會", "source_message_id": m2},
            {"fact_type": "日期", "subject": "使用者", "event": "門票價格查詢", "relation": "門票價格確認",
             "value": "不確定", "modality": "不確定", "time_expression": "不確定", "temporal_scope": "未知",
             "source_quote": "不過門票多少錢還不確定", "source_message_id": m3},
            {"fact_type": "人物", "subject": "林姿吟", "event": "門票價格查詢", "relation": "意向",
             "value": "會查門票價格", "modality": "意向", "time_expression": "晚點", "temporal_scope": "未知",
             "source_quote": "林姿吟說她晚點再查", "source_message_id": m3},
        ]
        ex = lambda _: _parse_result(json.dumps({"facts": batch_facts}), strict=False)
        res = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(res["discarded"], 0)
        self.assertEqual(res["duplicates"], 2)  # 三筆高中同學關係去重為一筆
        mems = self.rows("SELECT subject_id, event_id, relation, value, modality FROM memories")
        self.assertEqual(sum(1 for m in mems if m["relation"] == "與使用者的關係"), 1)
        self.assertIn({"subject_id": "林姿吟", "event_id": "GENERAL", "relation": "與使用者的關係",
                       "value": "高中同學", "modality": "已確定"}, mems)
        self.assertIn({"subject_id": "林姿吟", "event_id": "GENERAL", "relation": "認識時間",
                       "value": "五年", "modality": "已確定"}, mems)
        self.assertIn({"subject_id": "使用者", "event_id": "音樂會@2026-12-12", "relation": "門票價格",
                       "value": "尚未確定", "modality": "待確認"}, mems)
        self.assertIn({"subject_id": "林姿吟", "event_id": "音樂會@2026-12-12", "relation": "意向",
                       "value": "會查門票價格", "modality": "意向"}, mems)
        done_ids = {r["message_id"] for r in self.rows("SELECT message_id FROM extraction_state WHERE status='done'")}
        self.assertEqual(done_ids, set())  # 正規化後的合法記憶仍保留，原文涵蓋需確認。


if __name__ == "__main__":
    unittest.main(verbosity=2)
