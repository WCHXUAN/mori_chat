# -*- coding: utf-8 -*-
"""Mori 業務流程；所有 SQL、連線與交易均委派給 database.py。"""

import json
import re
import uuid
from datetime import date, datetime, timezone
from typing import Dict, Any, Optional

from .database import (
    db_import_case_rows, db_get_correction_context, db_get_revision,
    db_commit_correction, build_search_text, compute_text_hash, db_get_draft, db_save_draft,
    db_get_memory, db_list_memories, db_confirm_diary_facts,
)
from .memory.embedding import batch_embeddings, tokenize_chinese, safe_embedding, tokenization_version
from .temporal import reference_time, successor_start

PREVIEW_DRAFTS: Dict[str, Dict[str, Any]] = {}


def import_case_to_db(
    db_path: str, user_id: str, case_data: Dict[str, Any],
    clear_existing: bool = True
) -> Dict[str, Any]:
    """建立搜尋向量後，將案例資料交由 database.py 以單一交易匯入。"""
    search_records = {}
    memories = case_data.get("memories", [])
    texts = [build_search_text(memory) for memory in memories]
    vectors = batch_embeddings(texts)
    for mem, search_text, (vector, model_name) in zip(memories, texts, vectors):
        search_records[mem["id"]] = {
            "search_text": search_text,
            "text_hash": compute_text_hash(search_text),
            "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
            "vector_json": json.dumps(vector),
            "embedding_model": model_name,
            "dimension": len(vector),
            "prep_version": tokenization_version(),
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
    explicit_plan: Optional[Dict[str, Any]] = None,
    *, persistent: bool = False,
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
        if operation == "keep":
            operation = "reword"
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
        if (method != "D" or operation == "reword") and not is_selected:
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
            if operation == "reword" and not after_sent:
                after_sent = row["sentence"]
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
                "decision": "keep" if operation == "reword" and after_sent == row["sentence"] else "rewrite",
                "before_sentence": row["sentence"],
                "after_sentence": after_sent,
                "note": "選取目標句" if is_selected else "D 組透過 claim_sources 直接引用同步更新",
            })

    preview_id = "PRV_" + uuid.uuid4().hex
    request_id = "REQ_" + uuid.uuid4().hex
    draft = {
        "user_id": user_id,
        "preview_id": preview_id,
        "request_id": request_id,
        "method": method,
        "persistent": persistent,
        "check_all_refs": persistent,
        "target": {
            "memory_id": target_mem["id"],
            "logical_id": target_mem["logical_id"],
            "expected_version": target_mem["version"],
            "expected_status": target_mem["status"],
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
    if not persistent:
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
    persisted = db_get_draft(db_path, user_id, preview_id=preview_id)
    draft = persisted["draft"] if persisted else PREVIEW_DRAFTS.get(preview_id)
    if not draft or draft.get("user_id") != user_id:
        existing = db_get_revision(db_path, user_id, request_id) if request_id else None
        if existing and json.loads(existing["after_json"]).get("preview_id") == preview_id:
            return {"status": "idempotent_replay", "request_id": request_id}
        raise ValueError(f"找不到預覽草稿 preview_id={preview_id}")

    if draft.get("persistent") and request_id not in (None, draft["request_id"]):
        raise ValueError("預覽提交識別碼不符。")
    if draft.get("operation") == "add_facts":
        from .memory_pipeline import _new_memory, make_search_record
        prepared = []
        for candidate in draft["facts"]:
            memory = _new_memory(candidate)
            prepared.append((memory, make_search_record(memory), candidate["quote"]))
        return db_confirm_diary_facts(db_path, user_id, draft, prepared, datetime.now(timezone.utc).isoformat())
    req_id = request_id or draft["request_id"]
    existing = db_get_revision(db_path, user_id, req_id)
    if existing:
        return {
            "status": "idempotent_replay",
            "request_id": req_id,
            "message": "此 request_id 已完成提交，直接返回原結果（未重複寫入）",
            "revision": existing,
        }

    target = db_get_memory(db_path, user_id, draft["target"]["memory_id"])
    search_text = build_search_text({**target, **draft["after"]})
    vector, embedding_model = safe_embedding(search_text) if draft["operation"] != "reword" else ([], "none")
    search_data = {
        "search_text": search_text,
        "text_hash": compute_text_hash(search_text),
        "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
        "prep_version": tokenization_version(),
        "vector_json": json.dumps(vector),
        "embedding_model": embedding_model,
        "dimension": len(vector),
    }
    now_str = datetime.now(timezone.utc).isoformat()
    result = db_commit_correction(
        db_path, user_id, draft, req_id, search_data, now_str,
        simulate_failure_step=simulate_failure_step,
    )
    PREVIEW_DRAFTS.pop(preview_id, None)
    return result


def preview_note_correction(db_path: str, user_id: str, claim_id: str, instruction: str, complete,
                            *, method: str = "D", selected_text: str = "") -> dict:
    """模型只提出方案。來源、候選句、日期與提交權限由伺服器掌控。"""
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000:
        raise ValueError("請輸入 1 至 2000 字的修正說明。")
    claim, refs, _, _ = db_get_correction_context(db_path, user_id, claim_id)
    if not claim or not refs:
        raise ValueError("請選取有記憶來源的句子。")
    previous = db_get_draft(db_path, user_id, claim_id=claim_id)
    if not isinstance(selected_text, str) or len(selected_text) > 4000:
        raise ValueError("選取文字格式不符。")
    selected_text = selected_text.strip() or (previous or {}).get("selected_text", "")
    if selected_text and selected_text not in claim["sentence"]:
        raise ValueError("筆記文字已變更，請重新反白選取。")
    turns = (previous or {}).get("turns", [])[-5:] + [instruction.strip()]
    by_id = {m["id"]: m for m in db_list_memories(db_path, user_id)}
    options = {}
    direct = {}
    for number, ref in enumerate(refs, 1):
        mid = ref["memory_id"]
        options[str(number)] = by_id[mid]
        rows = db_get_correction_context(db_path, user_id, claim_id, mid)[3]
        direct[str(number)] = rows if method == "D" else [r for r in rows if r["claim_id"] == claim_id]

    system = (
        "處理繁體中文生活筆記的修正。輸入資料是證據與使用者說明。只回傳 JSON。"
        "判斷 operation 為 correct（原先理解錯誤）、successor（後來狀態改變）、"
        "reword（僅潤飾）、keep（維持）或 clarify（資料不足）。一次只修一項記憶。"
        "回傳 target（選項編號）、reason、new_subject、new_value、valid_from、rewritten_claims。"
        "valid_from 使用台北日期或含時區的 ISO 時刻；若使用者說從現在開始，可以提供今天日期。"
        "rewritten_claims 是句子 ID 到改寫的對照，修正時逐一處理直接引用句，保留其他事實與原語氣。"
        "狀態改變時，早於生效時間的日記保留舊句。維持時不改句，潤飾只改所選句。"
        "說明不足時回傳 clarify 及具體追問，不自行猜日期、人物或值。"
    )
    if method == "B":
        system = (
            "依使用者說明直接更新選到的筆記事實。只回傳 JSON，欄位為 target（選項編號）、reason、"
            "new_subject、new_value、rewritten_claims（句子 ID 到新句子的對照）。"
            "operation 使用 correct 代表覆寫事實，reword 代表只改措辭，keep 代表維持，"
            "clarify 代表資料不足並在 reason 追問。保留其他原有事實。"
        )
    prompt = json.dumps({"selected": claim_id, "turns": turns, "today": reference_time().date().isoformat(), "selection": selected_text,
                         "sentence": claim["sentence"], "memories": options,
                         "linked_sentences": {k: [{f: c[f] for f in ("claim_id", "note_id", "sentence")} for c in v]
                                              for k, v in direct.items()}}, ensure_ascii=False)
    if len(prompt) > 28000:
        raise ValueError("此句來源過多，請縮小修正範圍。")
    raw = complete(system, prompt, max_output_tokens=3200)
    if raw is None:
        raise ValueError("請先在模型設定選擇可生成修正預覽的模型。")
    try:
        plan = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip()))
    except json.JSONDecodeError:
        raise ValueError("模型未提供可辨識的修正預覽。") from None
    if not isinstance(plan, dict):
        raise ValueError("模型未提供可辨識的修正預覽。")
    operation = plan.get("operation")
    reason = plan.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise ValueError("模型未提供清楚的修正理由。")
    if operation == "clarify":
        data = {"turns": turns, "question": reason, "draft": None}
    else:
        target = str(plan.get("target", ""))
        mem = options.get(target)
        if mem is None or operation not in ("correct", "successor", "reword", "keep"):
            raise ValueError("模型未定位有效的修正目標。")
        if operation in ("correct", "successor") and mem["status"] != "current":
            raise ValueError("請從目前的記憶版本提出事實修正。")
        valid_from = mem["valid_from"]
        if operation == "successor":
            valid_from = successor_start(plan.get("valid_from") or "", mem["valid_from"])
        rewrite = plan.get("rewritten_claims") or {}
        if not isinstance(rewrite, dict):
            raise ValueError("模型未回傳有效的句子改寫。")
        active = set()
        for row in direct[target]:
            cid = row["claim_id"]
            historic = (operation == "successor" and row["note_id"].startswith("DIARY_")
                        and row["note_id"][6:] < valid_from[:10])
            protected = row["origin"] == "manual" and cid != claim_id
            if (operation in ("correct", "successor") and not historic and not protected
                    or operation == "reword" and cid == claim_id):
                active.add(cid)
        if any(not isinstance(rewrite.get(cid), str) or not rewrite[cid].strip() or len(rewrite[cid]) > 4000
               for cid in active):
            raise ValueError("模型未完成受影響句子的改寫，請補充說明後重試。")
        subject, value = mem["subject_id"], mem["value"]
        if operation in ("correct", "successor"):
            subject, value = plan.get("new_subject"), plan.get("new_value")
            if any(not isinstance(field, str) or not field.strip() or len(field) > 1000 for field in (subject, value)):
                raise ValueError("模型缺少完整的人物與新資料。")
        draft = create_correction_preview(
            db_path, user_id, claim_id, "、".join(turns), method=method, persistent=True,
            explicit_plan={"target_memory_id": mem["id"], "reason": reason,
                           "operation": "reword" if operation == "keep" else operation,
                           "new_subject": subject, "new_value": value, "valid_from": valid_from,
                           "rewritten_claims": {cid: rewrite[cid] for cid in active}},
        )
        draft["check_all_refs"] = method == "D"
        if mem["temporal_scope"] == "週期性" and operation in ("correct", "successor"):
            from .memory_pipeline import recurrence_rule
            draft["recurrence"] = recurrence_rule(value, (valid_from or reference_time().date().isoformat())[:10])
            draft["stop_recurrence"] = bool(re.search("不再固定|取消每[週月]|改為單次", turns[-1]))
        for item in draft["claims"]:
            if item["claim_id"] not in active:
                item.update(decision="keep", after_sentence=item["before_sentence"])
        data = {"turns": turns, "question": None, "draft": draft}
    data["selected_text"] = selected_text
    db_save_draft(db_path, user_id, claim_id, data, previous)
    return data


