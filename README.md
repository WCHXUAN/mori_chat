
# Mori｜目前開發進度

更新日期：2026/11/26（合併 mori 與 mori_project）

## 一、目前整體狀態

Mori 目前已完成多使用者登入與資料隔離、可切換的聊天模型層（Mock／Ollama／Gemini／OpenAI）、Agent 工具呼叫、近期上下文管理及 SQLite 聊天儲存，並已合併 Groq 結構化資訊擷取模組（`backend/extraction.py`）。

資訊擷取目前可獨立執行，也可由登入後的 `POST /api/extract` 呼叫，但尚未接入聊天流程，也未寫入長期記憶。

AI 自動整理日記、跨對話長期記憶、記憶修正同步及「我的」個人紀錄尚未完成整合。

狀態說明：
- ✅ 已完成或已有可用功能
- 🟡 已有部分實作或研究原型
- ⬜ 尚未實作

---

## 二、已完成功能 ✅

### 1. 前端介面
- [x] Mori 原本的網頁介面
- [x] 聊天、筆記、我的三個主要入口
- [x] 聊天訊息顯示
- [x] 本機聊天與示範模式切換
- [x] Gemini 回覆狀態及錯誤提示

### 2. Python 後端
- [x] `app.py` HTTP 伺服器
- [x] 前後端 API 通訊
- [x] 聊天訊息接收與處理
- [x] SQLite 資料庫初始化
- [x] 聊天紀錄讀取與儲存
- [x] 使用 request_id 防止重複提交

### 3. Gemini AI
- [x] 安裝 google-genai SDK
- [x] 設定 GEMINI_API_KEY 環境變數
- [x] 由 Python 後端呼叫 Gemini
- [x] Gemini 自然聊天
- [x] 最近 12 則訊息作為聊天上下文
- [x] Gemini 與固定回覆模式切換
- [x] 基本 API 錯誤處理
- [x] 改善 AI 回應速度（本機測試成功）

### 4. 聊天儲存
- [x] 使用者訊息儲存
- [x] AI 回覆儲存
- [x] 重新整理後讀取聊天紀錄
- [x] 帳號、Session、聊天、記憶與筆記共用 data/mori.db

---

## 三、部分完成的功能 🟡

### 1. 記憶檢索
- [x] BM25 搜尋程式
- [x] 向量相似度搜尋程式(有模擬向量搜尋，尚非完整的正式語意檢索)
- [x] RRF 排名融合
- [x] 記憶有效時間篩選(有日期與版本規則，還需要整合和完善)
- [ ] 將記憶檢索接入真實 Gemini 聊天

### 2. 記憶資料庫
- [x] memories 記憶資料表
- [x] memory_sources 來源資料表
- [x] memory_search 搜尋索引資料表
- [x] revisions 修改歷史資料表
- [x] 記憶版本與時間欄位
- [ ] 從真實聊天自動擷取並新增記憶
- [ ] 讓新聊天使用最新有效記憶

### 3. 記憶修正
- [x] 研究用修正預覽 API
- [x] 研究用確認更新 API
- [x] 基本版本檢查
- [x] 資料庫交易及回滾機制
- [ ] 將真實筆記修正介面接上後端
- [ ] 多輪修正草稿永久保存
- [ ] 自動搜尋並同步受影響筆記

### 4. 筆記與「我的」
- [x] 筆記展示介面
- [x] 日期筆記示範
- [x] 主題筆記示範
- [x] 個人偏好與人物關係示範
- [ ] 連結真實聊天資料
- [ ] 真正自動整理及更新內容

### 5. 研究測試
- [x] 12 組開發案例資料
- [x] 36 組正式比較案例資料
- [x] 10 組探索案例資料
- [x] B／C／D 比較腳本
- [ ] 真實 AI 整理與修正流程驗收
- [ ] 整合後重新執行完整評估

---

## 四、尚未完成功能 ⬜

### 1. AI 資訊擷取（已有基礎，尚未整合）
已完成（見下方「AI 資訊擷取」章節）：
- [x] Groq Structured Output（openai/gpt-oss-20b）
- [x] Pydantic 資料格式與九種資訊分類
- [x] 確定程度、時間性質、原始時間文字
- [x] source_quote 原文存在性驗證
- [x] 離線單元測試與 `/api/extract` 端點

尚未完成：
- [ ] 驗證 source_quote 與擷取內容的語意一致性
- [ ] 保存原始訊息來源 message_id
- [ ] 聊天後自動擷取，並使用近期上下文輔助
- [ ] 判斷新增、補充、更正、狀態改變
- [ ] 將結構化資訊寫入長期記憶資料庫
- [ ] 完整擷取測試集與正式準確率評估

