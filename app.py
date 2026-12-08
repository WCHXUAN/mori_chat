#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mori 的本機 HTTP 進入點。"""

import json
import logging
import argparse
import os
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from copy import copy
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from backend.chat import load_messages, save_chat_turn
from backend.model_router import ModelRouter, GeminiChatError
from backend.agent_tools import AGENT_TOOL_DEFINITIONS, execute_agent_tool
from backend.diary import DiaryError, edit_diary, list_dates, read_diary, saved_diary
from backend.memory.repository import MemoryRepository
from backend.memory.service import MemoryService
from backend.memory.pipeline import (PipelineUnavailable, list_open_reviews, mock_extractor,
                                     reindex_embeddings, resolve_review, run_extraction_batch)
try:  # 擷取模組需要 pydantic；未安裝時伺服器仍可啟動，只有 /api/extract 不可用
    from backend.memory.extraction import ExtractionError, extract_with_model
except ImportError:
    extract_with_model = None

    class ExtractionError(Exception):
        def __init__(self, message, status=503):
            super().__init__(message)
            self.status = status
from backend.database import (
    DEFAULT_DB_PATH, VersionConflict, init_db, export_snapshot, db_list_memories,
    db_get_draft, db_cancel_draft, db_topic_claims, db_users_with_pending_messages, db_list_chat_sessions,
)
from backend.memory.pipeline import due_reason, extraction_status
from datetime import datetime, timezone
from backend.memory.models import SourceRef
from backend.auth import (register_user, create_session, get_user_for_token,
                          delete_session, SESSION_DAYS)

ROOT = Path(__file__).resolve().parent
DB_PATH = os.getenv('MORI_DB_PATH', DEFAULT_DB_PATH)


def product_extractor(router, *, batch=True):
    if extract_with_model is None:
        return None
    if router.provider == "mock":
        return mock_extractor if batch else None

    def extract(text):
        return extract_with_model(text, router.complete,
                                  validate_quotes=not batch, structured_output=True)
    return extract


