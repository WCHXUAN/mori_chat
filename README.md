# Mori — 具長期記憶與可追溯修正機制的個人 AI 聊天與日記系統

Mori 是一個以 Python 與 SQLite 打造的個人 AI 聊天、自動日記整理與個人紀錄系統。系統將日常對話轉為具版本與有效時間區間的結構化長期記憶，並提供可追溯原始對話的日記生成、預覽式原子修正交易，以及可重現的記憶修正研究實驗管線（B／C／D 組比較）。

> **快速上手**：首次啟動與展示檢查請優先參考 `docs/DEMO_START.md`（展示啟動指南）；完整模組與資料表設計請見 `docs/ARCHITECTURE.md`（系統架構說明）。

## 核心功能

- **多模型聊天與時間感知混合檢索**：透過 `ModelRouter` 支援 Gemini、Groq、OpenAI、OpenRouter、Ollama、自訂相容端點與離線 Mock 模式；檢索階段結合台北時區有效期間檢查（`valid_from <= 查詢時刻 < valid_to`）、BM25 關鍵詞評分與向量餘弦相似度，以 RRF（Reciprocal Rank Fusion）融合排序。
- **結構化長期記憶擷取**：支援手動觸發或背景自動批次擷取（累積 8 則訊息或閒置 10 分鐘），透過 Pydantic Structured Output 擷取事實，並執行逐字引文驗證、台北日期換算、語意去重與衝突偵測。
- **可追溯日記與個人紀錄**：自動生成當日日記與跨日主題個人紀錄，每筆句子皆透過 `note_claims` 與 `claim_sources` 對應至原始對話與記憶版本；支援自由手寫編輯（保留未修改句子的 ID 與來源）及版本歷史備份（`note_history`）。
- **預覽式原子修正交易**：區分**理解錯誤**（舊版標為 `corrected`）、**狀態改變**（舊版標為 `historical` 並結束有效期）、**措辭潤飾**（僅修改選取句）與**維持原狀**。所有記憶、檢索索引、直接引用句與稽核紀錄皆於單一 SQLite 交易內同步提交，失敗時自動回滾。
- **歷史與修訂歷程查詢**：支援查詢目前有效狀態、事件最初／原訂狀態（`original`），以及曾經記錯與修訂歷程（`revision_history`）。
- **研究與消融實驗框架**：內建開發（12 案）、正式（36 案）與探索（10 案）資料集，支援隔離 SQLite 快照重播、B／C／D 三組公平比較、RQ1–RQ3 評分與統計分析腳本。

## 系統架構

```mermaid
flowchart LR
  UI["前端介面（聊天、日記、個人紀錄）"] --> HTTP["app.py 與 Session 驗證"]
  HTTP --> Chat["chat.py 與 model_router.py"]
  HTTP --> Diary["backend/diary/ 日記與編輯"]
  HTTP --> Services["services.py 修正預覽與提交"]
  Chat --> Retrieval["memory/retrieval.py 混合檢索"]
  Diary --> Pipeline["memory/extraction.py 與 pipeline.py"]
  Pipeline --> DB[("database.py 與 SQLite")]
  Chat --> DB
  Diary --> DB
  Services --> DB
  Retrieval --> DB
```

## 環境需求與安裝

- Python 3.10+（整合測試環境為 Python 3.13）
- 依賴套件見 `requirements.txt`：`holidays`、`openai`、`pydantic`、`tzdata`、`jieba`

### 1. 建立虛擬環境並安裝套件

**Windows（PowerShell）**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 離線基本啟動檢查（Mock 模式）

不需要雲端 API Key，可用於確認介面與基本流程：

```powershell
# Windows PowerShell
$env:MORI_DB_PATH = "$PWD\data\demo_mock.db"
.\.venv\Scripts\python.exe app.py --chat-mode mock --embedding bm25 --no-auto-extract
```

```bash
# macOS / Linux
MORI_DB_PATH="./data/demo_mock.db" python app.py --chat-mode mock --embedding bm25 --no-auto-extract
```

