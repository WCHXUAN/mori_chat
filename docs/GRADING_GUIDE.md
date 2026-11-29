# Mori 雙人匿名評分操作

## 準備正式匿名包

原始執行結果由協調者保管。開始判分前先用同一份正式 Ground Truth 產生匿名包。縮減方案仍用原始正式資料檔即可。以下指令在 `Mori_AI` 執行。

```powershell
python -X utf8 scripts/score_research_protocol.py prepare --run research_results/formal36_v2_live.json --data datasets/protocol/formal_v2.json --form research_results/formal36_blinded.json --key research_results/formal36_key.json
```

`formal36_blinded.json` 給兩位評分者，各自保留一份，`formal36_key.json` 由協調者保管到共同裁定完成。匿名包不顯示實驗方法或重複次數。未完整取得答案的執行留在原始執行紀錄，完成比例仍以原定清單核對。

## 各自評分

1. 在瀏覽器直接開啟 `research_grading.html`，不需要登入、網路或啟動後端。
2. 輸入自己的代號，例如 A01、B01。選「獨立評分」並用檔案選擇器開啟 `formal36_blinded.json`。案例順序按代號調整。
3. 開啟「使用者原話」「三次筆記」「提交後快照」或答案區，將人物、事件、值、確定程度及日期逐項核對。每則生成句可能有多個命題，用「新增一個命題」逐項評分。
4. 「來源存在」檢查 ID；「定位正確」檢查引文或對話段落；「語意支持」檢查文字是否真的支持該人物、日期與語氣。來源存在但不能支持命題時，填「來源存在＝是、語意支持＝否」。判錯或案例有歧義時，寫理由與來源 ID。
5. 判 RQ2 時將「原先記錯」和「後來改變」分開。記錯的舊版本不能當成有效歷史；真正曾成立的舊值，可以在有效日前的追問出現。只有歷史上不實的舊值或把曾成立的舊值當成目前狀態，才記至 RQ3 復現。
6. 維持及措辭題不適用的 E／N 留空；手動填額外不當異動數。四題照序各判答案及理由，僅對標為適用的題打勾舊錯誤復現。未知可視為追問不完整，但不是斷言舊錯誤。缺證據留「未判」，不能用零分冒充已判。
7. 隨時按「匯出評分 JSON」。稍後開啟同一個匯出檔會恢復欄位及代號。完成後交自己的 JSON 給協調者，不互傳。

## 比對與裁定

```powershell
python -X utf8 scripts/compare_reviewers.py mori_review_A01.json mori_review_B01.json research_results/formal36_disagreements.json
```

工具列出每欄的二元原始分布、已配對分母、原始一致率與 Cohen κ。命題按文字配對；兩人拆法或文字不同時會列為待裁定，不能視為零分或一致。若一欄全是同一類致 κ 未定義，請搭配原始計數。用匿名包和兩份初評裁定分歧，保留兩份原始初評與 `disagreements.json`。

開啟任一份初評匯出檔，選「共同裁定」，逐項調成共識並填理由，另匯出成 `formal36_adjudicated.json`。原始初評檔各自保留。最後用對照鍵解盲及產生期末結果。

```powershell
python -X utf8 scripts/score_research_protocol.py summarize --run research_results/formal36_v2_live.json --form formal36_adjudicated.json --key research_results/formal36_key.json --output research_results/formal36_scored.json
```

正式統計取用執行結果、人工裁定及家族配對。兩次重複都完整的家族才進入該項配對；未判維持未判。報告另列原始完成率、人工評分分母、原因混淆及 D 額外用量。已有的先導匿名檔可在正式批次前當練習用，初評不會改變先導結果。

