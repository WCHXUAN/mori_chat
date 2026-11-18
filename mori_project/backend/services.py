# -*- coding: utf-8 -*-
"""
核心業務邏輯模組：
1. 批次匯入測試案例 JSON 至 SQLite (`import_case_to_db`)
2. 選句修正預覽產生 (`create_correction_preview`) — 支援 B / C / D 三種比較方法
3. 確認修改並於短交易內原子提交 (`confirm_correction_commit`) — 含 expected_version 樂觀鎖、request_id 唯一防重送與錯誤自動回滾
"""

import json
import uuid
from datetime import datetime
from typing import Dict, Any, List, Optional
from .database import get_connection, init_db, build_search_text, compute_text_hash
from .llm_client import tokenize_chinese, get_embedding

# 短期記憶體保存預覽草稿 (符合提案：「預覽草稿留在後端短期狀態，正式資料維持目前版本」)
PREVIEW_DRAFTS: Dict[str, Dict[str, Any]] = {}


def import_case_to_db(db_path: str, case_data: Dict[str, Any], clear_existing: bool = True) -> Dict[str, Any]:
    """
    將一組完整的測試情境 JSON（含對話、初始記憶、筆記句子、引用與週期規則）一次匯入 SQLite 10 張資料表。
    這讓你不需要手動逐條輸入，可透過腳本或 API 一鍵載入任何案例！
    """
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if clear_existing:
                for tbl in [
                    "claim_refs", "note_claims", "notes", "memory_recurrences",
                    "memory_search", "memory_sources", "memories", "messages",
                    "conversations", "revisions"
                ]:
                    conn.execute(f"DELETE FROM {tbl}")

            for c in case_data.get("conversations", []):
                conn.execute(
                    "INSERT INTO conversations (id, started_at) VALUES (?, ?)",
                    (c["id"], c["started_at"])
                )

            for msg in case_data.get("messages", []):
                conn.execute(
                    "INSERT INTO messages (id, session_id, role, text, sent_at) VALUES (?, ?, ?, ?, ?)",
                    (msg["id"], msg["session_id"], msg["role"], msg["text"], msg["sent_at"])
                )

            for m in case_data.get("memories", []):
                conn.execute("""
                    INSERT INTO memories (
                        id, logical_id, version, topic_id, subject_id, event_id,
                        relation, value, modality, status, valid_from, valid_to, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    m["id"], m["logical_id"], m["version"], m["topic_id"],
                    m["subject_id"], m["event_id"], m["relation"], m["value"],
                    m.get("modality", "已確定"), m.get("status", "current"),
                    m.get("valid_from"), m.get("valid_to"), m["recorded_at"]
                ))

                # 同步產生 memory_search 搜尋列
                s_text = build_search_text(m)
                t_hash = compute_text_hash(s_text)
                tokens = tokenize_chinese(s_text)
                vec = get_embedding(s_text)
                conn.execute("""
                    INSERT INTO memory_search (
                        memory_id, search_text, text_hash, tokens_json, vector_json,
                        embedding_model, dimension, prep_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    m["id"], s_text, t_hash, json.dumps(tokens, ensure_ascii=False),
                    json.dumps(vec), "text-embedding-3-small", len(vec), "jieba-v1"
                ))

            for ms in case_data.get("memory_sources", []):
                conn.execute(
                    "INSERT INTO memory_sources (memory_id, message_id) VALUES (?, ?)",
                    (ms["memory_id"], ms["message_id"])
                )

            for n in case_data.get("notes", []):
                conn.execute(
                    "INSERT INTO notes (note_id, topic_id, title, event_date) VALUES (?, ?, ?, ?)",
                    (n["note_id"], n["topic_id"], n["title"], n.get("event_date", "2026-04-10"))
                )

            for nc in case_data.get("note_claims", []):
                conn.execute("""
                    INSERT INTO note_claims (
                        claim_id, note_id, paragraph_no, sentence_no, sentence, version
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    nc["claim_id"], nc["note_id"], nc["paragraph_no"],
                    nc["sentence_no"], nc["sentence"], nc.get("version", 1)
                ))

            for cr in case_data.get("claim_refs", []):
                conn.execute(
                    "INSERT INTO claim_refs (claim_id, memory_id) VALUES (?, ?)",
                    (cr["claim_id"], cr["memory_id"])
                )

            for rec in case_data.get("memory_recurrences", []):
                conn.execute("""
                    INSERT INTO memory_recurrences (
                        id, memory_id, frequency, interval_value, weekdays_json,
                        day_of_month, start_date, end_date, timezone
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    rec["id"], rec["memory_id"], rec["frequency"],
                    rec.get("interval_value", 1), rec.get("weekdays_json"),
                    rec.get("day_of_month"), rec["start_date"], rec.get("end_date"),
                    rec.get("timezone", "Asia/Taipei")
                ))

            conn.commit()
            return {
                "status": "ok",
                "case_id": case_data.get("case_id", "custom"),
                "memories_imported": len(case_data.get("memories", [])),
                "claims_imported": len(case_data.get("note_claims", []))
            }
        except Exception as e:
            conn.rollback()
            raise e


