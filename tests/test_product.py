"""本機 HTTP 產品整合測試。模型回覆固定，所有 SQLite 資料使用虛構內容。"""
import json
import tempfile
import threading
import unittest
import uuid
from datetime import date, timedelta
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from unittest.mock import patch

import app
from backend.database import db_list_memories, export_snapshot, init_db
from backend.diary import local_date
from backend.memory.extraction import ExtractionResult
from backend.model_router import ModelRouter
from backend.memory.retrieval import hybrid_search
from backend.services import confirm_correction_commit


class FixtureRouter(ModelRouter):
    def complete(self, system, user, *, max_output_tokens=2500):
        if "處理繁體中文生活筆記" in system:
            data = json.loads(user)
            switch = "改期" in data["turns"][-1]
            keep = "維持" in data["turns"][-1]
            if "需補充" in data["turns"][-1]:
                return json.dumps({"operation": "clarify", "reason": "實際日期是哪天？"})
            return json.dumps({
                "operation": "keep" if keep else "successor" if switch else "correct",
                "target": "1", "reason": "合成案例修正",
                "new_subject": "使用者", "new_value": "4 月 14 日" if switch else "4 月 12 日",
                "valid_from": (date.fromisoformat(data["today"]) + timedelta(days=3)).isoformat(),
                "rewritten_claims": {
                    c["claim_id"]: ("我的看展日期是 4 月 14 日。" if switch else "我的看展日期是 4 月 12 日。")
                    for c in data["linked_sentences"]["1"]
                },
            })
        return None


