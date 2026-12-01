# -*- coding: utf-8 -*-
"""日記（延後生成、重新生成條件、每句皆有來源）的離線測試。

    python -m unittest -v test_diary
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from backend import diary
from backend.memory import pipeline as mp
from backend.database import (
    db_list_reviews, db_save_diary, get_connection, init_db,
)
from backend.diary import DiaryError, read_diary
from backend.model_router import GeminiChatError, ModelRouter
from test_memory_pipeline import FakeExtractor, PipelineBase, StatusError, fact

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=diary.TZ)
D = "2026-11-26"                      # 台北 2026-11-26
SENT = "2026-11-26T04:00:00+00:00"   # 台北 12:00
SENT_LATER = "2026-11-27T04:00:00+00:00"


class FakeComplete:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.support_calls = []

    def __call__(self, system, user):
        if "來源涵蓋檢查器" in system:
            return json.dumps({"covered":list(json.loads(user)["sources"]),"omitted":[]})
        if "來源支持檢查器" in system:
            self.support_calls.append(json.loads(user))
            return json.dumps({"supported": [True for _ in json.loads(user)]})
        self.calls.append((system, user))
        reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        return reply(user) if callable(reply) else reply


def diary_json(*sentences, title="咖啡的一天"):
    return json.dumps({"title": title, "paragraphs": [[{"text": t, "refs": r} for t, r in sentences]]},
                      ensure_ascii=False)


class DiaryBase(PipelineBase):
    def extract_day(self, text, facts, sent_at=SENT):
        """說一句話並立刻擷取成記憶。"""
        mid = self.say(text, sent_at)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({text[:4]: facts}))
        return mid

    def read(self, day=D, **kw):
        return read_diary(self.db, self.uid, day, now=NOW, extractor=kw.pop("extractor", mp.mock_extractor), **kw)

    def memories(self):
        return self.rows("SELECT id, value, status, version, valid_from, valid_to FROM memories ORDER BY version, recorded_at")


class TestReadAndLazyGeneration(DiaryBase):
    def test_product_read_signal_and_incremental_generation_protect_deleted_source(self):
        self.say("今天在河堤看到白鷺鷥")
        before = diary.saved_diary(self.db, self.uid, D)
        self.assertTrue(before["needs_generation"])
        first = FakeComplete(diary_json(("今天在河堤看到白鷺鷥。", ["C1"])))
        generated = self.read(complete=first, incremental=True)
        self.assertFalse(diary.saved_diary(self.db, self.uid, D)["needs_generation"])
        self.assertEqual(self.read(complete=first, incremental=True)["state"], "cached")
        self.assertEqual(len(first.calls), 1)
        diary.edit_diary(self.db, self.uid, D, "手寫", "我走了一段路。", generated["revision"])
        self.say("回家路上去書店買一本書", "2026-11-26T05:00:00+00:00")
        self.assertTrue(diary.saved_diary(self.db, self.uid, D)["needs_generation"])
        next_diary = FakeComplete(diary_json(("回家路上買了一本書。", ["C1"])))
        result = self.read(complete=next_diary, incremental=True)
        self.assertNotIn("白鷺鷥", next_diary.calls[0][1])
        self.assertEqual([c["text"] for p in result["paragraphs"] for c in p],
                         ["我走了一段路。", "回家路上買了一本書。"])

    def test_product_failed_generation_requires_explicit_retry(self):
        self.say("走路回家時看見一隻黑貓")
        invalid = FakeComplete("bad format")
        with self.assertRaises(DiaryError):
            self.read(complete=invalid, incremental=True)
        self.assertEqual(diary.saved_diary(self.db, self.uid, D)["state"], "failed")
        with self.assertRaises(DiaryError):
            self.read(complete=invalid, incremental=True)
        self.assertEqual(len(invalid.calls), 2)
        valid = FakeComplete(diary_json(("走路回家時看見一隻黑貓。", ["C1"])))
        self.assertEqual(self.read(complete=valid, incremental=True, retry=True)["state"], "generated")

    def test_empty_day_creates_nothing(self):
        out = self.read()
        self.assertEqual(out["state"], "empty")
        self.assertEqual(self.rows("SELECT * FROM notes WHERE topic_id = 'DIARY'"), [])

    def test_diary_and_notes_share_one_source_schema(self):
        message_id = self.extract_day("我喜歡美式咖啡", [fact()])
        memory_id = self.memories()[0]["id"]
        db_save_diary(self.db, self.uid, D, "測試日記", [[{
            "text": "今天喝了美式咖啡。", "memory_ids": [memory_id], "message_ids": [message_id]
        }]], {
            "source_hash": "test-hash", "memory_count": 1, "message_count": 1,
            "generator": "test", "dropped_sentences": 0,
            "generated_at": NOW.isoformat(),
        })
        tables = {r["name"] for r in self.rows("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("notes", tables)
        self.assertIn("note_claims", tables)
        self.assertIn("claim_sources", tables)
        self.assertNotIn("claim_refs", tables)
        self.assertNotIn("claim_message_refs", tables)
        self.assertNotIn("diary_entries", tables)
        sources = self.rows("SELECT memory_id, message_id FROM claim_sources")
        self.assertTrue(any(r["memory_id"] for r in sources))
        self.assertTrue(any(r["message_id"] for r in sources))
        note = self.rows("SELECT source_hash, revision, generated_at FROM notes WHERE topic_id='DIARY'")[0]
        self.assertTrue(note["source_hash"])
        self.assertEqual(note["revision"], 1)
        self.assertTrue(note["generated_at"])

    def test_generates_on_first_read_and_every_sentence_has_a_source(self):
        mid = self.extract_day("我喜歡美式咖啡", [fact()])
        out = self.read()
        self.assertEqual(out["state"], "generated")
        self.assertEqual(out["revision"], 1)
        sentences = [s for p in out["paragraphs"] for s in p]
        self.assertTrue(sentences)
        for s in sentences:
            self.assertTrue(s["memories"] or s["messages"])
        self.assertEqual(sentences[0]["memories"][0]["value"], "美式咖啡")
        # 資料庫層級：沒有任何無來源的句子
        orphans = self.rows("""SELECT claim_id FROM note_claims WHERE claim_id NOT IN
                               (SELECT claim_id FROM claim_sources)""")
        self.assertEqual(orphans, [])

    def test_pending_messages_are_extracted_before_generating(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"我喜歡美": [fact()]})
        out = self.read(extractor=ex)
        self.assertEqual(len(ex.calls), 1)
        self.assertEqual(out["extraction"]["stored"], 1)
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "美式咖啡")

    def test_second_read_is_cached_and_does_not_call_model(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        complete = FakeComplete(diary_json(("我今天想著咖啡。", ["M1"])))
        self.read(complete=complete)
        out = self.read(complete=complete)
        self.assertEqual((out["state"], out["revision"], len(complete.calls)), ("cached", 1, 1))

    def test_chat_only_day_is_generated_from_chat(self):
        mid = self.say("今天天氣很好，我去河堤散步了")
        out = self.read(extractor=FakeExtractor())
        self.assertEqual(out["state"], "partial")  # 日記可生成，但空擷取未宣告完成
        self.assertEqual(out["paragraphs"][0][0]["messages"][0]["id"], mid)

    def test_greeting_only_day_has_no_diary(self):
        self.say("你好"); self.say("謝謝")
        self.assertEqual(self.read()["state"], "empty")
        self.assertEqual(self.rows("SELECT * FROM notes WHERE topic_id = 'DIARY'"), [])

    def test_day_uses_taipei_timezone(self):
        self.extract_day("我喜歡美式咖啡", [fact()], sent_at="2026-11-26T20:00:00+00:00")  # 台北 11/27 04:00
        self.assertEqual(self.read("2026-11-26")["state"], "empty")
        self.assertEqual(self.read("2026-11-27")["state"], "generated")

    def test_invalid_dates(self):
        with self.assertRaises(ValueError):
            self.read("2026-12-25")      # 未來
        with self.assertRaises(ValueError):
            self.read("11/26")


class TestRegenerationRules(DiaryBase):
    def setUp(self):
        super().setUp()
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.complete = FakeComplete(lambda user: diary_json(("今天的重點。", ["M1"])))
        self.first = self.read(complete=self.complete)

    def test_new_memory_same_day_regenerates(self):
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        out = self.read(complete=self.complete)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 2))
        self.assertEqual(len(self.complete.calls), 2)
        self.assertIn("阿哲", self.complete.calls[1][1])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM note_claims WHERE note_id = ?", f"DIARY_{D}")[0]["n"], 1)

    def test_new_chat_without_new_memory_does_not_regenerate(self):
        self.say("今天午餐吃了牛肉麵，很好吃")
        out = self.read(complete=self.complete)  # 擷取後沒有新記憶
        self.assertEqual((out["state"], len(self.complete.calls)), ("cached", 1))

    def test_state_change_does_not_touch_past_diary(self):
        self.say("我喜歡無糖烏龍茶", SENT_LATER)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"我喜歡無": [fact("無糖烏龍茶")]}))
        mp.resolve_review(self.db, self.uid, db_list_reviews(self.db, self.uid)[0]["id"], "replace")
        old = [m for m in self.memories() if m["value"] == "美式咖啡"][0]
        self.assertEqual((old["status"], old["valid_to"] is not None), ("historical", True))
        out = self.read(complete=self.complete)
        self.assertEqual((out["state"], len(self.complete.calls)), ("cached", 1))
        # 新版本屬於它自己生效的那一天
        self.assertEqual(self.read(SENT_LATER[:10], complete=self.complete)["state"], "generated")

    def test_misunderstanding_correction_regenerates_with_new_memory(self):
        self.say("不對，我喜歡的是無糖烏龍茶", SENT_LATER)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"不對，我": [fact("無糖烏龍茶", quote="我喜歡的是無糖烏龍茶")]}))
        mp.resolve_review(self.db, self.uid, db_list_reviews(self.db, self.uid)[0]["id"], "correct")
        mems = self.memories()
        old = [m for m in mems if m["value"] == "美式咖啡"][0]
        new = [m for m in mems if m["value"] == "無糖烏龍茶"][0]
        self.assertEqual(old["status"], "corrected")
        self.assertEqual((new["version"], new["status"], new["valid_from"]), (2, "current", old["valid_from"]))
        stored = diary.db_get_diary(self.db, self.uid, diary.local_date(SENT).isoformat())
        self.assertEqual(stored["entry"]["revision"], 2)
        self.assertEqual(stored["claims"][0]["memory_ids"], [new["id"]])
        complete2 = FakeComplete(lambda user: diary_json(("我其實喜歡烏龍茶。", ["M1"])))
        out = self.read(complete=complete2)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 3))
        self.assertIn("無糖烏龍茶", complete2.calls[0][1])
        self.assertNotIn("喜歡：美式咖啡", complete2.calls[0][1])   # 作廢的記憶不再出現
        self.assertIn("C1｜12:00｜我喜歡美式咖啡", complete2.calls[0][1])  # 使用者當時說過的話仍是聊天來源
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "無糖烏龍茶")

    def test_fingerprint_ignores_status_and_valid_to_but_not_content(self):
        base = {"id": "m1", "version": 1, "subject_id": "使用者", "event_id": "G", "relation": "喜歡",
                "value": "咖啡", "modality": "已確定"}
        a = diary.fingerprint([base])
        self.assertEqual(a, diary.fingerprint([{**base, "status": "historical", "valid_to": "2026-12-01"}]))
        self.assertNotEqual(a, diary.fingerprint([{**base, "value": "茶"}]))
        self.assertNotEqual(a, diary.fingerprint([base, {**base, "id": "m2"}]))


class TestExtractionFirst(DiaryBase):
    def test_diary_word_overlap_does_not_consume_partial_chat_source(self):
        mid = self.say("我喜歡蘋果和香蕉")
        model = FakeComplete(diary_json(("我喜歡蘋果。", ["C1"])))
        self.assertEqual(self.read(incremental=True, complete=model)["state"], "partial")
        manifest = json.loads(self.rows("SELECT source_manifest FROM notes")[0]["source_manifest"])
        self.assertNotIn(["message", mid], manifest)

    def test_grounded_diary_rejects_new_time_and_causality_despite_model_approval(self):
        self.say("今天去公園散步，我喜歡看樹")
        self.say("我們下午三點排練")
        output = diary_json(("今天下午去公園散步。", ["C1", "C2"]),
                            ("因為喜歡看樹，所以我去公園散步。", ["C1"]),
                            ("我們下午三點排練。", ["C2"]))
        result = self.read(incremental=True, complete=FakeComplete(output))
        self.assertEqual(result["state"], "partial")
        self.assertEqual([s["text"] for p in result["paragraphs"] for s in p], ["我們下午三點排練。"])

    def test_valid_sentences_do_not_consume_uncovered_sources_or_invent_title(self):
        self.say("今天去了書店")
        self.say("最近開始學攝影")
        def model(system,user):
            if "來源支持檢查器" in system: return '{"supported":[true]}'
            if "來源涵蓋檢查器" in system: return '{"covered":["C1"],"omitted":[]}'
            return diary_json(("今天去了書店",["C1"]),title="今天買了一台十萬元相機")
        out = self.read(incremental=True,complete=model)
        self.assertEqual(out["state"],"partial")
        self.assertEqual(out["title"],D+" 日記")
        manifest = json.loads(self.rows("SELECT source_manifest FROM notes")[0]["source_manifest"])
        self.assertNotIn(["message","U-2"],manifest)
        self.assertFalse(diary.saved_diary(self.db,self.uid,D,mock=True)["needs_generation"])

    def test_model_omission_reason_cannot_consume_an_uncovered_message(self):
        self.say("今天去了書店")
        self.say("今天去了書店，剛剛已經說過了")
        def model(system,user):
            if "來源支持檢查器" in system: return '{"supported":[true]}'
            if "來源涵蓋檢查器" in system:
                return json.dumps({"covered":["C1","C99"],"omitted":[{"ref":"C2","reason":"重複相同的書店活動"}]})
            return diary_json(("今天去了書店",["C1"]))
        out = self.read(incremental=True,complete=model)
        self.assertEqual(out["state"],"partial")
        manifest = json.loads(self.rows("SELECT source_manifest FROM notes")[0]["source_manifest"])
        self.assertFalse(any(row[:2] == ["message","U-2"] for row in manifest))

    def test_coverage_can_omit_a_verifiably_identical_message(self):
        self.say("今天去了書店")
        self.say("今天去了書店")
        def model(system, user):
            if "來源支持檢查器" in system:
                return '{"supported":[true]}'
            if "來源涵蓋檢查器" in system:
                return '{"covered":["C1"],"omitted":[{"ref":"C2","reason":"相同內容"}]}'
            return diary_json(("今天去了書店", ["C1"]))
        self.assertEqual(self.read(incremental=True, complete=model)["state"], "generated")
        manifest = json.loads(self.rows("SELECT source_manifest FROM notes")[0]["source_manifest"])
        self.assertIn(["message", "U-2", "完整重複來源"], manifest)

    def test_extraction_failure_can_use_raw_chat_with_warning(self):
        self.say("我喜歡美式咖啡")
        out = self.read(extractor=FakeExtractor(error=StatusError("服務忙碌")), incremental=True)
        self.assertEqual(out["state"], "partial")
        self.assertEqual(out["paragraphs"][0][0]["messages"][0]["text"], "我喜歡美式咖啡")
        self.assertEqual(out["paragraphs"][0][0]["memories"], [])
        self.assertIn("尚未完成", out["warning"])
        self.assertEqual(len(self.rows("SELECT * FROM extraction_failures")), 1)

    def test_extraction_failure_with_existing_diary_keeps_it_and_warns_then_recovers(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        complete = FakeComplete(lambda user: diary_json(("今天的重點。", ["M1"])))
        self.read(complete=complete)
        self.say("我的同事是阿哲")
        out = self.read(complete=complete, extractor=FakeExtractor(error=StatusError("服務忙碌")))
        self.assertEqual((out["state"], out["revision"]), ("cached", 1))
        self.assertIn("服務忙碌", out["warning"])
        ok = FakeExtractor({"我的同事": [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")]})
        out = self.read(complete=complete, extractor=ok)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 2))

    def test_missing_pydantic_is_reported_not_crashed(self):
        self.say("我喜歡美式咖啡")
        with patch.object(mp, "_default_extractor", side_effect=mp.PipelineUnavailable("缺少套件")):
            out = read_diary(self.db, self.uid, D, now=NOW)
            self.assertEqual(out["state"], "partial")
            self.assertIn("尚未完成", out["warning"])

    def test_parked_extraction_does_not_block_diary_and_database_failure_does(self):
        import sqlite3
        from backend.database import db_record_extraction_failures
        mid = self.say("我喜歡美式咖啡")
        for _ in range(3):
            db_record_extraction_failures(self.db,self.uid,[mid])
        self.assertTrue(diary.saved_diary(self.db,self.uid,D)["needs_generation"])
        with patch.object(diary,"run_extraction_batch",side_effect=sqlite3.OperationalError("offline database")):
            with self.assertRaises(sqlite3.OperationalError):
                self.read(incremental=True)
        out = self.read(incremental=True,extractor=FakeExtractor())
        self.assertEqual(out["state"],"partial")
        self.assertFalse(diary.saved_diary(self.db,self.uid,D)["needs_generation"])

    def test_delayed_extraction_links_exact_claim_without_duplicate_and_preserves_history(self):
        self.say("我喜歡美式咖啡")
        first = self.read(incremental=True,extractor=FakeExtractor(error=StatusError("忙碌")))
        complete = FakeComplete("must not call")
        second = self.read(incremental=True,extractor=FakeExtractor({"美式咖啡":[fact()]}),complete=complete)
        self.assertEqual(complete.calls,[])
        self.assertEqual(len(second["paragraphs"][0]),1)
        self.assertEqual(len(second["paragraphs"][0][0]["memories"]),1)
        self.assertGreater(second["revision"],first["revision"])
        self.assertFalse(diary.saved_diary(self.db,self.uid,D)["needs_generation"])

    def test_valid_reference_is_not_enough_when_support_check_rejects(self):
        self.say("門票價格還不確定")
        def model(system,user):
            if "來源支持檢查器" in system:
                return json.dumps({"supported":[False]})
            return diary_json(("門票是三百元。",["C1"]))
        with self.assertRaises(DiaryError):
            self.read(incremental=True,complete=model)
        self.assertEqual(self.rows("SELECT * FROM notes"),[])

    def test_partial_supported_output_and_unknown_source_are_not_promoted(self):
        self.say("門票價格還不確定")
        def model(system,user):
            if "來源支持檢查器" in system:
                return json.dumps({"supported":[True,False]})
            return diary_json(("門票還不確定。",["C1"]),("門票三百元。",["C1"]),("另外一天。",["C99"]))
        out = self.read(incremental=True,complete=model)
        self.assertEqual([s["text"] for p in out["paragraphs"] for s in p],["門票還不確定。"])
        self.assertEqual(out["state"],"partial")


class TestSentenceSources(DiaryBase):
    def setUp(self):
        super().setUp()
        self.mid = self.extract_day("我喜歡美式咖啡", [fact()])

    def test_sentences_without_valid_source_are_dropped(self):
        complete = FakeComplete(diary_json(("我今天喝了咖啡。", ["M1", "C1"]), ("這句沒有來源。", []),
                                           ("來源是編的。", ["M9", "X1"]), ("來源型別錯。", [["M1"]])))
        out = self.read(complete=complete)
        sentences = [s for p in out["paragraphs"] for s in p]
        self.assertEqual([s["text"] for s in sentences], ["我今天喝了咖啡。"])
        self.assertEqual(len(sentences[0]["memories"]), 1)
        self.assertEqual(sentences[0]["messages"][0]["id"], self.mid)
        self.assertEqual(self.rows("SELECT dropped_sentences FROM notes WHERE topic_id = 'DIARY'")[0]["dropped_sentences"], 3)

    def test_invalid_json_is_retried_once(self):
        complete = FakeComplete("這不是 JSON", "```json\n" + diary_json(("今天的重點。", ["M1"])) + "\n```")
        out = self.read(complete=complete)
        self.assertEqual((out["state"], len(complete.calls)), ("generated", 2))

    def test_unusable_output_fails_and_keeps_existing_diary(self):
        good = FakeComplete(diary_json(("今天的重點。", ["M1"])))
        self.read(complete=good)
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        bad = FakeComplete(diary_json(("全部都沒有來源。", [])))
        with self.assertRaises(DiaryError):
            self.read(complete=bad)
        self.assertEqual(self.rows("SELECT revision FROM notes WHERE topic_id = 'DIARY'")[0]["revision"], 1)
        self.assertEqual(self.rows("SELECT sentence FROM note_claims")[0]["sentence"], "今天的重點。")
        out = self.read(complete=good)  # 下次讀取仍會補生成
        self.assertEqual(out["state"], "regenerated")

    def test_db_refuses_sentence_without_source_and_keeps_old_diary(self):
        self.read(complete=FakeComplete(diary_json(("今天的重點。", ["M1"]))))
        meta = {"source_hash": "x", "memory_count": 0, "message_count": 0, "generator": "t",
                "dropped_sentences": 0, "generated_at": "2026-11-26T00:00:00+00:00"}
        with self.assertRaises(ValueError):
            db_save_diary(self.db, self.uid, D, "t", [[{"text": "無來源", "memory_ids": [], "message_ids": []}]], meta)
        self.assertEqual(self.rows("SELECT sentence FROM note_claims")[0]["sentence"], "今天的重點。")

    def test_prompt_contains_only_user_chat_and_short_labels(self):
        complete = FakeComplete(diary_json(("今天的重點。", ["M1"])))
        self.read(complete=complete)
        system, user = complete.calls[0]
        self.assertIn("【今天的記憶】", user)
        self.assertIn("M1｜我｜喜歡：美式咖啡", user)
        self.assertIn("C1｜12:00｜我喜歡美式咖啡", user)
        self.assertNotIn("好的", user)                      # 助理回覆不放進提示詞
        self.assertNotIn(self.mid, user)                    # 不暴露內部 id
        self.assertIn("流水帳", system)

    def test_background_memory_can_be_cited(self):
        self.say("我每天早上都喝美式咖啡提神", "2026-11-20T04:00:00+00:00")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"每天早上": [fact(
            "每天早上喝美式咖啡", "習慣", quote="我每天早上都喝美式咖啡提神", fact_type="習慣")]}))
        complete = FakeComplete(diary_json(("我又想起自己每天都靠咖啡提神。", ["C1", "B1"])))
        out = self.read(complete=complete)
        self.assertIn("【背景記憶", complete.calls[0][1])
        self.assertIn("B1｜", complete.calls[0][1])
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "每天早上喝美式咖啡")


class TestMisc(DiaryBase):
    def test_concurrent_reads_generate_once(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        def slow(user):
            time.sleep(0.2)
            return diary_json(("今天的重點。", ["M1"]))
        complete = FakeComplete(slow)
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.read(complete=complete)["state"])) for _ in range(3)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(len(complete.calls), 1)
        self.assertEqual(sorted(results), ["cached", "cached", "generated"])

    def test_list_dates(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.say("昨天的事情很多", "2026-11-25T04:00:00+00:00")
        self.read()
        dates = diary.list_dates(self.db, self.uid)
        self.assertEqual([(d["date"], d["has_diary"], d["user_messages"]) for d in dates],
                         [(D, True, 1), ("2026-11-25", False, 1)])
        self.assertEqual(len(diary.list_dates(self.db, self.uid, "2026-10")), 0)
        with self.assertRaises(ValueError):
            diary.list_dates(self.db, self.uid, "2026/11")

    def test_users_are_isolated(self):
        from backend.database import db_insert_user
        db_insert_user(self.db, {"id": "U2", "email": "c@d.co", "display_name": "b",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.read()
        self.assertEqual(read_diary(self.db, "U2", D, now=NOW, extractor=FakeExtractor())["state"], "empty")

    def test_correction_flow_messages_are_not_treated_as_user_chat(self):
        self.say("我喜歡美式咖啡")
        with get_connection(self.db) as conn:
            conn.execute("INSERT INTO messages (id, user_id, session_id, role, text, sent_at) VALUES "
                         "('U_CORR_AB12', ?, ?, 'user', '更正文字', '2026-11-26 12:00:00')", (self.uid, "S1"))
        ctx = diary.build_context(self.db, self.uid, datetime(2026, 11, 26).date())
        self.assertEqual([m["id"] for m in ctx["messages"]], ["U-1"])
        ex = FakeExtractor()
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertNotIn("更正文字", ex.calls[0])

    def test_old_reviews_table_check_is_migrated(self):
        with get_connection(self.db) as conn:
            conn.execute("DROP TABLE memory_reviews")
            conn.execute("""CREATE TABLE memory_reviews (id TEXT NOT NULL, user_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('uncertain','update_suspect')),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','accepted','replaced','kept_both','rejected')),
                question TEXT NOT NULL, candidate_json TEXT NOT NULL, existing_memory_id TEXT,
                source_message_id TEXT, quote TEXT, created_at TEXT NOT NULL, resolved_at TEXT,
                PRIMARY KEY (id, user_id))""")
            conn.execute("INSERT INTO memory_reviews (id,user_id,kind,question,candidate_json,created_at) "
                         "VALUES ('R1', ?, 'uncertain', 'q', '{}', 'now')", (self.uid,))
        init_db(self.db)
        with get_connection(self.db) as conn:
            self.assertEqual(conn.execute("SELECT id FROM memory_reviews").fetchone()["id"], "R1")
            conn.execute("UPDATE memory_reviews SET status = 'corrected'")  # 不再違反 CHECK


class TestTopicOrganization(DiaryBase):
    def test_natural_claim_cache_reuses_sources_and_only_changes_affected_topic(self):
        from backend.database import db_topic_claims
        self.extract_day("小安是我的大學同學",[fact("大學同學","與使用者的關係",subject="小安",quote="小安是我的大學同學",fact_type="人物關係")])
        self.extract_day("我喜歡美式咖啡",[fact()])
        calls = []
        def complete(system,user):
            calls.append((system,user))
            data = json.loads(user)
            if "來源支持檢查器" in system:
                return json.dumps({"supported":[True for _ in data]})
            return json.dumps({"sentences":{row["id"]: "小安是我的大學同學。" if "小安" in row["memory"] else "我喜歡美式咖啡。" for row in data}})
        result = diary.organize_topics(self.db,self.uid,complete)
        self.assertEqual(result["updated"],2)
        claims = db_topic_claims(self.db,self.uid)
        self.assertEqual(len(claims),2)
        self.assertTrue(all(c["memory_id"] for c in claims))
        before = len(calls)
        self.assertEqual(diary.organize_topics(self.db,self.uid,complete)["updated"],0)
        self.assertEqual(len(calls),before)
        self.extract_day("我和小安認識三年了",[fact("三年","認識時間",subject="小安",quote="我和小安認識三年了",fact_type="人物關係")])
        self.assertEqual(diary.organize_topics(self.db,self.uid,complete)["updated"],1)
        self.assertEqual(len(calls),before+2)

    def test_topic_rejects_unsupported_output_and_preserves_existing_claim(self):
        from backend.database import db_topic_claims
        self.extract_day("我喜歡美式咖啡",[fact()])
        before = db_topic_claims(self.db,self.uid,materialize=True)
        def complete(system,user):
            if "來源支持檢查器" in system: return '{"supported":[false]}'
            return json.dumps({"sentences":{before[0]["claim_id"]:"我討厭咖啡。"}})
        self.assertEqual(diary.organize_topics(self.db,self.uid,complete)["failed"],1)
        self.assertEqual(db_topic_claims(self.db,self.uid),before)

    def test_diary_coverage_rejects_omitted_clause_and_credits_memory_covered_messages(self):
        m1 = self.extract_day("今天跟阿哲去聚餐，他點了燕麥拿鐵，我點了熱美式。", [
            fact("燕麥拿鐵", "飲品選擇", subject="阿哲", event="聚餐", quote="他點了燕麥拿鐵", fact_type="事件", scope="單次事件"),
            fact("熱美式", "飲品選擇", subject="我", event="聚餐", quote="我點了熱美式", fact_type="事件", scope="單次事件"),
        ])
        m2 = self.extract_day("我每個星期五晚上都會去學游泳，已經持續三個月了。", [
            fact("每個星期五晚上都會去學游泳，已經持續三個月了", "週期性活動", subject="我",
                 quote="我每個星期五晚上都會去學游泳，已經持續三個月了", fact_type="事件", scope="週期性"),
        ])
        def model(system, user):
            if "來源支持檢查器" in system:
                return '{"supported":[true, true]}'
            if "來源涵蓋檢查器" in system:
                return '{"covered":["C1", "M3"], "omitted":[]}'
            return diary_json(
                ("今天跟阿哲去聚餐，我點了熱美式。", ["C1", "M2"]),
                ("我每個星期五晚上都會去學游泳，已經持續三個月了。", ["C2", "M3"]),
            )
        out = self.read(incremental=True, complete=model)
        self.assertEqual(out["state"], "partial")
        manifest = json.loads(self.rows("SELECT source_manifest FROM notes WHERE topic_id='DIARY'")[0]["source_manifest"])
        self.assertNotIn(["message", m1], manifest)
        self.assertIn(["message", m2], manifest)

    def test_topic_claim_sentences_include_person_and_event_context(self):
        from backend.database import db_topic_claims
        self.extract_day("林姿吟是我高中同學，我們認識五年了。", [
            fact("高中同學", "與使用者的關係", subject="林姿吟", quote="林姿吟是我高中同學", fact_type="人物關係"),
            fact("五年", "認識時間", subject="林姿吟", quote="我們認識五年了", fact_type="人物關係"),
        ])
        self.extract_day("我每個星期五晚上都會去學游泳，已經持續三個月了。", [
            fact("每個星期五晚上", "活動時間", event="學游泳", quote="我每個星期五晚上都會去學游泳",
                 time_expression="每個星期五晚上", fact_type="事件", scope="週期性"),
            fact("已持續三個月", "學習進度", event="學游泳", quote="已經持續三個月了",
                 time_expression="每個星期五晚上", fact_type="其他", scope="週期性"),
        ])
        self.extract_day("我想買水彩畫具。", [
            fact("水彩畫具", "購買意向", event="購買水彩畫具", modality="意向", quote="我想買水彩畫具", fact_type="其他"),
        ])
        sentences = {c["sentence"] for c in db_topic_claims(self.db, self.uid, materialize=True)}
        self.assertIn("林姿吟是我的高中同學。", sentences)
        self.assertIn("我和林姿吟認識五年了。", sentences)
        self.assertIn("我每個星期五晚上會去學游泳。", sentences)
        self.assertIn("我學游泳已持續三個月。", sentences)
        self.assertIn("我想買水彩畫具（意向）。", sentences)


class TestRouterComplete(unittest.TestCase):
    def test_mock_returns_none_and_real_adapter_gets_output_limit(self):
        self.assertIsNone(ModelRouter("mock").complete("s", "u"))
        seen = {}
        router = ModelRouter("ollama", "fake")
        router.adapters["ollama:fake"] = SimpleNamespace(chat=lambda messages, tools=None, max_output_tokens=None:
                                                         seen.update(limit=max_output_tokens, tools=tools) or
                                                         SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=" OK "))]))
        self.assertEqual(router.complete("s", "u"), "OK")
        self.assertEqual((seen["limit"], seen["tools"]), (2500, None))

    def test_empty_reply_is_a_clear_error(self):
        router = ModelRouter("ollama", "fake")
        router.adapters["ollama:fake"] = SimpleNamespace(chat=lambda messages, tools=None, max_output_tokens=None:
                                                         SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=""))]))
        with self.assertRaises(GeminiChatError):
            router.complete("s", "u")

    def test_groq_per_call_limit_overrides_default_cap(self):
        import sys, types
        from backend.models import GroqAdapter
        mod = types.ModuleType("openai"); mod.OpenAI = lambda **kw: None
        with patch.dict(sys.modules, {"openai": mod}):
            adapter = GroqAdapter("openai/gpt-oss-20b", api_key="k")
        sent = {}
        adapter.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kw: sent.update(kw) or "ok")))
        adapter.chat([{"role": "user", "content": "hi"}], max_output_tokens=2500)
        self.assertEqual(sent["max_completion_tokens"], 2500)
        adapter.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(sent["max_completion_tokens"], 1024)


if __name__ == "__main__":
    unittest.main(verbosity=2)