### 2. 長期記憶與跨對話
- [ ] 自動建立及辨識事件 ID
- [ ] 相同事件跨日期整合
- [ ] 避免重複建立記憶
- [ ] 目前話題狀態管理
- [ ] 長聊天摘要
- [ ] RAG 長期記憶檢索
- [ ] 依最新有效版本回答
- [ ] 跨對話資訊更正

### 3. AI 自動整理日記
- [ ] 「整理今天」功能
- [ ] 從聊天擷取值得記錄的資訊
- [ ] 保留原意的輕度整理
- [ ] 不自行增加情緒或未提及的事實
- [ ] 保留資訊的不確定性
- [ ] 每句整理內容連結來源
- [ ] 人物、日期、數量與語意一致性檢查
- [ ] 只更新受影響的段落
- [ ] 避免每次重寫整篇日記

### 4. 日記手動編輯
- [ ] 新增空白日記
- [ ] 自行輸入標題與內容
- [ ] 在兩句或兩段之間插入文字
- [ ] 編輯、刪除及儲存內容
- [ ] AI 文字與手寫文字共同排版
- [ ] 保護使用者手寫原文
- [ ] 日記修改版本紀錄

### 5. 日記與記憶同步
- [ ] 比較手動修改前後內容
- [ ] 區分文字潤飾與事實更正
- [ ] 偵測新資訊與現有記憶衝突
- [ ] 顯示是否同步記憶的建議
- [ ] 使用者確認後更新正式記憶
- [ ] 保留舊版本與歷史來源
- [ ] 同步更新搜尋索引

### 6. 筆記內小型修正區域
- [ ] 點選或反白筆記句子
- [ ] 在筆記內展開修正區域
- [ ] 不跳回主要聊天室
- [ ] 支援多輪補充
- [ ] 保存修正草稿
- [ ] 修正前後差異預覽
- [ ] 取消修改
- [ ] 確認修改
- [ ] 手寫內容衝突提醒
- [ ] 跨筆記同步與版本管理

### 7. 「我的」長期個人紀錄
- [ ] 自動累積生活與偏好
- [ ] 重要人物與人際關係
- [ ] 持續進行的事項
- [ ] 人物與事件時間歷程
- [ ] 跨日記與聊天整合
- [ ] 歷史版本回查
- [ ] 與每日紀錄共用事實來源

### 8. 多人使用與安全
- [x] 使用者登入
- [x] 各使用者聊天資料隔離
- [x] 各使用者日記與記憶隔離
- [ ] 修正權限檢查
- [ ] API 使用量限制
- [ ] 資料刪除與隱私設定
- [ ] 正式部署安全檢查

### 9. 其他優化
- [ ] Gemini 串流回覆
- [ ] 上下文 Token 預算管理
- [ ] AI 擷取與日記整理背景工作
- [ ] API 呼叫次數與耗時紀錄
- [ ] 自動化整合測試

---

## 五、接下來建議的開發順序

### 第三階段：AI 資訊擷取
目標：讓 Gemini 從聊天中擷取人物、事件、日期、確定程度及來源，產生結構化 JSON 並保存。

### 第四階段：長期記憶
目標：建立事件關聯與跨對話記憶，讓 Mori 不只記得最近 12 則訊息。

### 第五階段：AI 日記整理
目標：將聊天資訊輕度整理成每日紀錄，保留原意、來源及時間歷程。

### 第六階段：日記編輯
目標：支援使用者自由書寫、在任意位置插入文字，並保護手寫內容。

### 第七階段：記憶修正
目標：支援多輪補充、取消、預覽、確認，以及跨筆記同步。

### 第八階段：「我的」
目標：將人物、偏好與持續事項整合成可隨時間成長的個人紀錄。

### 第九階段：多人使用與驗收
目標：完成資料隔離、安全檢查、B／C／D 正式實驗及期末展示。

---

## 六、目前最重要的結論

Mori 已經完成：

**前端聊天 → Python 後端 → Gemini API → SQLite 聊天儲存**

下一個核心目標是：

**聊天 → AI 資訊擷取 → 長期記憶 → 日記整理 → 記憶修正與同步**

目前最優先開發的是「AI 結構化資訊擷取」，這會成為後續長期記憶、跨對話整理及日記自動生成的基礎。


## LLM Chat：雲端／本地模型切換（新增）

聊天頁右上方的「模型設定」可在執行期間切換模型供應商：

- **本地 Ollama**：預設 `qwen3:4b`。先安裝並啟動 Ollama，再執行 `ollama pull qwen3:4b`。
- **雲端 Gemini**：在啟動 Mori 的同一個終端機設定 `GEMINI_API_KEY`。
- **Mock**：不呼叫模型，供介面與聊天儲存測試。

### Fedora／Linux 本地模型準備

```bash
ollama serve
# 另一個終端機
ollama pull qwen3:4b
```