def create_correction_preview(
    db_path: str,
    claim_id: str,
    correction_text: str,
    valid_from: Optional[str] = None,
    method: str = "D",
    explicit_plan: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    對應端點 POST /corrections/preview：
    判讀修正原因 (correct / successor / reword / keep)，並在 D 組執行 claim_refs 一層直接引用查詢。
    """
    with get_connection(db_path) as conn:
        claim = conn.execute(
            "SELECT * FROM note_claims WHERE claim_id = ?", (claim_id,)
        ).fetchone()
        if not claim:
            raise ValueError(f"找不到指定的筆記句子 claim_id={claim_id}")

        refs = conn.execute(
            "SELECT memory_id FROM claim_refs WHERE claim_id = ?", (claim_id,)
        ).fetchall()
        if not refs:
            raise ValueError(f"句子 {claim_id} 沒有綁定任何記憶引用")

        target_mem_id = explicit_plan.get("target_memory_id") if explicit_plan else refs[0]["memory_id"]
        target_mem = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (target_mem_id,)
        ).fetchone()
        if not target_mem:
            target_mem = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (refs[0]["memory_id"],)
            ).fetchone()

        # 判讀原因與操作類型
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

        # 方法 B 不強制時間與歷史規則，直接覆寫舊記憶
        effective_op = "direct_overwrite_B" if (method == "B" and operation in ("correct", "successor")) else operation

        # 查詢所有直接引用此 memory_id 的筆記句子 (上限 4 句)
        all_direct_rows = conn.execute("""
            SELECT nc.* FROM note_claims nc
            JOIN claim_refs cr ON nc.claim_id = cr.claim_id
            WHERE cr.memory_id = ?
            ORDER BY nc.note_id, nc.paragraph_no, nc.sentence_no
            LIMIT 4
        """, (target_mem["id"],)).fetchall()

        claim_plans = []
        rewritten_map = (explicit_plan or {}).get("rewritten_claims", {})

        for row in all_direct_rows:
            cid = row["claim_id"]
            is_selected = (cid == claim_id)
            if method != "D" and not is_selected:
                # B 與 C 不執行程式強制枚舉跨筆記直接引用更新
                claim_plans.append({
                    "claim_id": cid,
                    "note_id": row["note_id"],
                    "expected_version": row["version"],
                    "decision": "keep",
                    "before_sentence": row["sentence"],
                    "after_sentence": row["sentence"],
                    "note": f"方法 {method} 未強制重查此跨筆記引用句"
                })
            else:
                after_sent = rewritten_map.get(cid)
                if not after_sent:
                    # 預設替換舊值為新值，保留句子內其他獨立資訊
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
                    "note": "選取目標句" if is_selected else "D 組透過 claim_refs 直接引用同步更新"
                })

        preview_id = "PRV_" + uuid.uuid4().hex[:8].upper()
        request_id = "REQ_" + uuid.uuid4().hex[:10].upper()

        draft = {
            "preview_id": preview_id,
            "request_id": request_id,
            "method": method,
            "target": {
                "memory_id": target_mem["id"],
                "logical_id": target_mem["logical_id"],
                "expected_version": target_mem["version"]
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
                "valid_to": target_mem["valid_to"]
            },
            "after": {
                "subject_id": new_subject,
                "relation": target_mem["relation"],
                "value": new_value,
                "modality": target_mem["modality"],
                "valid_from": eff_valid_from,
                "valid_to": None
            },
            "claims": claim_plans
        }

        PREVIEW_DRAFTS[preview_id] = draft
        return draft


def confirm_correction_commit(
    db_path: str,
    preview_id: str,
    request_id: Optional[str] = None,
    simulate_failure_step: Optional[str] = None
) -> Dict[str, Any]:
    """
    對應端點 POST /corrections/confirm：
    在單一 SQLite 短交易內核對版本與 request_id，並同步提交：
    1. 新增修正訊息至 messages
    2. 更新舊記憶狀態 (corrected / historical) 並寫入新版本記憶至 memories
    3. 寫入新版搜尋文字與向量至 memory_search
    4. 更新受影響句子至 note_claims 與 claim_refs
    5. 寫入修訂沿革至 revisions
    若中途發生任何錯誤 (或指定 simulate_failure_step)，立即 ROLLBACK 確保正式資料維持原值。
    """
    with get_connection(db_path) as conn:
        # 1. 檢查 request_id 是否已提交過 (Idempotency 防重送)
        if request_id:
            existing_rev = conn.execute(
                "SELECT * FROM revisions WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing_rev:
                return {
                    "status": "idempotent_replay",
                    "request_id": request_id,
                    "message": "此 request_id 已完成提交，直接返回原結果（未重複寫入）",
                    "revision": dict(existing_rev)
                }

        draft = PREVIEW_DRAFTS.get(preview_id)
        if not draft:
            raise ValueError(f"找不到預覽草稿 preview_id={preview_id}")

        req_id = request_id or draft["request_id"]
        target_info = draft["target"]

        # 在進入交易前先準備好新版搜尋向量 (符合提案：「向量生成與模型呼叫先在交易外完成」)
        new_search_text = (
            f"人物：{draft['after']['subject_id']}；事件：E_UPDATED；"
            f"關係：{draft['after']['relation']}；值：{draft['after']['value']}；語氣：{draft['after']['modality']}"
        )
        new_text_hash = compute_text_hash(new_search_text)
        new_tokens_json = json.dumps(tokenize_chinese(new_search_text), ensure_ascii=False)
        new_vec = get_embedding(new_search_text)
        new_vec_json = json.dumps(new_vec)

        try:
            conn.execute("BEGIN IMMEDIATE")

            # 2. 核對記憶 expected_version (樂觀鎖)
            cur_mem = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (target_info["memory_id"],)
            ).fetchone()
            if not cur_mem or cur_mem["version"] != target_info["expected_version"]:
                raise RuntimeError("VERSION_CONFLICT: 目標記憶版本已改變，請重新產生預覽")

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            last_conv = conn.execute("SELECT id FROM conversations ORDER BY started_at DESC LIMIT 1").fetchone()
            session_id = last_conv["id"] if last_conv else "S01"

            # 3. 保存修正說明訊息
            corr_msg_id = "U_CORR_" + uuid.uuid4().hex[:6].upper()
            conn.execute(
                "INSERT INTO messages (id, session_id, role, text, sent_at) VALUES (?, ?, ?, ?, ?)",
                (corr_msg_id, session_id, "user", draft["correction_text"], now_str)
            )

            op = draft["operation"]
            new_mem_id = cur_mem["id"]

            if op == "reword":
                pass
            elif op == "direct_overwrite_B":
                # B 組：直接覆寫原記憶列，不保留歷史版本
                conn.execute("""
                    UPDATE memories
                    SET subject_id = ?, value = ?, valid_from = ?, recorded_at = ?
                    WHERE id = ?
                """, (
                    draft["after"]["subject_id"], draft["after"]["value"],
                    draft["after"]["valid_from"], now_str, cur_mem["id"]
                ))
                conn.execute("""
                    UPDATE memory_search
                    SET search_text = ?, text_hash = ?, tokens_json = ?, vector_json = ?
                    WHERE memory_id = ?
                """, (new_search_text, new_text_hash, new_tokens_json, new_vec_json, cur_mem["id"]))
                conn.execute(
                    "INSERT OR IGNORE INTO memory_sources (memory_id, message_id) VALUES (?, ?)",
                    (cur_mem["id"], corr_msg_id)
                )
            else:
                # C 與 D 組：區分 corrected 與 historical 並建立新版本
                if op == "correct":
                    conn.execute(
                        "UPDATE memories SET status = 'corrected' WHERE id = ?",
                        (cur_mem["id"],)
                    )
                elif op == "successor":
                    conn.execute(
                        "UPDATE memories SET status = 'historical', valid_to = ? WHERE id = ?",
                        (draft["after"]["valid_from"], cur_mem["id"])
                    )

                next_ver = int(cur_mem["version"]) + 1
                base_prefix = cur_mem["id"].split("_v")[0]
                new_mem_id = f"{base_prefix}_v{next_ver}"

                conn.execute("""
                    INSERT INTO memories (
                        id, logical_id, version, topic_id, subject_id, event_id,
                        relation, value, modality, status, valid_from, valid_to, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?)
                """, (
                    new_mem_id, cur_mem["logical_id"], next_ver, cur_mem["topic_id"],
                    draft["after"]["subject_id"], cur_mem["event_id"],
                    draft["after"]["relation"], draft["after"]["value"],
                    draft["after"]["modality"], draft["after"]["valid_from"], now_str
                ))

                if simulate_failure_step == "after_memory_insert":
                    raise RuntimeError("SIMULATED_FAILURE: 記憶寫入後模擬中斷，測試交易回滾")

                # 寫入新版 memory_search
                conn.execute("""
                    INSERT INTO memory_search (
                        memory_id, search_text, text_hash, tokens_json, vector_json,
                        embedding_model, dimension, prep_version
                    ) VALUES (?, ?, ?, ?, ?, 'text-embedding-3-small', ?, 'jieba-v1')
                """, (new_mem_id, new_search_text, new_text_hash, new_tokens_json, new_vec_json, len(new_vec)))

                # 連結原始來源與本次修正訊息
                conn.execute(
                    "INSERT INTO memory_sources (memory_id, message_id) VALUES (?, ?)",
                    (new_mem_id, corr_msg_id)
                )

            if simulate_failure_step == "before_claims_update":
                raise RuntimeError("SIMULATED_FAILURE: 搜尋列寫入後、筆記更新前模擬例外")

            # 4. 更新受影響筆記句子與引用
            updated_claims_count = 0
            for cp in draft["claims"]:
                if cp["decision"] == "rewrite":
                    conn.execute("""
                        UPDATE note_claims
                        SET sentence = ?, version = version + 1
                        WHERE claim_id = ? AND version = ?
                    """, (cp["after_sentence"], cp["claim_id"], cp["expected_version"]))
                    updated_claims_count += 1

                    if new_mem_id != cur_mem["id"]:
                        conn.execute("""
                            UPDATE claim_refs
                            SET memory_id = ?
                            WHERE claim_id = ? AND memory_id = ?
                        """, (new_mem_id, cp["claim_id"], cur_mem["id"]))

            # 5. 寫入 revisions
            conn.execute("""
                INSERT INTO revisions (request_id, before_json, after_json, reason, recorded_at)
                VALUES (?, ?, ?, ?, ?)
            """, (
                req_id,
                json.dumps(draft["before"], ensure_ascii=False),
                json.dumps({**draft["after"], "new_memory_id": new_mem_id, "method": draft["method"]}, ensure_ascii=False),
                draft["reason"],
                now_str
            ))

            conn.commit()
            PREVIEW_DRAFTS.pop(preview_id, None)
            return {
                "status": "committed",
                "request_id": req_id,
                "new_memory_id": new_mem_id,
                "updated_claims_count": updated_claims_count
            }
        except Exception as e:
            conn.rollback()
            raise e