啟動後於瀏覽器開啟 `http://127.0.0.1:8000`（Mock 模式僅用於介面與流程檢查，非真實 AI 回覆）。

### 3. 真實模型啟動（展示／正式模式）

預設產品配置為 Gemini 聊天搭配 Groq／Gemini 擷取與向量檢索（請依實際 API 帳戶權限與額度設定金鑰）：

```powershell
# Windows PowerShell
$env:GEMINI_API_KEY = "填入你的 Gemini API Key"
$env:GROQ_API_KEY = "填入你的 Groq API Key"
$env:MORI_DB_PATH = "$PWD\data\demo_live.db"
.\.venv\Scripts\python.exe app.py --chat-mode gemini --embedding gemini
```

若要使用本機 Ollama 向量服務（`bge-m3`），請先啟動 Ollama 並執行 `ollama pull bge-m3`，啟動時指定 `--embedding ollama`。若向量 API 受限，也可改用 `--embedding bm25`（純關鍵詞檢索）。

## 環境變數與啟動參數

### 常用環境變數（參考 `.env.example`）

| 變數名稱 | 說明 | 預設值 |
| --- | --- | --- |
| `GEMINI_API_KEY` | Google Gemini API 金鑰 | — |
| `GROQ_API_KEY` | Groq API 金鑰 | — |
| `OPENAI_API_KEY` | OpenAI API 金鑰 | — |
| `MORI_DB_PATH` | SQLite 資料庫檔案路徑 | `data/mori.db` |
| `EMBEDDING_PROVIDER` | 向量來源（`bm25`、`mock`、`ollama`、`openai`、`gemini`） | 依啟動模式決定 |
| `GEMINI_EMBEDDING_MODEL` | Gemini Embedding 模型名稱 | `gemini-embedding-001` |
| `EMBEDDING_MODEL` | OpenAI Embedding 模型名稱 | `text-embedding-3-small` |
| `OLLAMA_EMBEDDING_MODEL` | Ollama Embedding 模型名稱 | `bge-m3` |
| `OLLAMA_HOST` | 本機 Ollama 服務位址 | `http://127.0.0.1:11434` |

### 主要啟動參數（`app.py`）

| 參數 | 說明 | 預設值 |
| --- | --- | --- |
| `--port` | 本機 HTTP 監聽埠號 | `8000` |
| `--chat-mode` | 聊天供應商（`gemini`、`groq`、`openai`、`openrouter`、`ollama`、`compatible`、`mock`） | `gemini` |
| `--gemini-model` | Gemini 模型名稱 | `gemini-3.5-flash-lite` |
| `--groq-model` | Groq 模型名稱 | `openai/gpt-oss-20b` |
| `--openai-model` | OpenAI 模型名稱 | `gpt-4.1-mini` |
| `--ollama-model` | Ollama 本機模型名稱 | `qwen3:4b-instruct` |
| `--embedding` | 記憶檢索向量來源（覆寫 `EMBEDDING_PROVIDER`） | `None` |
| `--auto-extract` / `--no-auto-extract` | 是否啟用背景自動批次擷取（每 60 秒檢查一次） | `False` |

## 專案目錄結構

```text
.
├── app.py                   # 單一 Python HTTP 伺服器入口與 API 路由
├── requirements.txt         # Python 套件依賴清單
├── .env.example             # 環境變數設定範例
├── backend/
│   ├── auth.py              # 帳號註冊、密碼雜湊與 HttpOnly Session Cookie
│   ├── chat.py              # 聊天回合儲存與請求去重
│   ├── database.py          # SQLite Schema、交易管理與查詢函式
│   ├── model_router.py      # 多模型供應商路由、逾時切換與檢索意圖判斷
│   ├── services.py          # 記憶修正預覽、版本核對與原子提交
│   ├── temporal.py          # 台北時區有效期間與日期區間處理
│   ├── agent_tools.py       # 代理工具定義與執行
│   ├── diary/               # 日記生成、來源比對、驗證與手寫編輯模組
│   ├── memory/              # 記憶擷取、管線、衝突偵測、混合檢索與向量索引
│   └── models/              # 各家 LLM 介面適配器與 Mock 實作
├── static/                  # 前端介面（index.html、product.js、demo.js、mori.css）
├── datasets/                # 開發（12）、正式（36）、探索（10）與研究協定資料集
├── scripts/                 # 研究實驗執行、評分、資料集建置與消融腳本
├── tests/                   # 單元測試與本機 HTTP 整合測試套件
├── research_results/        # 固定回放、先導與探索實驗輸出紀錄
└── docs/                    # 系統架構、展示指南、整合紀錄與研究協定文件
```

