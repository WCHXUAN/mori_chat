# mori — 具來源追溯與修正機制的對話記憶與主題筆記系統（第 8 組完整專案包）

組員：吳晨瑄 (A1135509)、楊翊群 (A1135505)

## 先做第 1 關：讓聊天紀錄存下來

解壓縮後，在 VS Code 開啟 `mori_project` 資料夾。從「終端機 → 新增終端機」執行以下指令，確認目前的資料夾裡看得到 `app.py`。

```powershell
# Windows
py app.py --port 8000
```

```bash
# macOS 或 Linux
python3 app.py --port 8000
```

到瀏覽器開啟 <http://127.0.0.1:8000>。送出「今天我喝了無糖烏龍茶」，看到 Mori 的固定回覆後重新整理。你輸入的句子和 Mori 的回覆都會出現。也可以在終端機按 Ctrl+C 停止伺服器，再用原指令啟動一次，確認資料仍然讀得回來。

這一步不需要安裝額外的 Python 套件，也不需要 API 金鑰。Mori 會使用固定回覆，讓你專心看懂訊息怎麼保存。原有展示可以從聊天右上角的「⋯ → 試用示範對話」進入，展示用的筆記和記憶案例也可從底部頁籤查看。

| 看哪個檔案 | 對照哪個動作 |
|---|---|
| `static/index.html` | `sendSavedChat()` 將文字送到後端，`loadSavedChat()` 在開頁時讀回紀錄。 |
| `app.py` | `POST /api/chat/messages` 接收送出的文字，`GET /api/chat/messages` 提供聊天紀錄。 |
| `backend/chat.py` | `save_chat_turn()` 把使用者訊息與固定回覆一起寫進 SQLite，`load_messages()` 依儲存順序讀回。 |
| `data/chat.db` | 一般聊天的資料庫，首次啟動時建立。測試案例使用 `data/mori.db`。 |

## 一、專案目錄結構

```text
mori_project/
├── app.py                        # 單一 Python 網頁與 REST API 後端伺服器
├── backend/
│   ├── database.py               # SQLite 10 張必要資料表 Schema 與原子短交易管理
│   ├── chat.py                   # 一般聊天讀取、保存與固定回覆
│   ├── llm_client.py             # LLM 與 Embedding 介接（內建免金鑰 Mock 模式 + 支援 OpenAI API 切換）
│   ├── retrieval.py              # BM25 (k1=1.5, b=0.75) + 向量餘弦相似度 + RRF 排名融合 + 時間與週期核對
│   └── services.py               # 批次資料匯入、B/C/D 修正預覽與同一交易原子提交
├── scripts/
│   ├── generate_datasets.py      # 自動生成 12 組開發 + 36 組正式 + 10 組探索測試資料集
│   └── import_and_replay.py      # 一鍵批次匯入 JSON 資料集至 SQLite ＆ 自動跑 B/C/D 實驗評分
├── datasets/
│   ├── dev/dev_12_cases.json     # 12 組開發情境（含每週重複型事件）
│   ├── formal/formal_36_cases.json # 36 組正式情境（理解錯誤 12 + 狀態改變 12 + 維持控制 12）
│   └── exploratory/exp_10_cases.json # 10 組探索案例（30 / 60 / 100 記憶規模）
├── static/
│   └── index.html                # Mori 極簡風格前端網頁介面
└── data/
    ├── chat.db                   # 一般聊天資料庫（首次啟動時建立）
    └── mori.db                   # 本機 SQLite 資料庫檔案（自動建立）
```

## 二、如何批次匯入測試資料？（完全不用自己一條一條輸入！）

我們已經把測試資料整理成標準 JSON 格式（在 `datasets/` 資料夾內），並提供兩種**一鍵匯入**方式：

### 方式 1：用指令一鍵匯入任一組或整批測試情境到 SQLite
在終端機執行：
```bash
# 例如把正式情境第 1 組 (FORMAL_01) 整批對話、記憶與筆記一次匯入 SQLite：
python3 scripts/import_and_replay.py --import-only --dataset datasets/formal/formal_36_cases.json --case-id FORMAL_01
```
如果你想自己新增測試資料，只要複製 `datasets/formal/formal_36_cases.json` 裡的一個 JSON 區塊修改文字，再用上面這行指令就能整包寫進 SQLite 的 10 張資料表！

### 方式 2：自動跑完 36 組正式情境 × B / C / D 三種方法的實驗數據
完全不用手動點 216 次網頁，直接執行重播評分腳本：
```bash
python3 scripts/import_and_replay.py --run-eval
```
腳本會自動針對 36 組情境依序重建資料庫快照、送出修正預覽、確認交易提交、檢查 `E`（必要修改）、`P`（正確資訊保留）、`N`（跨筆記殘留率）與歷史追問，直接印出 B、C、D 三組的比較表格！

### 方式 3：啟動本機網頁伺服器
```bash
python3 app.py --port 8000
```
接著打開瀏覽器前往 `http://127.0.0.1:8000` 即可操作 Mori 介面，或透過 `POST http://127.0.0.1:8000/api/import_case` 動態匯入 JSON。
