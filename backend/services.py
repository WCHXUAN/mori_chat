# -*- coding: utf-8 -*-
"""Mori 業務流程；所有 SQL、連線與交易均委派給 database.py。"""

import json
import uuid
from datetime import datetime
from typing import Dict, Any, Optional

from .database import (
    db_import_case_rows, db_get_correction_context, db_get_revision,
    db_commit_correction, build_search_text, compute_text_hash,
)
from .llm_client import tokenize_chinese, get_embedding

PREVIEW_DRAFTS: Dict[str, Dict[str, Any]] = {}


def import_case_to_db(
    db_path: str, user_id: str, case_data: Dict[str, Any],
    clear_existing: bool = True
) -> Dict[str, Any]:
    """建立搜尋向量後，將案例資料交由 database.py 以單一交易匯入。"""
    search_records = {}
    for mem in case_data.get("memories", []):
        search_text = build_search_text(mem)
        vector = get_embedding(search_text)
        search_records[mem["id"]] = {
            "search_text": search_text,
            "text_hash": compute_text_hash(search_text),
            "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
            "vector_json": json.dumps(vector),
            "embedding_model": "text-embedding-3-small",
            "dimension": len(vector),
            "prep_version": "jieba-v1",
        }
    db_import_case_rows(db_path, user_id, case_data, search_records)
    return {
        "status": "ok",
        "case_id": case_data.get("case_id", "custom"),
        "memories_imported": len(case_data.get("memories", [])),
        "claims_imported": len(case_data.get("note_claims", [])),
    }


def create_correction_preview(
    db_path: str,
    user_id: str,
    claim_id: str,
    correction_text: str,
    valid_from: Optional[str] = None,
    method: str = "D",
    explicit_plan: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """建立修正預覽；資料讀取與 JOIN 查詢由 database.py 負責。"""
    target_id = explicit_plan.get("target_memory_id") if explicit_plan else None
    claim, refs, target_mem, all_direct_rows = db_get_correction_context(
        db_path, user_id, claim_id, target_id
    )
    if not claim:
        raise ValueError(f"找不到指定的筆記句子 claim_id={claim_id}")
    if not refs:
        raise ValueError(f"句子 {claim_id} 沒有綁定任何記憶引用")
    if not target_mem:
        raise ValueError(f"找不到使用者自己的目標記憶。")

    if explicit_plan:
        operation = explicit_plan["operation"]
        reason = explicit_plan["reason"]
        new_subject = explicit_plan.get("new_subject", target_mem["subject_id"])
        new_value = explicit_plan.get("new_value", target_mem["value"])
        eff_valid_from = explicit_plan.get("valid_from") or valid_from or target_mem["valid_from"]
    else:
        if any(k in correction_text for k in ["記錯", "理解錯", "誤記", "其實是", "非使用者"]):
            operation = "correct"
            reason = "理解錯誤 (Misunderstanding)"
            new_subject = "小安" if "小安" in correction_text else target_mem["subject_id"]
            new_value = correction_text
            eff_valid_from = valid_from or target_mem["valid_from"]
        elif any(k in correction_text for k in ["簡短", "措辭", "沒錯", "維持"]):
            operation = "reword"
            reason = "措辭調整或維持 (Reword / Keep)"
            new_subject = target_mem["subject_id"]
            new_value = target_mem["value"]
            eff_valid_from = target_mem["valid_from"]
        else:
            operation = "successor"
            reason = "後來狀態改變 (State Change)"
            new_subject = target_mem["subject_id"]
            new_value = correction_text
            eff_valid_from = valid_from or "2026-04-04"

    effective_op = (
        "direct_overwrite_B"
        if method == "B" and operation in ("correct", "successor")
        else operation
    )

    claim_plans = []
    rewritten_map = (explicit_plan or {}).get("rewritten_claims", {})
    for row in all_direct_rows:
        cid = row["claim_id"]
        is_selected = cid == claim_id
        if method != "D" and not is_selected:
            claim_plans.append({
                "claim_id": cid,
                "note_id": row["note_id"],
                "expected_version": row["version"],
                "decision": "keep",
                "before_sentence": row["sentence"],
                "after_sentence": row["sentence"],
                "note": f"方法 {method} 未強制重查此跨筆記引用句",
            })
        else:
            after_sent = rewritten_map.get(cid)
            if not after_sent:
                old_val_short = target_mem["value"].split(" (")[0]
                if old_val_short in row["sentence"]:
                    after_sent = row["sentence"].replace(old_val_short, new_value)
                else:
                    after_sent = f"{row['sentence']}（已更新：{new_value}）"
            claim_plans.append({
                "claim_id": cid,
                "note_id": row["note_id"],
                "expected_version": row["version"],
                "decision": "rewrite",
                "before_sentence": row["sentence"],
                "after_sentence": after_sent,
                "note": "選取目標句" if is_selected else "D 組透過 claim_refs 直接引用同步更新",
            })

    preview_id = "PRV_" + uuid.uuid4().hex[:8].upper()
    request_id = "REQ_" + uuid.uuid4().hex[:10].upper()
    draft = {
        "user_id": user_id,
        "preview_id": preview_id,
        "request_id": request_id,
        "method": method,
        "target": {
            "memory_id": target_mem["id"],
            "logical_id": target_mem["logical_id"],
            "expected_version": target_mem["version"],
        },
        "operation": effective_op,
        "reason": reason,
        "correction_text": correction_text,
        "before": {
            "subject_id": target_mem["subject_id"],
            "relation": target_mem["relation"],
            "value": target_mem["value"],
            "modality": target_mem["modality"],
            "valid_from": target_mem["valid_from"],
            "valid_to": target_mem["valid_to"],
        },
        "after": {
            "subject_id": new_subject,
            "relation": target_mem["relation"],
            "value": new_value,
            "modality": target_mem["modality"],
            "valid_from": eff_valid_from,
            "valid_to": None,
        },
        "claims": claim_plans,
    }
    PREVIEW_DRAFTS[preview_id] = draft
    return draft


def confirm_correction_commit(
    db_path: str,
    user_id: str,
    preview_id: str,
    request_id: Optional[str] = None,
    simulate_failure_step: Optional[str] = None
) -> Dict[str, Any]:
    """產生向量後，將原子更新交易交由 database.py 執行。"""
    draft = PREVIEW_DRAFTS.get(preview_id)
    if not draft or draft.get("user_id") != user_id:
        raise ValueError(f"找不到預覽草稿 preview_id={preview_id}")

    req_id = request_id or draft["request_id"]
    existing = db_get_revision(db_path, user_id, req_id)
    if existing:
        return {
            "status": "idempotent_replay",
            "request_id": req_id,
            "message": "此 request_id 已完成提交，直接返回原結果（未重複寫入）",
            "revision": existing,
        }

    search_text = (
        f"人物：{draft['after']['subject_id']}；事件：E_UPDATED；"
        f"關係：{draft['after']['relation']}；值：{draft['after']['value']}；"
        f"語氣：{draft['after']['modality']}"
    )
    vector = get_embedding(search_text)
    search_data = {
        "search_text": search_text,
        "text_hash": compute_text_hash(search_text),
        "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
        "vector_json": json.dumps(vector),
        "dimension": len(vector),
    }
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result = db_commit_correction(
        db_path, user_id, draft, req_id, search_data, now_str,
        simulate_failure_step=simulate_failure_step,
    )
    PREVIEW_DRAFTS.pop(preview_id, None)
    return result
