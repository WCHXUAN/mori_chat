# Mori 期末展示整合修正版（2026-12-01）

## Windows / VS Code 啟動

1. 將 ZIP 解壓縮至新的資料夾，使用 VS Code 開啟該資料夾（`app.py` 所在層）。不要覆蓋原本的 Git 工作目錄或 SQLite 資料庫。
2. 在 PowerShell 終端機安裝套件：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

3. 先執行不使用雲端 API 的基本啟動檢查：

```powershell
$env:MORI_DB_PATH = "$PWD\data\demo_mock.db"
.\.venv\Scripts\python.exe app.py --chat-mode mock --embedding bm25 --no-auto-extract
```

開啟 http://127.0.0.1:8000 。Mock 不是真實 AI；僅確認介面及固定流程。完成後以 Ctrl+C 關閉伺服器。

4. 真實模型展示：在相同終端機設定自己的金鑰（僅在本機操作，不要上傳或截圖），改用新的展示資料庫。

```powershell
$env:GEMINI_API_KEY = "填入自己的 Gemini API Key"
$env:GROQ_API_KEY = "填入自己的 Groq API Key"
$env:MORI_DB_PATH = "$PWD\data\demo_live.db"
.\.venv\Scripts\python.exe app.py --chat-mode gemini --embedding gemini
```

以上保留原產品預設的 Gemini 聊天／Groq 擷取（必要時 Gemini 備援）。模型 ID 和可用額度需以你的 API 帳戶為準；如預設模型不可用，使用 `--gemini-model` 指定帳戶可用的模型。若向量服務受限，可改成 `--embedding bm25`，但此時不是完整混合檢索的真實模型展示。若使用同學的本機 Ollama 向量服務，須先安裝並啟動 Ollama、執行 `ollama pull bge-m3`，再使用 `--embedding ollama`。不要把研究腳本的 Groq 120B / Ollama BGE-M3 設定誤認為產品唯一設定。

## 展示前檢查

- 使用獨立帳號和展示資料庫。先送出生活訊息，確認自然聊天；手動觸發擷取或等待背景批次，查看長期記憶及待確認項目。
- 生成當日日記，查看個人紀錄與原始聊天來源。選取有來源的 AI 筆記句子，提出修正、檢查預覽，再確認提交。
- 查閱日記及個人紀錄更新結果、歷史版本；分別問目前的正確資訊、最初的有效資訊、曾經記錯的內容。
- 若真實 API 不穩定，改用先前成功錄製的展示或截圖，不將 Mock 回答宣稱為模型驗收。

## 測試與限制

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

本次已執行上述離線測試（環境 Python 3.13，Pydantic 2.13.5）：151 項，147 通過，4 項因缺少 SDK 而錯誤，沒有其他斷言失敗。測試環境無法下載所缺套件，沒有執行真實外部模型 API。詳見 `docs/INTEGRATION_REPORT.md`。離線 HTTP 測試使用固定模型回覆，與真實模型品質不同。

## 實驗資料

保留原始 `formal36_scored.json`、`mori_review_YC.json`、`mori_review_YC_same.json`，沒有修改答案或分數。現有統計的評分紀錄只有 F01（B/C/D 各兩次，另有 RQ1 兩次），不是 36 案。原先的資料集及結果檔亦原樣保存。正式研究腳本仍需按原有驗收和鎖定流程執行；修改程式後舊鎖定檔不能直接當作已核准的新設定。`FORMAL_READY.md` 中的舊 Gemini 估算屬歷史規劃；目前 runner 使用 Groq GPT-OSS-120B 與 Ollama BGE-M3（可由環境設定覆寫）。
