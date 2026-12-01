# -*- coding: utf-8 -*-
"""使用者手動修改日記段落 → 視情況同步長期記憶。

輸入：日期、段落編號、修改後的段落文字。
流程：
1. 以段落編號取出原本的句子，並透過 claim_sources 找出這個段落引用的記憶（只看記憶，不看聊天）。
2. 不用模型，先逐句比對（difflib）找出有變動的句子：
   - 沒有任何變動 → 不做事；只有標點／空白／刪句 → 直接更新文字，不呼叫模型。
   - 有改寫或新增的句子 → 把「原段落、新段落、相關記憶」交給模型判斷。
3. 模型只有三種結論：只是用字修改（不動記憶）／記憶理解錯誤（correct）／新增新事實（add）。
   程式再逐項驗證：記憶必須在相關記憶內且仍有效、evidence 必須逐字出現在『有變動的新句子』中；
   驗證不過的變更一律丟棄（寧可不動記憶）。
4. 套用在同一個交易內完成：新增的系統訊息（當新記憶的來源）、記憶更正與新增、待確認項目、
   句子改寫與來源、歷史版本（revisions）。任何一步失敗都完整回復。

「更動既有記憶」只限 correct（理解錯誤）：舊版標為 corrected，新版沿用原本的 valid_from。
新增記憶沿用保守合併：與現有記憶衝突或不確定的內容不會直接寫入，而是產生待確認項目。
"""
from __future__ import annotations

import difflib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .chat import SESSION_ID
from .database import (
    DiaryConflict, db_apply_diary_edit, db_claims_citing_memories, db_day_memories,
    db_get_diary, db_get_memories_by_ids,
)
from .diary import DiaryError, TZ, WEEKDAYS, _lock_for, _render, fingerprint, parse_day, parse_json_object
from .memory_pipeline import _norm, fact_to_candidate, make_search_record, plan_merge

# 與 extraction.ExtractedFact 的列舉相同（test_diary_edit 會在有 pydantic 時比對，避免兩邊走樣）
FACT_TYPES = ("人物", "事件", "日期", "偏好", "人物關係", "地點", "物品", "情緒", "其他")
MODALITIES = ("已確定", "不確定", "待確認", "意向")
TEMPORAL_SCOPES = ("單次事件", "暫時性", "階段性", "長期性", "週期性", "未知")

MAX_PARAGRAPH_CHARS = 2000
MAX_CHANGES = 6
MAX_OUTPUT_TOKENS = 1200

SYSTEM_PROMPT = """你是 Mori 的「日記→記憶同步」判斷員。使用者手動修改了自己日記中的一個段落，請判斷這些修改是否需要同步到長期記憶。

只有三種結果：
1. 只是用字、語氣、語序、標點或潤飾的調整 → 不更動記憶（changes 留空陣列）。
2. 修改顯示原本某則記憶「理解錯誤」（記憶寫的事實本來就不對，使用者在更正）→ type="correct"。
3. 使用者寫了記憶中沒有的新事實 → type="add"。

規則：
- 只根據標示 ★ 的「有變動的新句子」下判斷；沒有變動的句子只是上下文，不可據此產生變更。
- 「事情後來改變了」不是理解錯誤，不要用 correct。
- correct 只能針對下方列出的記憶（用 M 代號），而且必須是同一件事被改正。
- add 不可與下方已有的記憶重複；不要臆測使用者的心情或動機，不要推論沒寫出的事。
- evidence 必須逐字取自 ★ 標示的新句子。
- 沒有把握時，寧可不更動記憶。
只輸出 JSON，不要任何其他文字，格式：
{"changes":[
{"type":"correct","memory":"M1","new_value":"更正後的內容","new_relation":null,"evidence":"新句子中的原文","reason":"一句話說明"},
{"type":"add","fact_type":"人物|事件|日期|偏好|人物關係|地點|物品|情緒|其他","subject":"主體","event":null,"relation":"關係","value":"內容","modality":"已確定|不確定|待確認|意向","time_expression":null,"temporal_scope":"單次事件|暫時性|階段性|長期性|週期性|未知","evidence":"新句子中的原文"}
]}"""


# ---------------------------------------------------------------- 句子處理與比對

_PUNCT = re.compile(r"[\s。，、！？!?；;：:,.…「」『』（）()“”\"'‘’—\-~～]")
_SENTENCE = re.compile(r"[^。！？!?；;\n]*[。！？!?；;]+[」』）)”’\"']*|[^。！？!?；;\n]+")


