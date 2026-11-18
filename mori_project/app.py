#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
單一 Python 網頁與 API 後端應用程式 (對應提案「貳、一、(二) 單一程式架構與工作分工」)
啟動方式：
    python3 app.py --port 8000
提供端點：
- GET  /                      -> 回傳 Mori 互動式前端網頁 (static/index.html)
- GET  /api/snapshot          -> 回傳目前 SQLite 10 張資料表的完整狀態
- GET  /api/chat/messages     -> 從一般聊天的 SQLite 資料庫讀取訊息
- POST /api/chat/messages     -> 保存一般聊天的一輪訊息與固定回覆
- POST /chat                  -> 接收訊息與參照日，執行 BM25+向量+RRF 混合檢索並回傳回答與引用
- POST /notes/organize        -> 整理本次聊天範圍並累積至主題筆記
- POST /corrections/preview   -> 選取筆記句子提出修正，產生原因判讀、有效期間與前後差異預覽
- POST /corrections/confirm   -> 帶入 preview_id 與 request_id，於同一短交易原子提交更新
- POST /api/import_case       -> 一鍵將 JSON 測試案例匯入 SQLite（免手動逐筆輸入！）
"""

import json
import argparse
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

from backend.chat import load_messages, save_chat_turn
from backend.gemini_chat import GeminiChat, GeminiChatError
from backend.database import CHAT_SCHEMA_SQL, init_db, export_snapshot, get_connection
from backend.retrieval import hybrid_search
from backend.services import import_case_to_db, create_correction_preview, confirm_correction_commit

ROOT = Path(__file__).resolve().parent
DB_PATH = str(ROOT / "data" / "mori.db")
CHAT_DB_PATH = str(ROOT / "data" / "chat.db")


class MoriRequestHandler(BaseHTTPRequestHandler):
    def _send_json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html_bytes = (ROOT / "static" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if parsed.path == "/api/snapshot":
            snap = export_snapshot(DB_PATH)
            self._send_json({"status": "ok", "tables": snap})
            return

        if parsed.path == "/api/chat/messages":
            self._send_json({"status": "ok", "messages": load_messages(CHAT_DB_PATH)})
            return

        if parsed.path == "/api/chat/status":
            self._send_json({
                "status": "ok",
                "mode": self.server.chat_mode,
                "model": self.server.model_name if self.server.chat_mode == "gemini" else None,
            })
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            payload = json.loads(raw_body or "{}")
            if not isinstance(payload, dict):
                raise ValueError("請傳送 JSON 物件。")

            if parsed.path == "/api/chat/messages":
                if self.headers.get_content_type() != "application/json":
                    self._send_json({"status": "error", "message": "請使用 application/json。"}, status=415)
                    return
                messages = save_chat_turn(
                    CHAT_DB_PATH, payload.get("text"), payload.get("request_id"),
                    reply_generator=self.server.reply_generator,
                )
                self._send_json({"status": "ok", "messages": messages})
                return

            if parsed.path == "/api/import_case":
                # 支援直接傳入 case JSON 或指定 case_id 從 datasets/ 載入
                if "case_id" in payload and "memories" not in payload:
                    formal_path = ROOT / "datasets" / "formal" / "formal_36_cases.json"
                    dev_path = ROOT / "datasets" / "dev" / "dev_12_cases.json"
                    all_cases = []
                    if formal_path.exists():
                        all_cases.extend(json.loads(formal_path.read_text(encoding="utf-8")))
                    if dev_path.exists():
                        all_cases.extend(json.loads(dev_path.read_text(encoding="utf-8")))
                    target = next((c for c in all_cases if c["case_id"] == payload["case_id"]), all_cases[0])
                else:
                    target = payload
                res = import_case_to_db(DB_PATH, target, clear_existing=True)
                self._send_json(res)
                return

            if parsed.path == "/chat":
                text = payload.get("text", "")
                mode = payload.get("mode", "current")
                query_date = payload.get("query_date", "2026-04-05")
                hits = hybrid_search(DB_PATH, text, mode=mode, query_date=query_date)
                valid_hits = [h for h in hits if h["eligible"]]
                top_val = valid_hits[0]["value"] if valid_hits else "目前無相符紀錄"
                self._send_json({
                    "status": "ok",
                    "reply": f"根據檢索到的有效記憶：{top_val}",
                    "citations": valid_hits
                })
                return

            if parsed.path == "/corrections/preview":
                draft = create_correction_preview(
                    db_path=DB_PATH,
                    claim_id=payload["claim_id"],
                    correction_text=payload["correction_text"],
                    valid_from=payload.get("valid_from"),
                    method=payload.get("method", "D"),
                    explicit_plan=payload.get("explicit_plan")
                )
                self._send_json({"status": "ok", "preview": draft})
                return

            if parsed.path == "/corrections/confirm":
                res = confirm_correction_commit(
                    db_path=DB_PATH,
                    preview_id=payload["preview_id"],
                    request_id=payload.get("request_id"),
                    simulate_failure_step=payload.get("simulate_failure_step")
                )
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown endpoint {parsed.path}"}, status=404)
        except GeminiChatError as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except (ValueError, KeyError, TypeError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=400)
        except Exception:
            self._send_json({"status": "error", "message": "伺服器處理失敗。請檢查終端機與後端設定。"}, status=500)


def main():
    parser = argparse.ArgumentParser(description="啟動 Mori 單一 Python 後端伺服器")
    parser.add_argument("--port", type=int, default=8000, help="監聽埠號 (預設 8000)")
    parser.add_argument("--chat-mode", choices=("mock", "gemini"), default="mock",
                        help="聊天模式：mock 固定回覆；gemini 真正呼叫 API（預設 mock，避免意外使用額度）")
    parser.add_argument("--gemini-model", default="gemini-3.8-flash",
                        help="Gemini 模型名稱；可以依 AI Studio 免費額度與可用模型調整")
    args = parser.parse_args()

    try:
        gemini = GeminiChat(args.gemini_model) if args.chat_mode == "gemini" else None
    except GeminiChatError as exc:
        parser.error(str(exc))

    init_db(CHAT_DB_PATH, schema=CHAT_SCHEMA_SQL)
    init_db(DB_PATH)
    # 若資料庫為空，預設載入第一組情境
    formal_file = ROOT / "datasets" / "formal" / "formal_36_cases.json"
    if formal_file.exists():
        with get_connection(DB_PATH) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        if cnt == 0:
            cases = json.loads(formal_file.read_text(encoding="utf-8"))
            import_case_to_db(DB_PATH, cases[0], clear_existing=True)

    server = HTTPServer(("127.0.0.1", args.port), MoriRequestHandler)
    server.chat_mode = args.chat_mode
    server.model_name = args.gemini_model if gemini else None
    server.reply_generator = gemini.generate if gemini else None
    print(f"Mori 伺服器已啟動：http://127.0.0.1:{args.port}")
    print(f"聊天模式：{args.chat_mode}" + (f"（{args.gemini_model}）" if gemini else "（不呼叫外部 API）"))
    server.serve_forever()


if __name__ == "__main__":
    main()