class TestProduct(unittest.TestCase):
    def test_live_acceptance_seed_has_same_day_history_and_triggers_on_count(self):
        from backend.database import db_extraction_context, db_users_with_pending_messages
        from backend.memory.pipeline import due_reason
        from backend.temporal import reference_time
        from scripts.verify_product_live import MESSAGES, seed_messages

        now = reference_time("2026-11-29T00:00:10+08:00")
        messages, scan_at = seed_messages(self.db, self.user, now)
        self.assertEqual([row["text"] for row in messages], MESSAGES)
        times = [reference_time(row["sent_at"]) for row in messages]
        self.assertEqual([later - earlier for earlier, later in zip(times, times[1:])],
                         [timedelta(seconds=30)] * 7)
        self.assertTrue(all(sent.date() == scan_at.date() == now.date() for sent in times))
        self.assertGreater(scan_at, times[-1])
        self.assertEqual(db_extraction_context(self.db, self.user, messages[3]), MESSAGES[:3])
        self.assertEqual(db_extraction_context(self.db, self.user, messages[7]), MESSAGES[3:7])
        pending, = db_users_with_pending_messages(self.db)
        self.assertEqual(pending["pending"], 8)
        self.assertEqual(due_reason(pending["pending"], pending["last_sent_at"], scan_at), "count")

    def test_live_acceptance_http_budget_stops_before_sending_and_persists_counts(self):
        from scripts.verify_product_live import HttpBudget, BudgetStop
        path = Path(self.temp.name)/"counts.json"
        budget = HttpBudget(path)
        budget.before("https://api.groq.com/openai/v1/chat/completions")
        budget.before("https://api.groq.com/openai/v1/chat/completions")
        with self.assertRaises(BudgetStop):
            budget.before("https://api.groq.com/openai/v1/chat/completions")
        with self.assertRaises(BudgetStop): budget.before("https://example.com/")
        self.assertEqual(json.loads(path.read_text())["groq"],2)
        self.assertEqual(budget.counts["gemini"],0)
        from contextlib import ExitStack
        import importlib
        with ExitStack() as stack:
            budget.install(stack)
            for module_name in ("httpx", "httpx2"):
                module = importlib.import_module(module_name)
                with module.Client(transport=module.MockTransport(lambda request: module.Response(200,json={}))) as client:
                    client.get("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        self.assertEqual(budget.counts["gemini"],2)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = str(Path(self.temp.name) / "mori.db")
        init_db(self.db)
        self.addCleanup(patch.stopall)
        patch.object(app, "DB_PATH", self.db).start()
        patch.dict("os.environ", {"EMBEDDING_PROVIDER": "bm25"}).start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.MoriRequestHandler)
        self.server.model_router = FixtureRouter()
        self.server.user_routers = {}
        self.server.router_lock = threading.Lock()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.alice = build_opener(HTTPCookieProcessor(CookieJar()))
        self.bob = build_opener(HTTPCookieProcessor(CookieJar()))
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.day = "2026-11-28"
        self.datepath = "/api/diary?date=" + self.day
        self.user = self.api(self.alice, "/api/auth/register", {
            "email": "alice@local.test", "display_name": "甲", "password": "demo-test-1234"})["user"]["id"]
        self.api(self.bob, "/api/auth/register", {
            "email": "bob@local.test", "display_name": "乙", "password": "demo-test-1234"})

    def api(self, client, path, payload=None, code=200):
        headers = {"Content-Type": "application/json"}
        request = Request(self.base + path, None if payload is None else json.dumps(payload).encode(), headers)
        try:
            with client.open(request, timeout=10) as response:
                self.assertEqual(response.status, 201 if path == "/api/auth/register" else code)
                return json.load(response)
        except HTTPError as error:
            self.assertEqual(error.code, code, error.read().decode(errors="replace"))
            return None

    def seed(self):
        request = {"request_id": str(uuid.uuid4()), "text": "我訂在 4 月 10 日看展。"}
        one = self.api(self.alice, "/api/chat/messages", request)
        two = self.api(self.alice, "/api/chat/messages", request)
        self.assertEqual(one, two)
        self.assertEqual(self.api(self.bob, "/api/chat/messages")["messages"], [])
        self.day = local_date(one["messages"][0]["sent_at"]).isoformat()
        self.datepath = "/api/diary?date=" + self.day
        fact = {"subject": "我", "relation": "看展日期", "event": "看展", "fact_type": "日期",
                "value": "4 月 10 日", "modality": "已確定", "temporal_scope": "單次事件",
                "source_quote": request["text"]}
        with patch.object(app.MoriRequestHandler, "_extractor", return_value=lambda text: {"facts": [fact]}):
            generated = self.api(self.alice, "/api/diary/generate", {"date": self.day})
        self.assertTrue(generated["paragraphs"])
        self.api(self.alice, "/api/topics/organize", {})
        return next(c for p in generated["paragraphs"] for c in p if c["memories"])

    def test_diary_edit_versions_and_account_isolation(self):
        claim = self.seed()
        diary = self.api(self.alice, self.datepath)
        text = "\n".join(c["text"] for p in diary["paragraphs"] for c in p)
        request = {"date": self.day, "title": "手寫與 AI", "revision": diary["revision"],
                   "text": "我另外寫了一段。\n" + text}
        edited = self.api(self.alice, "/api/diary/save", request)
        self.assertEqual(edited["title"], "手寫與 AI")
        self.assertIn(claim["claim_id"], {c["claim_id"] for p in edited["paragraphs"] for c in p})
        self.assertEqual(edited["history"][0]["revision"], diary["revision"])
        self.api(self.alice, "/api/diary/save", request, 409)
        self.assertEqual(self.api(self.bob, self.datepath)["paragraphs"], [])
        self.assertEqual(self.api(self.bob, "/api/memories")["memories"], [])

    def test_correction_cancel_source_sync_idempotence_and_rollback(self):
        claim = self.seed()
        request = {"claim_id": claim["claim_id"], "instruction": "需補充", "selected_text": "4 月 10 日"}
        first = self.api(self.alice, "/corrections/preview", request)["data"]
        self.assertTrue(first["question"])
        self.assertEqual(first["selected_text"], "4 月 10 日")
        self.api(self.alice, "/corrections/preview", {**request, "selected_text": "非原句內容"}, 400)
        request["instruction"] = "當時已經訂 4 月 12 日。"
        second = self.api(self.alice, "/corrections/preview", request)["data"]
        self.assertEqual(len(second["turns"]), 2)
        draft = second["draft"]
        confirm = {k: draft[k] for k in ("preview_id", "request_id")}
        self.api(self.bob, "/corrections/confirm", confirm, 400)
        self.api(self.alice, "/corrections/cancel", {"claim_id": claim["claim_id"]})
        self.api(self.alice, "/corrections/confirm", confirm, 400)
        draft = self.api(self.alice, "/corrections/preview", request)["data"]["draft"]
        confirm = {k: draft[k] for k in ("preview_id", "request_id")}
        before = export_snapshot(self.db, self.user)
        with self.assertRaisesRegex(RuntimeError, "SIMULATED_FAILURE"):
            confirm_correction_commit(self.db, self.user, **confirm, simulate_failure_step="before_claims_update")
        self.assertEqual(export_snapshot(self.db, self.user), before)
        saved = self.api(self.alice, "/corrections/confirm", confirm)
        self.assertGreaterEqual(saved["updated_claims_count"], 2)
        self.assertEqual(self.api(self.alice, "/corrections/confirm", confirm)["status"], "idempotent_replay")
        versions = db_list_memories(self.db, self.user)
        self.assertEqual({m["status"] for m in versions}, {"corrected", "current"})
        self.assertEqual(next(m["value"] for m in versions if m["status"] == "current"), "4 月 12 日")
        self.assertIn("4 月 12 日", str(self.api(self.alice, self.datepath)["paragraphs"]))

    def test_revision_history_includes_corrected_version_but_original_does_not(self):
        claim = self.seed()
        draft = self.api(self.alice, "/corrections/preview", {
            "claim_id": claim["claim_id"], "instruction": "當時是 4 月 12 日。"})["data"]["draft"]
        self.api(self.alice, "/corrections/confirm", {k: draft[k] for k in ("preview_id", "request_id")})
        args = {"db_path": self.db, "query_text": "看展日期", "user_id": self.user, "ranking": "bm25"}
        old = hybrid_search(**args, mode="original", query_date=self.day)
        self.assertEqual([r["value"] for r in old], ["4 月 12 日"])
        history = hybrid_search(**args, mode="revision_history")
        self.assertEqual([(r["value"], r["status"]) for r in history],
                         [("4 月 10 日", "corrected"), ("4 月 12 日", "current")])
        router = ModelRouter("gemini", "offline")
        for question, mode in [("最初的看展日期？", "original"), ("看展日期曾經記錯成什麼？", "revision_history")]:
            with patch.object(router, "_run_agent", return_value="固定測試回覆") as agent:
                router.generate([], question, db_path=self.db, user_id=self.user)
                self.assertIn("時間模式 " + mode, agent.call_args.args[2][0]["content"])

    def test_old_preview_conflicts_after_diary_edit(self):
        claim = self.seed()
        draft = self.api(self.alice, "/corrections/preview", {
            "claim_id": claim["claim_id"], "instruction": "當時是 4 月 12 日。"})["data"]["draft"]
        diary = self.api(self.alice, self.datepath)
        self.api(self.alice, "/api/diary/save", {
            "date": self.day, "title": "重寫這天", "revision": diary["revision"], "text": "我的手寫紀錄。"})
        self.api(self.alice, "/corrections/confirm", {k: draft[k] for k in ("preview_id", "request_id")}, 409)
        self.assertEqual(len(db_list_memories(self.db, self.user)), 1)

    def test_handwritten_conflict_waits_for_review_and_links_confirmed_source(self):
        self.seed()
        diary = self.api(self.alice, self.datepath)
        text = "我訂在 4 月 12 日看展。"
        edited = self.api(self.alice, "/api/diary/save", {
            "date": self.day, "title": "手寫", "revision": diary["revision"], "text": text})
        claim = edited["paragraphs"][0][0]
        fact = {"subject": "我", "relation": "看展日期", "event": "看展", "fact_type": "日期",
                "value": "4 月 12 日", "modality": "已確定", "temporal_scope": "單次事件",
                "source_quote": text}
        with patch.object(app.MoriRequestHandler, "_extractor",
                          return_value=lambda _: ExtractionResult(facts=[fact])):
            draft = self.api(self.alice, "/api/diary/facts/preview", {"claim_id": claim["claim_id"]})["data"]["draft"]
        saved = self.api(self.alice, "/corrections/confirm", {k: draft[k] for k in ("preview_id", "request_id")})
        self.assertEqual(len(saved["pending_reviews"]), 1)
        self.assertEqual([m["value"] for m in db_list_memories(self.db, self.user)], ["4 月 10 日"])
        self.api(self.alice, "/api/memory/reviews/resolve",
                 {"id": saved["pending_reviews"][0], "action": "correct"})
        refreshed = self.api(self.alice, self.datepath)["paragraphs"][0][0]
        self.assertEqual(refreshed["memories"][0]["value"], "4 月 12 日")

    def test_successor_preserves_prior_diary_and_historical_lookup(self):
        self.seed()
        claim = self.api(self.alice, "/api/topics")["claims"][0]
        draft = self.api(self.alice, "/corrections/preview", {
            "claim_id": claim["claim_id"], "instruction": "十二月才決定改期。"})["data"]["draft"]
        self.api(self.alice, "/corrections/confirm", {k: draft[k] for k in ("preview_id", "request_id")})
        before = hybrid_search(self.db, "看展日期", mode="at_date", query_date=self.day, user_id=self.user)
        after = hybrid_search(self.db, "看展日期", mode="at_date",
                              query_date=draft["after"]["valid_from"], user_id=self.user)
        self.assertEqual(before[0]["value"], "4 月 10 日")
        self.assertEqual(after[0]["value"], "4 月 14 日")
        self.assertIn("4 月 10 日", str(self.api(self.alice, self.datepath)["paragraphs"]))

    def test_confirm_handwritten_fact_and_use_it_in_another_chat(self):
        line = "我平時喝無糖烏龍茶。"
        entry = self.api(self.alice, "/api/diary/save", {"date": self.day, "title": "喝茶", "text": line, "revision": 0})
        claim_id = entry["paragraphs"][0][0]["claim_id"]
        result = ExtractionResult.model_validate({"facts": [{
            "subject": "我", "fact_type": "偏好", "relation": "平時喝", "value": "無糖烏龍茶",
            "modality": "已確定", "source_quote": line,
        }]})
        with patch.object(app.MoriRequestHandler, "_extractor", return_value=lambda text: result):
            draft = self.api(self.alice, "/api/diary/facts/preview", {"claim_id": claim_id})["data"]["draft"]
        self.assertFalse(db_list_memories(self.db, self.user))
        self.api(self.alice, "/corrections/confirm", {k: draft[k] for k in ("preview_id", "request_id")})
        self.assertEqual(db_list_memories(self.db, self.user)[0]["sources"][0]["quote"], line)
        session = uuid.uuid4().hex
        with patch.object(ModelRouter, "_run_agent", return_value="你平時喝無糖烏龍茶。") as agent:
            with patch.object(self.server.model_router, "provider", "gemini"):
                self.api(self.alice, "/api/chat/messages", {"session": session,
                         "text": "我平時喝什麼茶？", "request_id": str(uuid.uuid4())})
        evidence = agent.call_args.args[2][0]["content"]
        self.assertIn("無糖烏龍茶", evidence)
        self.assertEqual(self.api(self.alice, "/api/chat/messages")["messages"], [])
        self.assertEqual(len(self.api(self.alice, "/api/chat/messages?session=" + session)["messages"]), 2)
        self.assertEqual(self.api(self.bob, "/api/chat/messages?session=" + session)["messages"], [])
        self.assertEqual(len(self.api(self.alice, "/api/chat/messages?timeline=1")["messages"]), 2)
        self.assertEqual(self.api(self.bob, "/api/chat/messages?timeline=1")["messages"], [])

    def test_product_extractor_prefers_structured_groq_then_uses_gemini(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "offline", "GEMINI_API_KEY": "offline"}), \
                patch.object(app, "extract_facts", side_effect=app.ExtractionError("供應商暫時不可用")) as groq, \
                patch.object(app, "extract_with_model", return_value=ExtractionResult(facts=[])) as fallback:
            router = ModelRouter("openai")
            app.product_extractor(router)("原始訊息")
        self.assertEqual(groq.call_args.args, ("原始訊息",))
        self.assertEqual(fallback.call_args.args, ("原始訊息", router.complete_gemini))
        self.assertFalse(fallback.call_args.kwargs["validate_quotes"])


if __name__ == "__main__":
    unittest.main()
