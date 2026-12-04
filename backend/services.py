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

import os
from groq import Groq
from pydantic import BaseModel, PrivateAttr, ValidationError, ConfigDict, Field
from typing import Literal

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
        from .memory.pipeline import _new_memory, make_search_record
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


class ClaimRewrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_ref: int
    sentence: str


class CorrFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal[
        "correct",
        "successor",
        "reword",
        "keep",
        "clarify",
    ]

    target: int | None
    reason: str
    valid_from: str | None
    new_subject: str | None
    new_value: str | None

    rewritten_claims: list[ClaimRewrite]


def preview_note_correction(
    db_path: str,
    user_id: str,
    claim_id: str,
    instruction: str,
    complete,
    *,
    method: str = "D",
    selected_text: str = "",
) -> dict:
    """
    模型只提出修正方案。

    安全原則：
    1. 模型只會看到暫時的 memory 編號與 claim 編號。
    2. 真正的 memory_id、claim_id、note_id 不會放進 prompt。
    3. 暫時編號與資料庫 ID 的對照只保留在伺服器端。
    4. 模型回傳的編號必須經過伺服器驗證，才能轉回真實 ID。
    5. 來源、候選句、日期與提交權限仍由伺服器掌控。
    """

    # ---------------------------------------------------------
    # 1. 基本輸入驗證
    # ---------------------------------------------------------

    if method not in ("D", "B"):
        raise ValueError("不支援的修正模式。")

    if (
        not isinstance(instruction, str)
        or not instruction.strip()
        or len(instruction) > 2000
    ):
        raise ValueError("請輸入 1 至 2000 字的修正說明。")

    if not isinstance(selected_text, str) or len(selected_text) > 4000:
        raise ValueError("選取文字格式不符。")

    claim, refs, _, _ = db_get_correction_context(
        db_path,
        user_id,
        claim_id,
    )

    if not claim or not refs:
        raise ValueError("請選取有記憶來源的句子。")

    previous = db_get_draft(
        db_path,
        user_id,
        claim_id=claim_id,
    )

    selected_text = (
        selected_text.strip()
        or (previous or {}).get("selected_text", "")
    )

    if selected_text and selected_text not in claim["sentence"]:
        raise ValueError("筆記文字已變更，請重新反白選取。")

    turns = (
        (previous or {}).get("turns", [])[-5:]
        + [instruction.strip()]
    )

    # ---------------------------------------------------------
    # 2. 建立伺服器端記憶資料
    # ---------------------------------------------------------

    by_id = {
        m["id"]: m
        for m in db_list_memories(db_path, user_id)
    }

    # model memory 編號 -> 真實 memory_id
    memory_id_map = {}

    # 真實 memory_id -> model memory 編號
    memory_key_map = {}

    # 給模型看的記憶內容，不包含真實 ID。
    options = {}

    # 每個記憶所關聯的原始句子資料。
    # 這些資料只留在伺服器端。
    direct = {}

    # model claim 編號 -> 真實 claim_id
    claim_id_map = {}

    # 真實 claim_id -> model claim 編號
    claim_key_map = {}

    # model claim 編號 -> 所屬 memory 編號集合
    claim_memory_map = {}

    # 全域唯一的句子編號。
    # 不可在每個 memory 裡重新從 1 開始。
    next_claim_number = 1

    for memory_number, ref in enumerate(refs, start=1):
        memory_key = str(memory_number)
        mid = ref["memory_id"]

        mem = by_id.get(mid)

        if mem is None:
            raise ValueError("記憶來源已不存在，請重新選取。")

        memory_id_map[memory_key] = mid
        memory_key_map[mid] = memory_key

        # 不將真正的 memory ID 傳給模型。
        options[memory_key] = {
            key: value
            for key, value in mem.items()
            if key != "id"
        }

        rows = db_get_correction_context(
            db_path,
            user_id,
            claim_id,
            mid,
        )[3]

        if method != "D":
            rows = [
                row
                for row in rows
                if row["claim_id"] == claim_id
            ]

        direct[memory_key] = rows

        # -----------------------------------------------------
        # 3. 為句子建立全域唯一的暫時編號
        # -----------------------------------------------------

        for row in rows:
            real_claim_id = row["claim_id"]

            # 同一個 claim 如果出現在不同記憶的關聯中，
            # 使用同一個暫時編號，避免重複編號造成歧義。
            claim_key = claim_key_map.get(real_claim_id)

            if claim_key is None:
                claim_key = str(next_claim_number)
                next_claim_number += 1

                claim_key_map[real_claim_id] = claim_key
                claim_id_map[claim_key] = real_claim_id
                claim_memory_map[claim_key] = set()

            claim_memory_map[claim_key].add(memory_key)

    # ---------------------------------------------------------
    # 4. 組成給模型看的 linked_sentences
    # ---------------------------------------------------------

    linked_sentences = {}

    for memory_key, rows in direct.items():
        linked_sentences[memory_key] = []

        for row in rows:
            real_claim_id = row["claim_id"]
            claim_key = claim_key_map[real_claim_id]

            # 不傳 claim_id、note_id 等真實識別碼。
            linked_sentences[memory_key].append({
                "claim_ref": int(claim_key),
                "sentence": row["sentence"],
                "origin": row.get("origin"),
            })

    # ---------------------------------------------------------
    # 5. 建立 system prompt
    # ---------------------------------------------------------

    system = (
        "處理繁體中文生活筆記的修正。"
        "輸入資料是證據與使用者說明。只回傳符合 JSON Schema 的 JSON。"

        "target 是記憶選項的暫時編號，不是真實資料庫 ID。"
        "rewritten_claims 的 key 是句子的暫時編號，不是真實資料庫 ID。"
        "不得自行產生其他編號，也不得把暫時編號改成其他格式。"

        "判斷 operation："
        "correct 表示原先理解錯誤；"
        "successor 表示後來狀態改變；"
        "reword 表示僅潤飾措辭；"
        "keep 表示維持原狀；"
        "clarify 表示資料不足，需要追問。"

        "一次只修正一項記憶。"

        "回傳 target、reason、new_subject、new_value、"
        "valid_from、rewritten_claims。"

        "valid_from 使用台北日期或含時區的 ISO 時刻。"
        "若使用者說從現在開始，可以提供今天日期。"

        "rewritten_claims 是暫時句子編號到改寫句子的對照。"
        "只改寫目標記憶中真正受影響的句子。"
        "保留其他事實、原意與原本語氣。"

        "狀態改變時，早於生效時間的日記保留舊句。"
        "維持時不改句。"
        "潤飾只改所選句。"

        "說明不足時回傳 operation=clarify、target=null，"
        "並在 reason 提出具體追問。"
        "clarify 時 rewritten_claims 必須為空物件。"
    )

    if method == "B":
        system = (
            "依使用者說明直接更新選到的筆記事實。"
            "只回傳符合 JSON Schema 的 JSON。"

            "target 是記憶選項的暫時編號，不是真實資料庫 ID。"
            "rewritten_claims 的 key 是句子的暫時編號，不是真實資料庫 ID。"
            "不得自行產生其他編號，也不得把暫時編號改成其他格式。"

            "operation 使用："
            "correct 代表覆寫事實；"
            "reword 代表只改措辭；"
            "keep 代表維持；"
            "clarify 代表資料不足並在 reason 追問。"

            "不得使用 successor。"
            "保留其他原有事實。"

            "clarify 時 target=null，rewritten_claims 為空物件。"
        )

    # ---------------------------------------------------------
    # 6. 組成 prompt
    # ---------------------------------------------------------

    prompt_data = {
        # 不放 selected claim_id。
        # 以句子內容提供所選目標。
        "selection": selected_text,
        "sentence": claim["sentence"],

        "turns": turns,

        "today": reference_time().date().isoformat(),

        # key 是暫時記憶編號。
        "memories": options,

        # key 是暫時記憶編號。
        # 其中 claim_ref 是全域唯一的暫時句子編號。
        "linked_sentences": linked_sentences,
    }

    prompt = json.dumps(
        prompt_data,
        ensure_ascii=False,
    )

    if len(prompt) > 28000:
        raise ValueError("此句來源過多，請縮小修正範圍。")

    # ---------------------------------------------------------
    # 7. 呼叫模型
    # ---------------------------------------------------------

    try:
        client = Groq(
            api_key=os.getenv("GROQ_API_KEY"),
            timeout=30,
            max_retries=1,
        )

        response = client.chat.completions.create(
            model="openai/gpt-oss-20b",
            messages=[
                {
                    "role": "system",
                    "content": system,
                },
                {
                    "role": "user",
                    "content": prompt,
                },
            ],
            reasoning_effort="low",
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "correction_plan",
                    "strict": True,
                    "schema": CorrFacts.model_json_schema(),
                },
            },
        )

    except Exception:
        # 不把 API key、請求內容或底層錯誤細節暴露給前端。
        raise ValueError("目前無法產生修正預覽，請稍後再試。") from None

    # ---------------------------------------------------------
    # 8. 驗證模型輸出
    # ---------------------------------------------------------

    raw = response.choices[0].message.content

    try:
        plan = CorrFacts.model_validate_json(raw)

    except Exception:
        raise ValueError(
            "模型未提供符合格式的修正預覽。"
        ) from None

    operation = plan.operation
    reason = plan.reason.strip()

    if not reason:
        raise ValueError("模型未提供清楚的修正理由。")

    if operation == "clarify":
        if plan.target is not None:
            raise ValueError("追問方案不應包含修正目標。")

        if plan.rewritten_claims:
            raise ValueError("追問方案不應包含句子改寫。")

        data = {
            "turns": turns,
            "question": reason,
            "draft": None,
        }

    else:
        # -----------------------------------------------------
        # 9. 驗證暫時記憶編號
        # -----------------------------------------------------

        target = plan.target

        # bool 是 int 的子類別，因此要明確排除。
        if (
            not isinstance(target, int)
            or isinstance(target, bool)
        ):
            raise ValueError("模型未提供有效的記憶編號。")

        memory_key = str(target)

        mid = memory_id_map.get(memory_key)
        mem = by_id.get(mid) if mid is not None else None

        if mem is None:
            raise ValueError("模型未定位有效的修正目標。")

        if method == "B" and operation == "successor":
            raise ValueError("目前修正模式不支援狀態變更操作。")

        if operation not in (
            "correct",
            "successor",
            "reword",
            "keep",
        ):
            raise ValueError("模型回傳了不支援的修正操作。")

        if operation in ("correct", "successor"):
            if mem["status"] != "current":
                raise ValueError("請從目前的記憶版本提出事實修正。")

        # -----------------------------------------------------
        # 10. 處理生效日期
        # -----------------------------------------------------

        valid_from = mem["valid_from"]

        if operation == "successor":
            valid_from = successor_start(
                plan.valid_from or "",
                mem["valid_from"],
            )

        # -----------------------------------------------------
        # 11. 驗證模型回傳的句子暫時編號
        # -----------------------------------------------------

        rewrite = {}

        for item in plan.rewritten_claims:
            temp_key = str(item.claim_ref)
            if temp_key in rewrite:
                raise ValueError("模型重複回傳句子編號。")
            rewrite[temp_key] = item.sentence

        if not isinstance(rewrite, dict):
            raise ValueError("模型未回傳有效的句子改寫。")

        # 目標記憶所包含的原始句子。
        target_rows = direct.get(memory_key, [])

        # 計算真正需要修改的資料庫 claim_id。
        active_real_ids = set()

        for row in target_rows:
            real_claim_id = row["claim_id"]

            historic = (
                operation == "successor"
                and row["note_id"].startswith("DIARY_")
                and row["note_id"][6:] < valid_from[:10]
            )

            protected = (
                row["origin"] == "manual"
                and real_claim_id != claim_id
            )

            should_rewrite = (
                operation in ("correct", "successor")
                and not historic
                and not protected
            ) or (
                operation == "reword"
                and real_claim_id == claim_id
            )

            if should_rewrite:
                active_real_ids.add(real_claim_id)

        # -----------------------------------------------------
        # 12. 將模型的暫時 claim 編號轉回真實 ID
        # -----------------------------------------------------

        active_temp_keys = {
            claim_key_map[real_id]
            for real_id in active_real_ids
            if real_id in claim_key_map
        }

        # 不允許模型改寫目標以外的句子。
        if set(rewrite.keys()) - active_temp_keys:
            raise ValueError(
                "模型回傳了不屬於目前修正目標的句子編號。"
            )

        # 確認所有應修改的句子都有改寫結果。
        for temp_key in active_temp_keys:
            text = rewrite.get(temp_key)

            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text) > 4000
            ):
                raise ValueError(
                    "模型未完成受影響句子的改寫，"
                    "請補充說明後重試。"
                )

        # 只在伺服器端轉回真實 claim_id。
        real_rewrite = {
            claim_id_map[temp_key]: rewrite[temp_key].strip()
            for temp_key in active_temp_keys
        }

        # -----------------------------------------------------
        # 13. 驗證新事實
        # -----------------------------------------------------

        subject = mem["subject_id"]
        value = mem["value"]

        if operation in ("correct", "successor"):
            subject = plan.new_subject or subject
            value = plan.new_value or value

            if any(
                not isinstance(field, str)
                or not field.strip()
                or len(field) > 1000
                for field in (subject, value)
            ):
                raise ValueError(
                    "模型缺少完整的人物與新資料。"
                )

            subject = subject.strip()
            value = value.strip()

        # -----------------------------------------------------
        # 14. 建立修正預覽
        # -----------------------------------------------------

        draft_operation = (
            "reword"
            if operation == "keep"
            else operation
        )

        draft = create_correction_preview(
            db_path,
            user_id,
            claim_id,
            "、".join(turns),
            method=method,
            persistent=True,
            explicit_plan={
                # 真實 ID 只在伺服器端使用。
                "target_memory_id": mid,

                "reason": reason,
                "operation": draft_operation,
                "new_subject": subject,
                "new_value": value,
                "valid_from": valid_from,

                # 這裡已經轉回資料庫真正使用的 claim_id。
                "rewritten_claims": real_rewrite,
            },
        )

        draft["check_all_refs"] = method == "D"

        # -----------------------------------------------------
        # 15. 處理週期性記憶
        # -----------------------------------------------------

        if (
            mem["temporal_scope"] == "週期性"
            and operation in ("correct", "successor")
        ):
            from .memory.pipeline import recurrence_rule

            draft["recurrence"] = recurrence_rule(
                value,
                (
                    valid_from
                    or reference_time().date().isoformat()
                )[:10],
            )

            draft["stop_recurrence"] = bool(
                re.search(
                    "不再固定|取消每[週月]|改為單次",
                    turns[-1],
                )
            )

        # -----------------------------------------------------
        # 16. 將不需要修改的句子標示為 keep
        # -----------------------------------------------------

        for item in draft["claims"]:
            if item["claim_id"] not in active_real_ids:
                item.update(
                    decision="keep",
                    after_sentence=item["before_sentence"],
                )

        data = {
            "turns": turns,
            "question": None,
            "draft": draft,
        }

    # ---------------------------------------------------------
    # 17. 儲存預覽
    # ---------------------------------------------------------

    data["selected_text"] = selected_text

    db_save_draft(
        db_path,
        user_id,
        claim_id,
        data,
        previous,
    )

    return data

def preview_diary_facts(db_path: str, user_id: str, claim_id: str, extractor) -> dict:
    from .memory.pipeline import fact_to_candidate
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
