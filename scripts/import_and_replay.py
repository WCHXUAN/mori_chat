#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批次匯入與自動重播評分腳本 (對應提案「貳、一、(十六) 實驗執行數量與重播程序」與「(十七) 評估指標與判分範例」)
使用方式：
1. 只匯入單一案例到正式 SQLite 供網頁介面操作：
   python3 scripts/import_and_replay.py --import-only --dataset datasets/formal/formal_36_cases.json --case-id FORMAL_01

2. 自動跑完 36 組正式情境 × B/C/D 三種方法並輸出評估報表：
   python3 scripts/import_and_replay.py --run-eval
"""

import sys
import json
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.database import DEFAULT_DB_PATH, init_db, db_insert_user, db_user_exists, db_eval_memory, db_eval_claim
from backend.services import import_case_to_db, create_correction_preview, confirm_correction_commit
from backend.retrieval import hybrid_search
import uuid
from datetime import datetime, timezone


def evaluate_single_case(case_data: dict, method: str, db_path: str, user_id: str) -> dict:
    """對單一情境執行：載入初始快照 → 產生預覽 → 確認交易提交 → 核對 E/P/N 與四題追問"""
    import_case_to_db(db_path, user_id, case_data, clear_existing=True)
    op_cfg = case_data["correction_operation"]
    gt = case_data["ground_truth"]

    draft = create_correction_preview(
        db_path=db_path,
        user_id=user_id,
        claim_id=op_cfg["selected_claim_id"],
        correction_text=op_cfg["correction_text"],
        valid_from=op_cfg["valid_from"],
        method=method,
        explicit_plan=op_cfg
    )
    commit_res = confirm_correction_commit(db_path, user_id, draft["preview_id"], draft["request_id"])

# 1. 檢查 E (必要修改完成率)
    e_items = gt["E_required_modifications"]
    e_passed = 0
    for item in e_items:
        cur_m = db_eval_memory(db_path, user_id, item["logical_id"], status="current")
        old_m = db_eval_memory(db_path, user_id, item["logical_id"], version=1)
        if cur_m and cur_m["value"] == item["expected_new_value"]:
            if old_m and old_m["status"] == item["expected_old_status"]:
                e_passed += 1

    # 2. 檢查 P (正確資訊保留率)
    p_items = gt["P_retained_facts"]
    p_passed = 0
    for item in p_items:
        m = db_eval_memory(db_path, user_id, item["logical_id"], status="current")
        if m:
            if "expected_value" in item and m["value"] == item["expected_value"]:
                p_passed += 1
            elif "expected_modality" in item and m["modality"] == item["expected_modality"]:
                p_passed += 1

    # 3. 檢查 N (受影響筆記句子殘留率)
    n_claims = gt["N_affected_claims"]
    stale_count = 0
    old_val_short = case_data["memories"][0]["value"]
    for cid in n_claims:
        c_row = db_eval_claim(db_path, user_id, cid)
        if c_row and op_cfg["operation"] in ("correct", "successor"):
            if old_val_short in c_row["sentence"] and op_cfg["new_value"] not in c_row["sentence"]:
                stale_count += 1

    # 4. 檢查歷史題 (Q2_history) 正確率
    q2 = next(q for q in gt["followup_questions"] if q["q_id"] == "Q2_history")
    q2_mode = "current" if op_cfg["operation"] == "correct" else "original"
    hits = hybrid_search(db_path, q2["question"], mode=q2_mode, query_date="2026-04-05", user_id=user_id)
    eligible_hits = [h for h in hits if h["eligible"]]
    history_qa_ok = any(q2["expected_answer_contains"] in h["value"] for h in eligible_hits)

    return {
        "case_id": case_data["case_id"],
        "category": case_data["category"],
        "method": method,
        "E_Ratio": 1.0 if not e_items else round(e_passed / len(e_items), 3),
        "P_Ratio": round(p_passed / max(1, len(p_items)), 3),
        "N_Residual_Rate": 0.0 if not n_claims else round(stale_count / len(n_claims), 3),
        "History_QA_Correct": 1.0 if history_qa_ok else 0.0,
        "status": commit_res["status"]
    }


def main():
    parser = argparse.ArgumentParser(description="Mori 測試資料集批次匯入與 B/C/D 自動重播評分工具")
    parser.add_argument("--import-only", action="store_true", help="僅將指定案例匯入 SQLite 資料庫供網頁操作")
    parser.add_argument("--dataset", type=str, default=str(ROOT / "datasets/formal/formal_36_cases.json"), help="JSON 資料集路徑")
    parser.add_argument("--case-id", type=str, default="FORMAL_01", help="要匯入的 case_id")
    parser.add_argument("--db", type=str, default=DEFAULT_DB_PATH, help="目標 SQLite 資料庫路徑")
    parser.add_argument("--run-eval", action="store_true", help="執行 36 組正式情境 × B/C/D 三組完整評分")
    parser.add_argument("--user-id", default="eval-user", help="已存在於資料庫中的使用者 ID；匯入模式需提供")
    args = parser.parse_args()

    init_db(args.db)
    if not db_user_exists(args.db, args.user_id):
        db_insert_user(args.db, {
            "id": args.user_id,
            "email": f"{args.user_id}@local.invalid",
            "display_name": "Mori 評估使用者",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }, "!TEST_ONLY_NO_LOGIN!")
    cases = json.loads(Path(args.dataset).read_text(encoding="utf-8"))

    if args.import_only:
        target = next((c for c in cases if c["case_id"] == args.case_id), cases[0])
        res = import_case_to_db(args.db, args.user_id, target, clear_existing=True)
        print(f"[匯入成功] 已將案例 {res['case_id']} 匯入至 {args.db} (記憶數: {res['memories_imported']}, 筆記句數: {res['claims_imported']})")
        return

    if args.run_eval:
        eval_db = args.db
        summary = {m: {"E": [], "P": [], "Residual": [], "HistQA": []} for m in ["B", "C", "D"]}
        for c in cases:
            for m in ["B", "C", "D"]:
                r = evaluate_single_case(c, m, eval_db, args.user_id)
                if c["category"] != "keep_or_reword":
                    summary[m]["E"].append(r["E_Ratio"])
                    summary[m]["Residual"].append(r["N_Residual_Rate"])
                summary[m]["P"].append(r["P_Ratio"])
                summary[m]["HistQA"].append(r["History_QA_Correct"])

        print("\n=== 36 組正式情境 × B / C / D 方法評估結果彙整 ===")
        print(f"{'方法':<6} | {'必要修改完成率 (E)':<18} | {'正確資訊保留率 (P)':<18} | {'歷史題正確率':<14} | {'受影響筆記殘留率 (N)':<18}")
        print("-" * 86)
        for m in ["B", "C", "D"]:
            e_avg = sum(summary[m]["E"]) / max(1, len(summary[m]["E"]))
            p_avg = sum(summary[m]["P"]) / max(1, len(summary[m]["P"]))
            h_avg = sum(summary[m]["HistQA"]) / max(1, len(summary[m]["HistQA"]))
            r_avg = sum(summary[m]["Residual"]) / max(1, len(summary[m]["Residual"]))
            print(f"{m:<6} | {e_avg*100:>16.1f}% | {p_avg*100:>16.1f}% | {h_avg*100:>12.1f}% | {r_avg*100:>16.1f}%")


if __name__ == "__main__":
    main()