Mori 預設連線 `http://127.0.0.1:11434` 的 Ollama API。若尚未啟動 Ollama，模型設定面板會顯示無法連線。

### 啟動 Mori

```bash
python3 app.py --port 8000
```

開啟 `http://127.0.0.1:8000`，點選聊天頁右上方「模型設定」，選擇供應商、確認模型名稱後按「套用模型」。設定目前只在 Mori 程序執行期間有效，重新啟動後會回到啟動參數指定的預設值。

也可以用啟動參數指定預設模型：

```bash
python3 app.py --chat-mode ollama --ollama-model qwen3:4b
python3 app.py --chat-mode gemini --gemini-model gemini-3.8-flash
```

Gemini API Key 僅由後端環境變數讀取，不會傳到瀏覽器。Ollama 使用本機 HTTP API；Qwen3 請求會附加 `/no_think`，並設定 `think: false`（依 Ollama 版本而定）。

### Gemini 自動切換本地備援

選擇 Gemini 作為主要聊天模型時，Mori 會先等待 Gemini 最多 20 秒：

- Gemini 正常回覆：直接使用 Gemini 回覆。
- Gemini API 發生錯誤（例如金鑰、配額、網路或模型錯誤）：改用 Ollama 本地模型。
- Gemini 超過 20 秒仍未回覆：改用 Ollama 本地模型。
- 預設備援模型為 `qwen3:4b`；請先啟動 Ollama 並下載該模型。

可透過啟動參數調整等待時間及備援模型：

```bash
python3 app.py --chat-mode gemini --gemini-model gemini-3.8-flash \
  --gemini-timeout 20 --fallback-ollama-model qwen3:4b
```

注意：Gemini SDK 的同步請求在本地等待逾時後無法保證被遠端取消；Mori 會停止等待其結果並啟動本地備援。原 Gemini 請求可能仍在背景完成，其回覆會被忽略。若本地 Ollama 也無法使用，聊天會回傳錯誤而不會假裝已成功。自動切換資訊會附在該次回覆開頭。


## 代理工具（記憶、日期、節日與計算機）

工具定義集中於 `backend/agent_tools.py`，所有工具都可透過登入後的 API 執行：

- `GET /api/tools`：取得工具名稱、說明及 JSON 參數結構。
- `POST /api/tools/execute`：執行工具，JSON 格式為 `{"name":"calculate","arguments":{"expression":"(12+8)*3"}}`。

目前提供：
- `search_memories`：依目前使用者搜尋長期記憶。
- `write_memory`：將記憶寫入目前使用者的資料範圍。
- `get_date_info`：查詢日期、星期、週數及距離今天的天數；預設時區為 `Asia/Taipei`。
- `search_holidays`：查詢台灣（預設）或其他支援國家的節日資料，可指定年份、日期範圍及名稱關鍵字。
- `calculate`：安全計算基本數學算式，不使用 `eval`，不接受變數、函式呼叫或任意程式碼。

安裝節日資料套件：

```bash
python -m pip install -r requirements.txt
```

工具 API 需要先登入。使用者 ID 由後端 Session 決定，不能由請求參數指定，避免跨帳號讀寫記憶。


## 統一模型 Adapter 與 Agent Tool Calling

模型呼叫統一使用 `backend/models/` 中的 Adapter，透過 OpenAI Python SDK 的 Chat Completions 介面呼叫不同供應商：

- Ollama 相容端點：`http://127.0.0.1:11434/v1`
- Gemini OpenAI-compatible 端點：`https://generativelanguage.googleapis.com/v1beta/openai/`
- OpenAI 端點：`https://api.openai.com/v1`
- Groq 端點：`https://api.groq.com/openai/v1`（需設定 `GROQ_API_KEY`，預設模型 `openai/gpt-oss-20b`，可用 `GROQ_MODEL` 或 `--groq-model` 覆寫）

各供應商仍由自己的服務提供模型；使用 OpenAI SDK 不代表請求會送到 OpenAI。Gemini 失敗時仍可依原設定切換到 Ollama。

### 安裝與環境變數

```bash
python -m pip install -r requirements.txt
# 使用 Gemini 時設定 GEMINI_API_KEY
# 使用 OpenAI 時設定 OPENAI_API_KEY
```

### 啟動方式

```bash
python app.py --chat-mode ollama --ollama-model qwen3:4b-instruct
python app.py --chat-mode gemini --gemini-model gemini-3.8-flash
python app.py --chat-mode openai --openai-model gpt-4.1-mini
python app.py --chat-mode groq --groq-model openai/gpt-oss-20b
```

### Agent 工具流程