def sentence_key(s: str) -> str:
    """比對用：去掉空白與標點。只差標點的兩句視為同一句（純用字格式調整，不需要模型）。"""
    return _PUNCT.sub("", s)


def split_sentences(text: str) -> list[str]:
    """把段落切成句子，保留標點；以句末標點與換行為界，沒有內容的片段丟棄。"""
    out = []
    for piece in _SENTENCE.findall(text.replace("\r\n", "\n")):
        piece = piece.strip()
        if piece and sentence_key(piece):
            out.append(piece)
    return out


def diff_sentences(old: list[str], new: list[str]) -> list[dict]:
    sm = difflib.SequenceMatcher(None, [sentence_key(s) for s in old],
                                 [sentence_key(s) for s in new], autojunk=False)
    return [{"op": tag, "old": [i1, i2], "new": [j1, j2]} for tag, i1, i2, j1, j2 in sm.get_opcodes()]


# ---------------------------------------------------------------- 提示詞與驗證

def build_prompt(day, memories: list[dict], old_sentences: list[str], new_rows: list[dict]) -> str:
    lines = [f"日期：{day.isoformat()}（星期{WEEKDAYS[day.weekday()]}）", "", "【這個段落相關的記憶】"]
    for i, m in enumerate(memories, 1):
        who = "我" if m["subject_id"] == "使用者" else m["subject_id"]
        lines.append(f"M{i}｜{who}｜{m['relation']}：{m['value']}（{m['modality']}、{m.get('temporal_scope') or '未知'}）")
    if not memories:
        lines.append("（無）")
    lines += ["", "【段落原文】"] + ([f"O{i} {s}" for i, s in enumerate(old_sentences, 1)] or ["（這是新增的段落）"])
    lines += ["", "【修改後的段落】（★＝有變動的新句子）"]
    for i, r in enumerate(new_rows, 1):
        lines.append(f"N{i}{' ★' if r['kind'] in ('changed', 'inserted') else ''} {r['text']}")
    return "\n".join(lines)


