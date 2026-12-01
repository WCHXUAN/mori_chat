# Mori 程式閱讀與報告準備

閱讀最新核心流程時，請分開看「擷取未完成」與「日記生成失敗」。原始聊天可以支持日記，但無法直接當成已確認記憶；句子來源存在也不等於內容正確。新版產品另做支持檢查，並用拒絕票價捏造的測試示範差別。個人紀錄整理與日記仍共用記憶及句子引用，模型改寫不會另建事實庫。真實驗證限制及呼叫方案見 TEST_REPORT.md 最新章節。

## 建議閱讀順序

1. 從 `app.py` 的 `do_GET`、`do_POST` 找到瀏覽器送出的 API。理解 `_require_user` 如何由 Cookie 找到帳號。
2. 接著讀 `backend/chat.py` 的 `save_chat_turn(db_path, text, request_id, reply_generator, user_id)`。輸入一輪聊天，輸出使用者及助理訊息。資料庫同時寫兩筆，重送會回傳先前結果。
3. 讀 `backend/memory/extraction.py` 的 `ExtractedFact`，再讀 `backend/memory/pipeline.py` 的 `run_extraction_batch`、`fact_to_candidate`、`merge_candidate`。追蹤一段原話如何變成記憶與來源。
4. 讀 `backend/memory/retrieval.py` 的 `hybrid_search`。輸入文字、使用者與日期，輸出排名後的有效版本。`ModelRouter.generate` 將前幾筆記憶交給聊天模型。
5. 讀 `backend/diary.py` 的 `read_diary`、`validate_diary`、`edit_diary`。前兩者為每個生成句保留來源，最後一個比對手寫文字並留存歷史。
6. 研究核心是 `backend/services.py` 的 `preview_note_correction`、`confirm_correction_commit`，以及 `backend/database.py` 的 `db_get_correction_context`、`db_commit_correction`。對照筆記如何找到引用，預覽在何處保存，以及確認時核對的版本。
7. 最後讀 `scripts/run_research_protocol.py` 的 `run_trial`、`followup`，對照三組共同輸入與 D 的額外檢查。`scripts/import_and_replay.py` 則用預先寫定的計畫檢查共用資料庫更新。

`auth.py`、`backend/models/` 和 `static/index.html` 屬於一般應用程式功能。了解它們如何擷取 Session、呼叫供應商與發送 API 即可。`mori.css` 是編譯後的網頁樣式。

## 從操作追到 SQLite

選日期時先讀 `GET /api/diary`，接著依整理狀態呼叫 `POST /api/diary/generate`。可對照 SQLite 的 `source_hash`、`source_manifest`、`note_history` 與 `extraction_failures`，理解重開快取、增量追加及先保存合法資訊的行為。

選一句日記並補充改期原因時，瀏覽器將句子 ID、反白片段及說明送往 `/corrections/preview`。後端先核對片段屬於原句，再由 `note_claims` 與 `claim_sources` 取得相連的事實與句子。按確認時送預覽與請求 ID。版本相符時更新 `memories`、`memory_search`、`note_claims`、`claim_sources` 與 `revisions`。任何一步拋出例外，SQLite 回滾。手寫事實若衝突，先回答待確認項目再改記憶。

## 可用來練習的四個問題

- **BM25 與向量為什麼要並用？** BM25 對原文中的人名、數字和關鍵詞敏感。向量提供文字改寫的相似性。RRF 加總各自名次的倒數，避免直接相加尺度不同的分數。可以在 EXP 逐案的 `ranking`、`returned` 比較三種排名。
- **為何理解錯誤及改期要分開？** 理解錯誤的舊值本來就錯，因此改為 `corrected`。改期前的安排曾經成立，因此保留 `historical` 和它的結束日期。可檢查同事件改期前後的兩次查詢。
- **請求重送為什麼不會重複修改？** `revisions` 的主鍵包含帳號和請求 ID。確認查詢先前結果，SQLite 短交易內也重新核對。HTTP 整合測試會重送同一組 ID。
- **資料來源驗證能證明什麼？** ID 與引文驗證能確保找到原始證據。人物、語氣及價值有沒有推錯，仍需以該句和上下文逐項覆核。這是 RQ1 需要實際標註的部分。

## 操作與展示

用虛構例子說「4 月 10 日跟小安看展，集合地點是展館入口」，整理記憶並產生日記。再從同一資訊的選句提出「我剛才說的是 4 月 12 日」。確認之前先取消一次，檢查日記及主題紀錄。再次確認後，從來源查閱修正說明，再問 Mori 活動日期。用另一個例子陳述「原本是 4 月 10 日，今天改成 4 月 12 日」，對照歷史日期及目前日期的結果。

課程 Word 報告可用前段架構和研究方法整理執行步驟，後段直接引用 TEST_REPORT.md 的驗證與限制。教師要求另繳交投影片並由兩位組員上台報告。
