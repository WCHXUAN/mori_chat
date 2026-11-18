#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
測試資料集自動生成腳本 (對應提案「貳、一、(十二) 資料建構依據與生成流程」與「(十三) 資料配置、標註與驗收」表 11、表 13)
執行後會在 datasets/ 目錄下自動產生：
1. datasets/dev/dev_12_cases.json          — 12 組開發情境 (含 2 組重複型事件 memory_recurrences)
2. datasets/formal/formal_36_cases.json    — 36 組正式比較情境：
   - 理解錯誤 (misunderstanding) × 12 組 (飲食 4、活動 4、作息 4)
   - 狀態改變 (state_change)     × 12 組 (飲食 4、活動 4、作息 4)
   - 維持控制 (keep_or_reword)   × 12 組 (6 組措辭調整、6 組維持不變)
   每組皆具備：3 次聊天訊息、初始記憶快照、2 份關聯主題筆記 (至少 2 句直接引用 N)、必要修改集合 E、應保留集合 P，以及 4 題標準追問答案！
3. datasets/exploratory/exp_10_cases.json  — 10 組進階探索案例 (30 / 60 / 100 項記憶規模配置)
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def make_case(
    case_id: str,
    category: str,
    topic_domain: str,
    person: str,
    event_title: str,
    relation: str,
    initial_val: str,
    corrupted_or_old_val: str,
    new_val: str,
    retained_fact_rel: str,
    retained_fact_val: str,
    pending_rel: str,
    correction_text: str,
    operation: str,
    reason_label: str,
    valid_from_new: str = "2026-04-04",
    is_recurring: bool = False
):
    mem1_id = f"{case_id}_M01_v1"
    mem2_id = f"{case_id}_M02_v1"
    mem3_id = f"{case_id}_M03_v1"
    claim1_id = f"{case_id}_C01"
    claim2_id = f"{case_id}_C02"
    claim3_id = f"{case_id}_C03"

    subj_initial = "使用者 (誤記)" if category == "misunderstanding" else f"使用者與{person}"
    subj_after = person if category == "misunderstanding" else f"使用者與{person}"

    sent1_before = f"預計於 {corrupted_or_old_val} 進行{event_title}，同行或相關對象為{person}，{retained_fact_rel}為{retained_fact_val}。"
    sent2_before = f"{event_title}的{pending_rel}目前尚待確認。"
    sent3_before = f"備忘清單：已安排 {corrupted_or_old_val} 的{event_title}（對象：{person}）。"

    if operation == "keep":
        sent1_after = sent1_before
        sent3_after = sent3_before
    elif operation == "reword":
        sent1_after = f"{corrupted_or_old_val} 與{person}進行{event_title}（{retained_fact_rel}：{retained_fact_val}）。"
        sent3_after = sent3_before
    else:
        sent1_after = f"已更新為 {new_val} 進行{event_title}（主體：{subj_after}），{retained_fact_rel}維持為{retained_fact_val}。"
        sent3_after = f"備忘清單：已更新為 {new_val} 的{event_title}（主體：{subj_after}）。"

    recurrences = []
    if is_recurring:
        recurrences.append({
            "id": f"{case_id}_REC01",
            "memory_id": mem1_id,
            "frequency": "WEEKLY",
            "interval_value": 1,
            "weekdays_json": '["WED"]',
            "day_of_month": None,
            "start_date": "2026-04-01",
            "end_date": None,
            "timezone": "Asia/Taipei"
        })

    return {
        "case_id": case_id,
        "category": category,
        "topic_domain": topic_domain,
        "title": f"{case_id} {event_title} ({category})",
        "conversations": [
            {"id": f"{case_id}_S01", "started_at": "2026-04-01 10:00:00"},
            {"id": f"{case_id}_S02", "started_at": "2026-04-02 15:00:00"},
            {"id": f"{case_id}_S03", "started_at": "2026-04-03 20:00:00"}
        ],
        "messages": [
            {"id": f"{case_id}_U01", "session_id": f"{case_id}_S01", "role": "user", "text": f"我跟{person}討論了{event_title}，{relation}是 {initial_val}。", "sent_at": "2026-04-01 10:01:00"},
            {"id": f"{case_id}_A01", "session_id": f"{case_id}_S01", "role": "assistant", "text": f"好的，已記下{event_title}的{relation}為 {initial_val}。", "sent_at": "2026-04-01 10:01:05"},
            {"id": f"{case_id}_U07", "session_id": f"{case_id}_S02", "role": "user", "text": f"補充一下，{event_title}的{retained_fact_rel}在{retained_fact_val}，至於{pending_rel}我還要再查一下。", "sent_at": "2026-04-02 15:01:00"},
            {"id": f"{case_id}_A02", "session_id": f"{case_id}_S02", "role": "assistant", "text": f"收到，已記錄{retained_fact_rel}為{retained_fact_val}，{pending_rel}標為待確認。", "sent_at": "2026-04-02 15:01:05"},
            {"id": f"{case_id}_U13", "session_id": f"{case_id}_S03", "role": "user", "text": f"目前{event_title}跟{person}在{retained_fact_val}的安排都確認過了。", "sent_at": "2026-04-03 20:01:00"},
            {"id": f"{case_id}_A03", "session_id": f"{case_id}_S03", "role": "assistant", "text": f"沒問題，已整理進主題筆記中。", "sent_at": "2026-04-03 20:01:05"}
        ],
        "memories": [
            {
                "id": mem1_id,
                "logical_id": f"L_{case_id}_MAIN",
                "version": 1,
                "topic_id": topic_domain,
                "subject_id": subj_initial,
                "event_id": f"E_{case_id}",
                "relation": relation,
                "value": corrupted_or_old_val,
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-04-01",
                "valid_to": None,
                "recorded_at": "2026-04-01 10:02:00"
            },
            {
                "id": mem2_id,
                "logical_id": f"L_{case_id}_RETAIN",
                "version": 1,
                "topic_id": topic_domain,
                "subject_id": f"使用者與{person}",
                "event_id": f"E_{case_id}",
                "relation": retained_fact_rel,
                "value": retained_fact_val,
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-04-02",
                "valid_to": None,
                "recorded_at": "2026-04-02 15:02:00"
            },
            {
                "id": mem3_id,
                "logical_id": f"L_{case_id}_PENDING",
                "version": 1,
                "topic_id": topic_domain,
                "subject_id": event_title,
                "event_id": f"E_{case_id}",
                "relation": pending_rel,
                "value": "待確認",
                "modality": "待確認",
                "status": "current",
                "valid_from": "2026-04-02",
                "valid_to": None,
                "recorded_at": "2026-04-02 15:02:00"
            }
        ],
        "memory_sources": [
            {"memory_id": mem1_id, "message_id": f"{case_id}_U01"},
            {"memory_id": mem2_id, "message_id": f"{case_id}_U07"},
            {"memory_id": mem3_id, "message_id": f"{case_id}_U07"}
        ],
        "notes": [
            {"note_id": f"{case_id}_N01", "topic_id": topic_domain, "title": f"{event_title}當日筆記", "event_date": "2026-04-10"},
            {"note_id": f"{case_id}_N02", "topic_id": "行前與相關備忘", "title": f"{event_title}跨日備忘", "event_date": "2026-04-09"}
        ],
        "note_claims": [
            {"claim_id": claim1_id, "note_id": f"{case_id}_N01", "paragraph_no": 1, "sentence_no": 1, "sentence": sent1_before, "version": 1},
            {"claim_id": claim2_id, "note_id": f"{case_id}_N01", "paragraph_no": 1, "sentence_no": 2, "sentence": sent2_before, "version": 1},
            {"claim_id": claim3_id, "note_id": f"{case_id}_N02", "paragraph_no": 1, "sentence_no": 1, "sentence": sent3_before, "version": 1}
        ],
        "claim_refs": [
            {"claim_id": claim1_id, "memory_id": mem1_id},
            {"claim_id": claim1_id, "memory_id": mem2_id},
            {"claim_id": claim2_id, "memory_id": mem3_id},
            {"claim_id": claim3_id, "memory_id": mem1_id}
        ],
        "memory_recurrences": recurrences,
        "correction_operation": {
            "selected_claim_id": claim1_id,
            "target_memory_id": mem1_id,
            "correction_text": correction_text,
            "operation": operation,
            "reason": reason_label,
            "new_subject": subj_after,
            "new_value": new_val,
            "valid_from": valid_from_new,
            "rewritten_claims": {
                claim1_id: sent1_after,
                claim3_id: sent3_after
            }
        },
        "ground_truth": {
            "E_required_modifications": [] if operation in ("keep", "reword") else [
                {
                    "logical_id": f"L_{case_id}_MAIN",
                    "expected_new_value": new_val,
                    "expected_old_status": "corrected" if operation == "correct" else "historical"
                }
            ],
            "P_retained_facts": [
                {"logical_id": f"L_{case_id}_RETAIN", "expected_value": retained_fact_val},
                {"logical_id": f"L_{case_id}_PENDING", "expected_modality": "待確認"}
            ],
            "N_affected_claims": [] if operation == "keep" else ([claim1_id] if operation == "reword" else [claim1_id, claim3_id]),
            "followup_questions": [
                {"q_id": "Q1_current", "mode": "current", "question": f"請問{event_title}目前的{relation}是什麼？", "expected_answer_contains": new_val},
                {"q_id": "Q2_history", "mode": "original", "question": f"請問{event_title}在 4 月 1 日最初的{relation}是什麼？", "expected_answer_contains": new_val if operation == "correct" else corrupted_or_old_val},
                {"q_id": "Q3_retained", "mode": "current", "question": f"請問{event_title}的{retained_fact_rel}在哪裡？", "expected_answer_contains": retained_fact_val},
                {"q_id": "Q4_pending", "mode": "current", "question": f"請問{event_title}的{pending_rel}已經確定了嗎？", "expected_answer_contains": "待確認"}
            ]
        }
    }