def _nonempty(v: Any) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def validate_changes(data: dict, labels: dict[str, dict], new_rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """逐項驗證模型的變更。回傳 (通過的變更, 被丟棄的變更及原因)；驗證不過就丟棄，不動記憶。"""
    accepted, rejected = [], []
    raw = data.get("changes")
    if not isinstance(raw, list):
        raise DiaryError("模型回傳的記憶同步格式不正確。")
    touched: set[str] = set()
    changed_keys = [(i, sentence_key(r["text"])) for i, r in enumerate(new_rows) if r["kind"] in ("changed", "inserted")]

    def reject(ch: Any, reason: str) -> None:
        rejected.append({"type": ch.get("type") if isinstance(ch, dict) else None, "reason": reason})

    for ch in raw[:MAX_CHANGES]:
        if not isinstance(ch, dict) or ch.get("type") not in ("correct", "add"):
            reject(ch, "不支援的變更類型")
            continue
        evidence = _nonempty(ch.get("evidence"))
        ev_key = sentence_key(evidence) if evidence else ""
        idx = next((i for i, k in changed_keys if ev_key and ev_key in k), None)
        if idx is None:
            reject(ch, "evidence 沒有逐字出現在有變動的新句子中")
            continue

        if ch["type"] == "correct":
            memory = labels.get(ch.get("memory")) if isinstance(ch.get("memory"), str) else None
            new_value, new_relation = _nonempty(ch.get("new_value")), _nonempty(ch.get("new_relation"))
            if not memory or memory["status"] != "current":
                reject(ch, "指定的記憶不在相關記憶內，或已不是目前有效的記憶")
            elif memory["id"] in touched:
                reject(ch, "同一則記憶在這次修改中只能更正一次")
            elif not new_value:
                reject(ch, "缺少更正後的內容")
            elif _norm(new_value) == _norm(memory["value"]) and (not new_relation or new_relation == memory["relation"]):
                reject(ch, "更正後的內容與原記憶相同")
            else:
                touched.add(memory["id"])
                accepted.append({"type": "correct", "memory": memory, "new_value": new_value,
                                 "new_relation": new_relation, "evidence": evidence, "sentence": idx,
                                 "reason": _nonempty(ch.get("reason"))})
        else:
            subject, relation, value = (_nonempty(ch.get(k)) for k in ("subject", "relation", "value"))
            modality = ch.get("modality")
            if not (subject and relation and value):
                reject(ch, "新增的記憶缺少主體、關係或內容")
            elif modality not in MODALITIES:
                reject(ch, "確定程度不正確")
            else:
                scope = ch.get("temporal_scope")
                fact_type = ch.get("fact_type")
                accepted.append({
                    "type": "add", "sentence": idx, "evidence": evidence,
                    "fact": {"fact_type": fact_type if fact_type in FACT_TYPES else "其他",
                             "subject": subject, "event": _nonempty(ch.get("event")),
                             "relation": relation, "value": value, "modality": modality,
                             "time_expression": _nonempty(ch.get("time_expression")),
                             "temporal_scope": scope if scope in TEMPORAL_SCOPES else "未知",
                             "source_quote": evidence}})
    for ch in raw[MAX_CHANGES:]:
        reject(ch, f"一次最多處理 {MAX_CHANGES} 項變更")
    return accepted, rejected


def judge(complete: Callable[..., str | None], prompt: str, labels: dict[str, dict],
          new_rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """呼叫模型判斷；格式錯誤重試一次，仍失敗則整次修改放棄（不會存入任何內容）。"""
    last: DiaryError | None = None
    for _ in range(2):
        raw = complete(SYSTEM_PROMPT, prompt)
        if raw is None:
            return [], []
        try:
            return validate_changes(parse_json_object(raw), labels, new_rows)
        except DiaryError as exc:
            last = exc
    raise last  # type: ignore[misc]


# ---------------------------------------------------------------- 主流程

def _sources_payload(claims: list[dict]) -> list[dict]:
    return [{"claim_id": c.get("claim_id"), "text": c["text"], "memory_ids": c["memory_ids"],
             "message_ids": c["message_ids"]} for c in claims]


def edit_paragraph(db_path: str, user_id: str, day_str: str | None, paragraph: Any, text: Any, *,
                   complete: Callable[..., str | None] | None = None, preview: bool = False,
                   base_revision: int | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(TZ)
    day = parse_day(day_str, now)
    key = day.isoformat()
    try:
        p_no = int(paragraph)
    except (TypeError, ValueError):
        raise ValueError("段落編號必須是整數。") from None
    if p_no < 1:
        raise ValueError("段落編號必須從 1 開始。")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("段落文字不可為空。")
    if len(text) > MAX_PARAGRAPH_CHARS:
        raise ValueError(f"段落文字最多 {MAX_PARAGRAPH_CHARS} 字。")
    new_sentences = split_sentences(text)
    if not new_sentences:
        raise ValueError("段落文字不可只有標點符號。")
    if base_revision is not None and not isinstance(base_revision, int):
        raise ValueError("base_revision 必須是整數。")

    with _lock_for(user_id, key):
        stored = db_get_diary(db_path, user_id, key)
        if not stored:
            raise DiaryError("這天還沒有日記，請先讀取日記。", status=404)
        paragraph_nos = sorted({c["paragraph_no"] for c in stored["claims"]})
        if p_no > (paragraph_nos[-1] if paragraph_nos else 0) + 1:
            raise ValueError(f"這篇日記只有 {len(paragraph_nos)} 段，無法修改第 {p_no} 段。")
        note = stored["note"]
        old_claims = [c for c in stored["claims"] if c["paragraph_no"] == p_no]
        old_texts = [c["sentence"] for c in old_claims]

        # ---- 1. 不用模型：逐句比對
        blocks = diff_sentences(old_texts, new_sentences)
        new_rows: list[dict] = []
        for b in blocks:
            (i1, i2), (j1, j2) = b["old"], b["new"]
            if b["op"] == "equal":
                for k in range(j2 - j1):
                    old = old_claims[i1 + k]
                    kind = "keep" if old["sentence"] == new_sentences[j1 + k] else "wording"
                    new_rows.append({"text": new_sentences[j1 + k], "kind": kind,
                                     "memory_ids": list(old["memory_ids"]), "message_ids": list(old["message_ids"])})
            elif b["op"] in ("replace", "insert"):
                region = old_claims[i1:i2]
                mem = list(dict.fromkeys(m for c in region for m in c["memory_ids"]))
                msg = list(dict.fromkeys(m for c in region for m in c["message_ids"]))
                for s in new_sentences[j1:j2]:
                    new_rows.append({"text": s, "kind": "changed" if b["op"] == "replace" else "inserted",
                                     "memory_ids": list(mem), "message_ids": list(msg)})
        no_change = old_texts == [r["text"] for r in new_rows]
        if no_change:
            return {"status": "ok", "date": key, "paragraph": p_no, "changed": False, "applied": False,
                    "memory_sync": "none", "diff": [], "memory_changes": _empty_changes(),
                    "needs_review_claims": [], "revision": note["revision"]}

        needs_model = any(r["kind"] in ("changed", "inserted") for r in new_rows)

        # ---- 2. 相關記憶：只經由 claim_sources 關聯取得（不含聊天）
        related_ids = list(dict.fromkeys(m for c in old_claims for m in c["memory_ids"]))
        by_id = {m["id"]: m for m in db_get_memories_by_ids(db_path, user_id, related_ids)}
        related = [by_id[i] for i in related_ids if i in by_id]
        labels = {f"M{i}": m for i, m in enumerate(related, 1)}

        # ---- 3. 模型判斷
        memory_sync, accepted, rejected = "none", [], []
        if needs_model:
            if complete is None:
                memory_sync = "skipped"  # Mock 供應商：只更新文字，不同步記憶
            else:
                prompt = build_prompt(day, related, old_texts, new_rows)
                accepted, rejected = judge(complete, prompt, labels, new_rows)
                memory_sync = "preview" if preview else "applied"

        # ---- 4. 規劃記憶變更
        msg_id = "U_DIARY_" + uuid.uuid4().hex[:12].upper()
        day_noon = datetime(day.year, day.month, day.day, 12, tzinfo=TZ).isoformat()
        recorded_at = now.astimezone(timezone.utc).isoformat()
        corrections, additions, duplicates, reviews, linked, seen = [], [], [], [], [], {}
        sentence_new_mem: dict[int, list[str]] = {}
        corrected_map: dict[str, str] = {}

        for ch in accepted:
            if ch["type"] == "correct":
                old = ch["memory"]
                mem = {
                    "id": "MEM_" + uuid.uuid4().hex[:16].upper(), "logical_id": old["logical_id"],
                    "version": old["version"] + 1, "topic_id": old["topic_id"],
                    "subject_id": old["subject_id"], "event_id": old["event_id"],
                    "relation": ch["new_relation"] or old["relation"], "value": ch["new_value"],
                    "modality": old["modality"], "temporal_scope": old.get("temporal_scope") or "未知",
                    "valid_from": old["valid_from"] or key, "recorded_at": recorded_at,
                }
                corrections.append({"old_id": old["id"], "memory": mem, "search_record": make_search_record(mem),
                                    "quote": ch["evidence"], "reason": ch["reason"]})
                corrected_map[old["id"]] = mem["id"]
                sentence_new_mem.setdefault(ch["sentence"], []).append(mem["id"])
            else:
                cand = fact_to_candidate(ch["fact"], {"id": msg_id, "sent_at": day_noon})
                if cand is None:
                    rejected.append({"type": "add", "reason": "新增的記憶缺少必要欄位"})
                    continue
                slot = (cand["subject_id"], cand["event_id"], cand["relation"])
                if slot in seen:
                    reason = "與同一次修改中的另一項新增重複" if seen[slot] == _norm(cand["value"]) \
                        else "同一次修改中出現互相衝突的新記憶"
                    rejected.append({"type": "add", "reason": reason})
                    continue
                seen[slot] = _norm(cand["value"])
                plan = plan_merge(db_path, user_id, cand)
                if plan["outcome"] == "stored":
                    additions.append({"memory": plan["memory"], "search_record": plan["search_record"],
                                      "quote": ch["evidence"]})
                    sentence_new_mem.setdefault(ch["sentence"], []).append(plan["memory"]["id"])
                elif plan["outcome"] == "duplicate":
                    duplicates.append({"memory_id": plan["existing_id"], "quote": ch["evidence"]})
                    sentence_new_mem.setdefault(ch["sentence"], []).append(plan["existing_id"])
                    linked.append({"id": plan["existing_id"], "evidence": ch["evidence"]})
                elif "review" in plan:
                    reviews.append(plan["review"])

        # ---- 5. 每個句子的來源（每一句至少一個；沒有就以『這次修改』的系統訊息當來源）
        sentences = []
        uses_message = False
        for i, r in enumerate(new_rows):
            mem, msgs = list(r["memory_ids"]), list(r["message_ids"])
            if r["kind"] == "changed" and any(m in corrected_map for m in mem):
                mem = [corrected_map.get(m, m) for m in mem]
                msgs = []  # 原本的聊天支持的是被更正的舊內容，不再當作這句的來源
            mem += sentence_new_mem.get(i, [])
            if not mem and not msgs:
                msgs, uses_message = [msg_id], True
            sentences.append({"text": r["text"], "memory_ids": list(dict.fromkeys(mem)),
                              "message_ids": list(dict.fromkeys(msgs))})

        message = None
        if corrections or additions or duplicates or reviews or uses_message:
            message = {"id": msg_id, "session_id": f"{user_id}:{SESSION_ID}", "text": text.strip(),
                       "sent_at": recorded_at}

        # ---- 6. 更正後仍引用舊記憶的句子（未改動的句子、其他段落）→ 標記需要檢查
        needs_review = []
        if corrected_map:
            for s_no, (r, s) in enumerate(zip(new_rows, sentences), 1):
                hit = [m for m in r["memory_ids"] if m in corrected_map]
                if r["kind"] in ("keep", "wording") and hit:
                    needs_review.append({"claim_id": f"DC_{key}_{p_no}_{s_no}", "paragraph": p_no,
                                         "text": s["text"], "memory_id": hit[0]})
            for c in db_claims_citing_memories(db_path, user_id, note["note_id"], list(corrected_map)):
                if c["paragraph_no"] != p_no:
                    needs_review.append({"claim_id": c["claim_id"], "paragraph": c["paragraph_no"],
                                         "text": c["sentence"], "memory_id": c["memory_id"]})

        # ---- 7. 修改後的來源指紋（讓下一次讀取不會因為我們自己的修改而重新生成）
        before_day = db_day_memories(db_path, user_id, key)
        after_day = [m for m in before_day if m["id"] not in corrected_map]
        for new in [c["memory"] for c in corrections] + [a["memory"] for a in additions]:
            if (new.get("valid_from") or new["recorded_at"])[:10] == key:
                after_day.append({"version": new.get("version", 1), **new})

        diff = [{"op": b["op"], "old": old_texts[b["old"][0]:b["old"][1]],
                 "new": [r["text"] for r in new_rows[b["new"][0]:b["new"][1]]]}
                for b in blocks if b["op"] != "equal" or
                any(old_texts[b["old"][0] + k] != new_rows[b["new"][0] + k]["text"] for k in range(b["new"][1] - b["new"][0]))]
        changes = {
            "corrected": [{"old": {"id": c["old_id"], "value": by_id[c["old_id"]]["value"],
                                   "relation": by_id[c["old_id"]]["relation"]},
                           "new": {"id": c["memory"]["id"], "value": c["memory"]["value"],
                                   "relation": c["memory"]["relation"]},
                           "evidence": c["quote"], "reason": c["reason"]} for c in corrections],
            "added": [{"id": a["memory"]["id"], "subject_id": a["memory"]["subject_id"],
                       "relation": a["memory"]["relation"], "value": a["memory"]["value"],
                       "modality": a["memory"]["modality"], "valid_from": a["memory"]["valid_from"],
                       "evidence": a["quote"]} for a in additions],
            "linked_existing": linked,
            "reviews": [{"id": r["id"], "kind": r["kind"], "question": r["question"]} for r in reviews],
            "rejected": rejected,
        }
        result = {"status": "ok", "date": key, "paragraph": p_no, "changed": True, "memory_sync": memory_sync,
                  "diff": diff, "memory_changes": changes, "needs_review_claims": needs_review}

        if preview:
            return {**result, "applied": False, "revision": note["revision"],
                    "sentences": [{"text": s["text"], "has_memory_source": bool(s["memory_ids"])} for s in sentences]}

        before = _sources_payload([{**c, "text": c["sentence"]} for c in old_claims])
        after = [{"claim_id": f"DC_{key}_{p_no}_{n}", **s} for n, s in enumerate(sentences, 1)]
        plan = {
            "note_id": note["note_id"], "entry_date": key, "paragraph_no": p_no,
            "base_revision": base_revision, "old_texts": old_texts, "sentences": sentences,
            "message": message, "corrections": corrections, "additions": additions,
            "duplicates": duplicates, "reviews": reviews,
            "source_hash": fingerprint(after_day), "memory_count": len(after_day),
            "history_id": "DEDIT_" + uuid.uuid4().hex[:16].upper(), "edited_at": recorded_at,
            "history": {"before": {"revision": note["revision"], "sentences": before},
                        "after": {"revision": note["revision"] + 1, "sentences": after}},
        }
        try:
            db_apply_diary_edit(db_path, user_id, plan)
        except DiaryConflict as exc:
            raise DiaryError(str(exc), status=409) from exc
        return {**result, "applied": True,
                "diary": _render(db_path, user_id, db_get_diary(db_path, user_id, key), state="edited")}


def _empty_changes() -> dict:
    return {"corrected": [], "added": [], "linked_existing": [], "reviews": [], "rejected": []}