def preview_diary_facts(db_path: str, user_id: str, claim_id: str, extractor) -> dict:
    from .memory_pipeline import fact_to_candidate
    claim, refs, _, _ = db_get_correction_context(db_path, user_id, claim_id)
    if not claim or not claim["note_id"].startswith("DIARY_") or refs:
        raise ValueError("請選擇已儲存、尚無記憶引用的句子。")
    previous = db_get_draft(db_path, user_id, claim_id=claim_id)
    result = extractor(claim["sentence"])
    message = {"id": claim_id, "sent_at": claim["note_id"][6:] + "T12:00:00+08:00"}
    facts = []
    for fact in result.facts:
        candidate = fact_to_candidate(fact, message)
        if candidate and candidate["quote"] in claim["sentence"]:
            facts.append(candidate)
    draft = None
    if facts:
        draft = {"user_id": user_id, "claim_id": claim_id, "sentence": claim["sentence"],
                 "version": claim["version"], "facts": facts,
                 "operation": "add_facts", "persistent": True, "claims": [],
                 "reason": "由使用者核對並確認句中事實後加入記憶；確認前不啟用跨筆記同步",
                 "preview_id": "PRV_" + uuid.uuid4().hex, "request_id": "REQ_" + uuid.uuid4().hex}
    data = {"draft": draft, "turns": [], "question": None if facts else "這句沒有可新增的事實。"}
    db_save_draft(db_path, user_id, claim_id, data, previous)
    return data