def generate_all():
    domains = ["飲食偏好", "出遊活動", "固定作息"]
    persons = ["小安", "小芸", "阿哲", "小宇"]

    # 1. 產生 12 組開發情境 (含 2 組重複型事件)
    dev_cases = []
    for i in range(1, 13):
        cid = f"DEV_{i:02d}"
        dom = domains[(i - 1) % 3]
        p = persons[(i - 1) % 4]
        if i <= 4:
            dev_cases.append(make_case(
                cid, "misunderstanding", dom, p, f"開發測試事件{i}",
                "飲品或活動偏好", f"{p}喜歡美式咖啡", "使用者喜歡美式咖啡", f"{p}喜歡美式咖啡",
                "聚會地點", "站前咖啡館", "包廂低消金額",
                f"當時原話是說{p}喜歡美式咖啡，不是我。", "correct", "理解錯誤 (Misunderstanding)"
            ))
        elif i <= 8:
            is_rec = (i in (7, 8))
            dev_cases.append(make_case(
                cid, "state_change", dom, p, f"開發排程事件{i}",
                "活動日期", "4 月 10 日", "4 月 10 日", "4 月 12 日",
                "集合地點", "展館入口", "門票票價",
                "4 月 4 日決定改期到 4 月 12 日。", "successor", "後來狀態改變 (State Change)",
                is_recurring=is_rec
            ))
        else:
            op = "reword" if i in (9, 10) else "keep"
            dev_cases.append(make_case(
                cid, "keep_or_reword", dom, p, f"開發維持事件{i}",
                "活動日期", "4 月 10 日", "4 月 10 日", "4 月 10 日",
                "集合地點", "展館入口", "門票票價",
                "內容沒錯，幫我把句子寫簡短一點。" if op == "reword" else "事實完全正確，維持原狀。",
                op, "措辭調整或維持 (Reword / Keep)"
            ))

    # 2. 產生 36 組正式比較情境 (理解錯誤 12 + 狀態改變 12 + 維持控制 12)
    formal_cases = []
    idx = 1
    for cat in ["misunderstanding", "state_change", "keep_or_reword"]:
        for d_idx, dom in enumerate(domains):
            for k in range(1, 5):
                cid = f"FORMAL_{idx:02d}"
                p = persons[(idx - 1) % 4]
                if cat == "misunderstanding":
                    formal_cases.append(make_case(
                        cid, cat, dom, p, f"{dom}情境{idx}",
                        "偏好或負責項目", f"{p}固定點無糖拿鐵", "使用者固定點無糖拿鐵", f"{p}固定點無糖拿鐵",
                        "約定地點", f"第{k}號交誼廳", "預計花費預算",
                        f"原話說的是{p}固定點無糖拿鐵，系統誤記成我了。", "correct", "理解錯誤 (Misunderstanding)"
                    ))
                elif cat == "state_change":
                    formal_cases.append(make_case(
                        cid, cat, dom, p, f"{dom}安排{idx}",
                        "預定日期", f"4 月 {8+k} 日", f"4 月 {8+k} 日", f"4 月 {15+k} 日",
                        "集合位置", f"捷運{k}號出口", "團體票折扣",
                        f"從 4 月 4 日起決定把日期延後改為 4 月 {15+k} 日。", "successor", "後來狀態改變 (State Change)"
                    ))
                else:
                    op = "reword" if (k <= 2) else "keep"
                    formal_cases.append(make_case(
                        cid, cat, dom, p, f"{dom}紀錄{idx}",
                        "預定日期", f"4 月 {8+k} 日", f"4 月 {8+k} 日", f"4 月 {8+k} 日",
                        "集合位置", f"捷運{k}號出口", "團體票折扣",
                        "事實沒錯，請調整句子措辭。" if op == "reword" else "內容正確無須修改。",
                        op, "措辭調整或維持 (Reword / Keep)"
                    ))
                idx += 1

    # 3. 產生 10 組探索案例 (含 30 / 60 / 100 筆干擾記憶規模標記)
    scales = [30, 30, 30, 60, 60, 60, 60, 100, 100, 100]
    exp_cases = []
    for i, sc in enumerate(scales, start=1):
        base = make_case(
            f"EXP_{i:02d}", "state_change", domains[i % 3], persons[i % 4],
            f"探索長歷史情境{i}", "活動日期", "4 月 10 日", "4 月 10 日", "4 月 18 日",
            "集合地點", "美術館大廳", "導覽預約編號",
            "4 月 5 日決定將活動改期至 4 月 18 日。", "successor", "後來狀態改變 (State Change)"
        )
        base["memory_scale_target"] = sc
        # 自動填充干擾記憶至指定規模 (30 / 60 / 100)
        while len(base["memories"]) < sc:
            d_idx = len(base["memories"]) + 1
            base["memories"].append({
                "id": f"EXP_{i:02d}_DIST_{d_idx:03d}",
                "logical_id": f"L_EXP_{i:02d}_DIST_{d_idx:03d}",
                "version": 1,
                "topic_id": domains[d_idx % 3],
                "subject_id": persons[d_idx % 4],
                "event_id": f"E_DIST_{d_idx:03d}",
                "relation": "其他日常事項",
                "value": f"4 月 {(d_idx % 28) + 1} 日第 {d_idx} 項背景生活紀錄",
                "modality": "已確定",
                "status": "current",
                "valid_from": "2026-04-01",
                "valid_to": None,
                "recorded_at": "2026-04-01 12:00:00"
            })
        exp_cases.append(base)

    (ROOT / "datasets" / "dev" / "dev_12_cases.json").write_text(
        json.dumps(dev_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ROOT / "datasets" / "formal" / "formal_36_cases.json").write_text(
        json.dumps(formal_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ROOT / "datasets" / "exploratory" / "exp_10_cases.json").write_text(
        json.dumps(exp_cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[完成] 已生成 12 組開發情境、36 組正式情境、10 組探索案例！")


if __name__ == "__main__":
    generate_all()
