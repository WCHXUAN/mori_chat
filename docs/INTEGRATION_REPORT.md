# 期末展示整合修正紀錄

基礎：mori_phase1_chat-product-final.zip；核對 Mori_Final.zip 原版。保留新版目錄架構、研究腳本與評分紀錄，不替換資料集，不修改實驗分數。

## 修正

- `app.py`：改用 `backend.memory.extraction`，避免因舊模組路徑導致擷取函式未載入。
- `backend/services.py`、`backend/diary.py`：改用 `backend.memory.pipeline`、`backend.memory.retrieval`；同步修正測試的 import 與 patch 路徑。
- `backend/memory/retrieval.py`：RRF 排序移到分數計算迴圈外；保留 revision_history 檢索。
- `backend/model_router.py`：一般「最初／原訂」查詢走 original，明確詢問記錯或修訂歷程時才使用 revision_history，避免把錯誤版本誤作原先真實狀態。仍為規則判斷，不保證所有自然語句分類正確。
- `tests/test_product.py`：新增歷史查詢回歸測試（真實 SQLite 及本機 HTTP，模型回覆替身）；確認 original 排除 corrected、revision_history 保留錯誤版本及新版本。
- `tests/test_research_ready.py`：依新版 Groq 金鑰及單筆 Ollama 向量快取介面更新測試，仍測試續跑、去重、快取及模型 digest 區隔。
- 同學新增的 `diary_edit.py` 原型依賴不存在的資料庫函式及未接入 API；原檔保留於 `docs/experimental/diary_edit.py.disabled`，避免被誤當作正式功能。既有日記手寫儲存、事實預覽確認及同步流程保留。
- 更新架構及閱讀指南的路徑。README、研究文件中的歷史紀錄不作為本次測試結果。

## 本次驗證

`python -m unittest discover -s tests -v`：151 項，147 通過，4 錯誤（缺少 OpenAI SDK；HTTP budget 測試另依賴 Groq SDK），無其他失敗、無略過。沒有偽造測試結果或跳過錯誤以宣稱全數通過。

未能完成的四項：
- test_gemini_timeout_is_used_for_each_model_and_cached
- test_live_acceptance_http_budget_stops_before_sending_and_persists_counts
- test_request_journal_recovers_success_after_crash_and_separates_repeat_and_group
- test_unknown_remote_outcome_is_not_resent

缺少 OpenAI、Groq、jieba、holidays 等套件；安裝嘗試未取得可用發行檔。BM25 測試使用可用的備援斷詞。未呼叫真實 Gemini/Groq/Ollama 服務，亦未重新執行正式研究實驗。資訊擷取的完整性、日記生成品質和複雜情境仍待真實模型驗收。

本機 HTTP 整合測試已通過的範圍包括：帳號隔離、聊天儲存、擷取／日記生成（固定擷取與模型替身）、日記手動保存、來源連結、修正預覽、取消、確認、跨筆記同步、重複提交、故障回滾、版本衝突、歷史查詢。這不是實際瀏覽器點擊或真實模型端到端驗收。