聊天時，ModelRouter 會把 `AGENT_TOOL_DEFINITIONS` 轉成 OpenAI Function Calling 格式。模型提出 `tool_calls` 後，由後端 `execute_agent_tool()` 執行，再把工具結果以 `role=tool` 傳回模型，直到模型產生自然語言回答或達到工具呼叫輪數上限（預設 5 輪）。記憶工具的 `db_path` 與 `user_id` 一律由已驗證的登入 Session 注入，不接受模型自行指定。

可用工具：`search_memories`、`write_memory`、`get_date_info`、`search_holidays`、`calculate`。長期記憶寫入另要求使用者訊息明確包含保存/記住意圖。

### 測試

```bash
# Groq Adapter 離線單元測試
python -m unittest -v test_groq_adapter
# 連真實模型，確認會呼叫工具（可加 --provider groq/ollama/gemini/openai）
python test_model_tools.py --provider groq
```

```bash
# 不需 API Key 或 Ollama 的離線單元測試
python -m unittest -v test_agent_tool

# 實際測試 Ollama Function Calling（先啟動 Ollama 並下載支援工具呼叫的模型）
python test_agent_tool.py --live
```

注意：各模型是否能正確產生工具呼叫，仍取決於模型本身與供應商端點的支援程度。離線單元測試驗證工具定義轉換、工具執行及工具結果回傳流程，不等於已完成雲端或本機模型的端到端連線測試。


## AI 資訊擷取（Groq Structured Output）

由原 mori_project 合併而來，位於 `backend/extraction.py`。

- 模型：Groq `openai/gpt-oss-20b`，`reasoning_effort="low"`，以 JSON Schema 限制輸出。
- 輸出：`ExtractionResult.facts`，每筆 `ExtractedFact` 包含 `fact_type`（九種）、`subject`、`event`、`relation`、`value`、`modality`（已確定／不確定／待確認／意向）、`time_expression`、`temporal_scope`、`source_quote`。
- 驗證：Pydantic 驗證格式；`source_quote` 必須逐字出現在輸入訊息，否則丟棄整次結果。
- 錯誤：一律轉成 `ExtractionError`（缺金鑰、缺套件回 503；API 失敗、格式或原文驗證失敗回 502），不洩漏金鑰或 SDK 細節。
- 環境變數：`GROQ_API_KEY`（不可寫入程式碼或上傳 GitHub）。

```bash
python -m pip install -r requirements.txt
# 離線單元測試（不需 API Key）
python -m unittest -v test_extraction
# 實際呼叫 Groq
python test_extraction.py --live
python test_groq.py   # 自然聊天與速度測試
```

API（需登入，不寫入記憶）：

```
POST /api/extract   {"text": "我昨天很累"}
```

已知限制（沿用 mori_project 開發紀錄）：偶爾遺漏人物關係或重要資訊、把他人偏好誤認為使用者偏好、relation／value 欄位不一致、時間性質判斷錯誤。原文存在性驗證無法保證語意正確，尚未做正式準確率評估。

## 合併說明

- 以 `mori/` 為主幹：保留多使用者資料庫（`backend/database.py`、`auth.py`）、`model_router.py` 與 `agent_tools.py`。
- 從 `mori_project/` 帶入：`backend/extraction.py`、`test_extraction.py`、`test_groq.py`。
- 未帶入：`backend/gemini_chat.py`（已由 `model_router` 取代）、`mori_project` 的舊版資料庫與 `chat.db`、舊版 `index.html`、`database.py`／`services.py`。
- 三份研究資料集兩邊完全相同，未做變更。
- 下一步：把擷取結果轉成 `memories`／`memory_sources` 資料（長期記憶管理階段），並將 Groq 做成 `model_router` 的另一個 Adapter。

## 降低 Token 用量

- **固定開銷**：每次請求都會送系統提示與工具定義（約 1,100 tokens，原約 1,300）。工具描述已精簡，並移除與 `get_date_info` 重複的 `today` 工具（執行端仍保留相容）。
- **Groq 預設低推理與輸出上限**：`openai/gpt-oss-*` 會自動帶 `reasoning_effort=low`，並設定 `max_completion_tokens=1024`。可用環境變數調整：`GROQ_REASONING_EFFORT`（空字串停用）、`GROQ_MAX_COMPLETION_TOKENS`（0 代表不限制）。其他供應商不受影響。
- **歷史縮短**：每次只帶最近 6 則訊息、每則最多 1,000 字（`ModelRouter.HISTORY_MESSAGES`／`HISTORY_MAX_CHARS`）。
- **簡短回覆**：系統提示要求預設 1～3 段。
- **Prompt caching**：Groq 對 `gpt-oss-20b` 自動快取相同前綴，請保持系統提示與工具定義內容、順序穩定，不要把日期或使用者資訊放進系統提示。
- `python test_model_tools.py --provider groq` 會印出每題與總計的輸入（含快取）、輸出（含推理）用量，可用來比較調整前後。