class MoriRequestHandler(BaseHTTPRequestHandler):
    def _router(self, user_id):
        default = self.server.model_router
        with self.server.router_lock:
            return self.server.user_routers.get(user_id, default)

    def _extractor(self, user_id):
        return product_extractor(self._router(user_id))

    def _session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            morsel = cookie.get("mori_session")
            return morsel.value if morsel else None
        except Exception:
            return None

    def _current_user(self):
        return get_user_for_token(self._session_token(), db_path=DB_PATH)

    def _require_user(self):
        user = self._current_user()
        if not user:
            self._send_json({"status": "error", "message": "請先登入。", "code": "AUTH_REQUIRED"}, status=401)
            return None
        return user

    def _set_session_cookie(self, token, expires_at):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        self.send_header("Set-Cookie", f"mori_session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_DAYS * 86400}{secure}")

    def _send_json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guarded(self, fn):
        """GET 路由的錯誤處理（do_POST 有自己的 try/except）；錯誤訊息只含可公開內容。"""
        try:
            self._send_json(fn())
        except (DiaryError, GeminiChatError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except ValueError as e:
            self._send_json({"status": "error", "message": str(e)}, status=400)
        except Exception:
            self._send_json({"status": "error", "message": "伺服器處理失敗。請檢查終端機與後端設定。"}, status=500)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html", "/product.js", "/demo.js", "/mori.css"):
            filename = "index.html" if parsed.path == "/" else parsed.path[1:]
            mime = {"index.html": "text/html", "product.js": "text/javascript",
                    "demo.js": "text/javascript", "mori.css": "text/css"}
            html_bytes = (ROOT / "static" / filename).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{mime[filename]}; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if parsed.path == "/api/auth/me":
            user = self._current_user()
            self._send_json({"status": "ok", "authenticated": bool(user), "user": user})
            return

        user = self._require_user()
        if not user:
            return
        db_path = DB_PATH

        if parsed.path == "/api/snapshot":
            snap = export_snapshot(db_path, user["id"])
            self._send_json({"status": "ok", "tables": snap})
            return

        if parsed.path == "/api/chat/messages":
            options = parse_qs(parsed.query)
            session = options.get("session", [None])[0]
            timeline = options.get("timeline") == ["1"] and session is None
            self._guarded(lambda: {"status": "ok", "messages": load_messages(db_path, user["id"], session, timeline=timeline),
                                   "sessions": db_list_chat_sessions(db_path, user["id"])})
            return

        if parsed.path == "/api/tools":
            self._send_json({"status": "ok", "tools": AGENT_TOOL_DEFINITIONS})
            return

        if parsed.path == "/api/diary":
            day = parse_qs(parsed.query).get("date", [None])[0]
            self._guarded(lambda: saved_diary(db_path, user["id"], day,
                                              mock=self._router(user["id"]).provider == "mock"))
            return

        if parsed.path == "/api/topics":
            self._guarded(lambda: {"status": "ok", "claims": db_topic_claims(db_path, user["id"]),
                                   "memories": db_list_memories(db_path, user["id"])})
            return

        if parsed.path == "/corrections/draft":
            self._send_json({'status':'error','message':'舊句子修正介面已停用。'},status=410)
            return

        if parsed.path == "/api/diary/dates":
            month = (parse_qs(parsed.query).get("month") or [None])[0]
            self._guarded(lambda: {"status": "ok", "dates": list_dates(db_path, user["id"], month)})
            return

        if parsed.path == "/api/memories":
            # 測試／除錯用：回傳登入者的全部記憶版本與其聊天來源。
            memories = db_list_memories(db_path, user["id"])
            self._send_json({"status": "ok", "count": len(memories), "memories": memories})
            return

        if parsed.path == "/api/memory/reviews":
            self._send_json({"status": "ok", "reviews": list_open_reviews(db_path, user["id"])})
            return

        if parsed.path == "/api/chat/status":
            self._send_json({"status": "ok", **self._router(user["id"]).status()})
            return

        if parsed.path == "/api/chat/models":
            self._send_json({"status": "ok", **self._router(user["id"]).available_models()})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                self._send_json({"status": "error", "message": "請從 Mori 的同一網頁送出。"}, status=403)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 128000:
                self._send_json({"status": "error", "message": "請求超出大小限制。"}, status=413)
                return
            if length and self.headers.get_content_type() != "application/json":
                self._send_json({"status": "error", "message": "請使用 application/json。"}, status=415)
                return
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            payload = json.loads(raw_body or "{}")
            if not isinstance(payload, dict):
                raise ValueError("請傳送 JSON 物件。")

            if parsed.path == "/api/auth/register":
                register_user(payload.get("email", ""), payload.get("display_name", ""), payload.get("password", ""), db_path=DB_PATH)
                user, token, expires_at = create_session(payload.get("email", ""), payload.get("password", ""), db_path=DB_PATH)
                self.send_response(201)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._set_session_cookie(token, expires_at)
                body = json.dumps({"status": "ok", "user": user}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/auth/login":
                user, token, expires_at = create_session(payload.get("email", ""), payload.get("password", ""), db_path=DB_PATH)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._set_session_cookie(token, expires_at)
                body = json.dumps({"status": "ok", "user": user}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/auth/logout":
                delete_session(self._session_token(), db_path=DB_PATH)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie", "mori_session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
                body = json.dumps({"status": "ok"}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            user = self._require_user()
            if not user:
                return
            db_path = DB_PATH

            if parsed.path == "/api/chat/config":
                provider = payload.get("provider", "")
                model = payload.get("model")
                router = copy(self._router(user["id"]))
                router.adapters = {}
                router.configure(provider, model)
                with self.server.router_lock:
                    self.server.user_routers[user["id"]] = router
                self._send_json({"status": "ok", **self._router(user["id"]).status()})
                return

            if parsed.path == "/api/tools/execute":
                name = payload.get("name")
                arguments = payload.get("arguments", {})
                result = execute_agent_tool(db_path, user["id"], name, arguments)
                self._send_json(result)
                return

            if parsed.path == "/api/chat/messages":
                if self.headers.get_content_type() != "application/json":
                    self._send_json({"status": "error", "message": "請使用 application/json。"}, status=415)
                    return
                messages = save_chat_turn(
                    db_path, payload.get("text"), payload.get("request_id"),
                    timed_reply_generator=lambda history, text, local_sent_at, zone, previous: self._router(user["id"]).generate(
                        history, text, db_path=db_path, user_id=user["id"], query_date=payload.get("query_date"), local_sent_at=local_sent_at, timezone_name=zone, previous_message=previous
                    ),
                    user_id=user["id"],
                    session=payload.get("session"),
                    local_sent_at=payload.get("local_sent_at"), timezone_name=payload.get("timezone"),
                )
                self._send_json({"status": "ok", "messages": messages})
                return

            if parsed.path == "/api/memory/delete":
                if self.headers.get_content_type() != "application/json":
                    self._send_json({"status":"error","message":"請使用 application/json。"}, status=415)
                    return
                result = MemoryService(MemoryRepository(db_path), None).delete_memory(user["id"], payload.get("memory_id"))
                self._send_json({"status":"ok", **result})
                return

            if parsed.path == "/api/memory/extract":
                # 手動觸發（例如使用者結束對話）：擷取尚未處理的訊息並保守合併進長期記憶。
                self._send_json({"status": "ok", **run_extraction_batch(
                    db_path, user["id"], extractor=self._extractor(user["id"]), retry=True,
                    memory_service=MemoryService(MemoryRepository(db_path), self._router(user["id"]).complete))})
                return

            if parsed.path == "/api/memory/reviews/resolve":
                service=MemoryService(MemoryRepository(db_path), self._router(user['id']).complete)
                rid=payload['id']
                if payload.get('fields') is not None:
                    refs=[SourceRef(**ref) for ref in payload['sources']]
                    result=service.resolve_with_new(user['id'],rid,payload['fields'],refs,decisions=payload['decisions'])
                elif payload.get('recheck'):
                    result=service.recheck_review(user['id'],rid,candidate_memory_id=payload.get('memory_id'))
                else:
                    result=service.resolve_by_selection(user['id'],rid,payload['memory_id'])
                self._send_json({'status':'ok','review':result})
                return

            if parsed.path == "/api/memory/reindex":
                # 切換 embedding 模型後，為本帳號的記憶重新建立向量。
                self._send_json({"status": "ok", **reindex_embeddings(db_path, user["id"])})
                return

            if parsed.path == "/api/extract":
                # 只回傳結構化結果、不寫入記憶（預覽用）；寫入請用 /api/memory/extract。
                extractor = product_extractor(self._router(user["id"]), batch=False)
                if extractor is None:
                    raise ExtractionError("請安裝 pydantic 並選擇非 Mock 的聊天模型。", status=503)
                result = extractor(payload.get("text", ""))
                self._send_json({"status": "ok", **result.model_dump()})
                return

            if parsed.path == "/api/diary/generate":
                self._send_json(read_diary(db_path, user["id"], payload.get("date"),
                                           complete=self._router(user["id"]).complete,
                                           extractor=self._extractor(user["id"]), incremental=True,
                                           retry=payload.get("retry", True) is True))
                return

            if parsed.path == "/api/diary/save":
                self._send_json(edit_diary(db_path, user["id"], payload.get("diary_id"),
                                           payload.get("content"), payload.get("revision"),
                                           complete=self._router(user["id"]).complete))
                return

            if parsed.path == "/api/topics/organize":
                summary = run_extraction_batch(db_path, user["id"], extractor=self._extractor(user["id"]),
                                               retry=True, memory_service=MemoryService(MemoryRepository(db_path), self._router(user["id"]).complete)) if payload.get("extract") else None
                organized = None
                self._send_json({"status": "ok", "extraction": summary, "organization": organized,
                                 "extraction_status": extraction_status(db_path, user["id"]),
                                 "claims": db_topic_claims(db_path, user["id"], materialize=True),
                                 "memories": db_list_memories(db_path, user["id"])})
                return

            if parsed.path in ('/corrections/preview','/corrections/cancel','/corrections/confirm'):
                self._send_json({'status':'error','message':'舊句子修正介面已停用，請透過日記編輯或記憶衝突解決。'},status=410)
                return

            self._send_json({"error": f"Unknown endpoint {parsed.path}"}, status=404)
        except (ExtractionError, PipelineUnavailable, DiaryError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except GeminiChatError as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except VersionConflict as e:
            self._send_json({"status": "error", "message": str(e)}, status=409)
        except (ValueError, KeyError, TypeError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=400)
        except Exception:
            self._send_json({"status": "error", "message": "伺服器處理失敗。請檢查終端機與後端設定。"}, status=500)


def _auto_extract_tick(server, db_path, *, now=None):
    rows = db_users_with_pending_messages(db_path)
    logging.getLogger("mori.extraction").info("scan users=%s pending=%s", len(rows), sum(r["pending"] for r in rows))
    results = []
    for row in rows:
        reason = due_reason(row["pending"], row["last_sent_at"], now or datetime.now(timezone.utc))
        if not reason:
            continue
        with server.router_lock:
            router = server.user_routers.get(row["user_id"], server.model_router)
        if router.provider == "mock" or extract_with_model is None:
            continue
        logging.getLogger("mori.extraction").info("trigger reason=%s pending=%s", reason, row["pending"])
        results.append(run_extraction_batch(db_path, row["user_id"], extractor=product_extractor(router),
                                            memory_service=MemoryService(MemoryRepository(db_path), router.complete)))
    return results


def _auto_extract_loop(server, db_path: str, interval: float = 60.0) -> None:
    """背景掃描：對達到觸發條件的使用者執行批次擷取。單次失敗不影響下一輪。"""
    stop = threading.Event()
    while not stop.wait(interval):
        try:
            _auto_extract_tick(server, db_path)
        except PipelineUnavailable as exc:
            print(f"[auto-extract] 已停用：{exc}")
            return
        except Exception as exc:
            print(f"[auto-extract] 本輪失敗：{type(exc).__name__}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="啟動 Mori 單一 Python 後端伺服器")
    parser.add_argument("--port", type=int, default=8000, help="監聽埠號 (預設 8000)")
    parser.add_argument("--chat-mode", choices=ModelRouter.PROVIDERS, default="gemini",
                        help="預設聊天供應商")
    parser.add_argument("--openrouter-model", default=os.getenv("OPENROUTER_MODEL", "openai/gpt-oss-20b"),
                        help="OpenRouter 模型（需設定 OPENROUTER_API_KEY）")
    parser.add_argument("--compatible-model", default=os.getenv("LLM_MODEL", ""),
                        help="自訂模型（需設定 LLM_BASE_URL、LLM_API_KEY）")
    parser.add_argument("--groq-model", default=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
                        help="Groq 預設模型名稱（需設定 GROQ_API_KEY）")
    parser.add_argument("--openai-model", default="gpt-4.1-mini",
                        help="OpenAI 預設模型名稱")
    parser.add_argument("--gemini-model", default="gemini-3.5-flash-lite",
                        help="Gemini 預設模型名稱")
    parser.add_argument("--ollama-model", default="qwen3:4b-instruct",
                        help="Ollama 預設本地模型名稱")
    parser.add_argument("--fallback-ollama-model", default="qwen3:4b-instruct",
                        help="Gemini 失敗或逾時時使用的本地備援模型")
    parser.add_argument("--gemini-timeout", type=float, default=10.0,
                        help="Gemini 等待秒數，超時後切換本地模型（預設 10 秒）")
    parser.add_argument("--embedding", choices=("bm25", "mock", "ollama", "openai", "gemini"), default=None,
                        help="記憶檢索的向量來源（預設沿用環境變數；建議 ollama，本地 bge-m3）")
    parser.add_argument("--auto-extract", action=argparse.BooleanOptionalAction, default=False,
                        help="背景自動擷取：累積 8 則或閒置 10 分鐘就批次擷取（使用目前選定的模型）")
    args = parser.parse_args()
    if args.embedding:
        os.environ["EMBEDDING_PROVIDER"] = args.embedding
    elif "MOCK_MODE" not in os.environ:
        os.environ.setdefault("EMBEDDING_PROVIDER",
                              "mock" if args.chat_mode == "mock" else "ollama")

    # 帳號、Session、聊天、記憶與筆記共用唯一 SQLite 檔案。
    init_db(DB_PATH)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), MoriRequestHandler)
    initial_model = (args.ollama_model if args.chat_mode == "ollama" else
                     args.gemini_model if args.chat_mode == "gemini" else
                     args.openai_model if args.chat_mode == "openai" else
                     args.groq_model if args.chat_mode == "groq" else
                     args.openrouter_model if args.chat_mode == "openrouter" else
                     args.compatible_model if args.chat_mode == "compatible" else "mock")
    server.model_router = ModelRouter(
        args.chat_mode,
        initial_model,
        fallback_ollama_model=args.fallback_ollama_model,
        gemini_timeout_seconds=args.gemini_timeout,
    )
    server.router_lock = threading.Lock()
    server.user_routers = {}
    if args.auto_extract:
        threading.Thread(target=_auto_extract_loop, args=(server, DB_PATH), daemon=True).start()
        print("已啟用背景自動擷取（每 60 秒檢查一次）")
    print(f"Mori 伺服器已啟動：http://127.0.0.1:{args.port}")
    print(f"聊天供應商：{args.chat_mode}（{initial_model}）")
    server.serve_forever()


if __name__ == "__main__":
    main()