## 測試與驗證狀態

執行完整離線測試套件：

```bash
python -m unittest discover -s tests -v
```

### 整合測試紀錄摘要

依據 `docs/INTEGRATION_REPORT.md`（本次整合測試紀錄），於離線環境執行 `tests/` 共 **151 項測試**：

- **147 項通過**：涵蓋帳號隔離、聊天儲存、擷取與日記生成（替身模型）、日記手動保存、來源連結、修正預覽／取消／確認、跨筆記同步、重複提交防護、故障回滾、版本衝突偵測與歷史／修訂查詢。
- **4 項因離線環境缺少外部 SDK（OpenAI／Groq）而未完成**：逾時快取、HTTP 額度預算、崩潰後請求日誌恢復與未知遠端狀態重送防護。

> 離線整合測試使用固定回覆替身，實際模型之擷取完整性、日記生成品質與複雜修正語意仍需搭配真實 API 進行端到端驗收。

## 研究實驗工具

專案保留完整的研究協定、資料集與評分腳本（詳見 `docs/RESEARCH_PROTOCOL.md` 與 `docs/FORMAL_READY.md`）：

```bash
# 稽核研究資料集與規則
python -X utf8 scripts/run_research_protocol.py audit

# 產生正式實驗執行與額度計畫（不發送 API）
python -X utf8 scripts/run_research_protocol.py plan

# 執行研究協定相關單元測試
python -X utf8 -m unittest discover -s tests -p test_research_protocol.py -v
```

### 實驗進度總覽

| 項目 | 目前狀態 |
| --- | --- |
| 開發／正式／探索資料固定計畫回放 | 已完成（系統機制驗證） |
| 真實模型先導實驗（3 例） | 已完成先導觀察 |
| 真實向量探索實驗 | 已完成 2／10 組 |
| 正式研究實驗（RQ1–RQ3）與雙人人工評分 | 待執行 |

## 已知限制與待改進項目

- **複雜修正與分類變更**：涉及跨記憶分類的複雜修正情境，偶爾可能無法直接建立預覽或需人工補充確認。
- **語意去重與推論邊界**：相同事實若以不同 `relation` 名稱表示，或同時成立的資訊，仍仰賴模型語意判斷，可能出現重複保存、誤判衝突或將學習事項誤歸為興趣的情況。
- **擷取完成判定與日記涵蓋**：少數情況下資訊已入庫但訊息仍標記未完成，或日記生成遺漏部分聊天細節；部分個人紀錄句型與錯誤提示顯示位置仍有優化空間。
- **時間格式一致性**：原始訊息來源顯示時間尚未全面統一轉換為台灣時間（UTC+8）。

## 專案文件清單

| 文件路徑 | 內容說明 |
| --- | --- |
| `docs/DEMO_START.md` | Windows／VS Code 啟動步驟與期末展示檢查清單 |
| `docs/ARCHITECTURE.md` | 系統資料表設計、檢索演算法、擷取規則與修正交易細節 |
| `docs/STUDY_GUIDE.md` | 程式碼建議閱讀順序與報告準備指南 |
| `docs/INTEGRATION_REPORT.md` | 期末展示整合修正項目與離線驗證明細 |
| `docs/RESEARCH_PROTOCOL.md` | B／C／D 組設計、RQ1–RQ3 判分標準與先導實驗觀察 |
| `docs/FORMAL_READY.md` | 正式實驗鎖定流程、評分與模型設定 |
| `docs/TEST_REPORT.md` | 測試報告與真實驗證限制紀錄 |
