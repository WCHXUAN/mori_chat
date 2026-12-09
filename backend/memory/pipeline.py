# -*- coding: utf-8 -*-
"""Batch extraction: validate source IDs, then use MemoryService for all writes."""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from backend.database import (
    build_search_text, compute_text_hash,
    db_extraction_context, db_mark_messages_extracted,
    db_memories_needing_embedding, db_pending_user_messages,
    db_record_extraction_failures, db_update_memory_embedding,
    db_users_with_pending_messages,
)
from .embedding import embedding_model_name, safe_embedding, tokenize_chinese, tokenization_version
from backend.temporal import local_instant

BATCH_MAX_CHARS = 1500       # 單次送進擷取模型的文字上限
MIN_MESSAGE_CHARS = 4        # 少於這個字數的訊息直接略過
TRIGGER_PENDING = 8          # 累積幾則未處理訊息就觸發
TRIGGER_IDLE_MINUTES = 10    # 最後一則訊息閒置幾分鐘就觸發

_GREETING = re.compile(
    r"^(你好|哈囉|嗨|hi|hello|hey|早安|午安|晚安|謝謝|感謝|好的?|嗯+|ok|okay|掰掰|再見|哈+|xd)[!！。.~～\s]*$",
    re.IGNORECASE,
)

_user_locks: dict[str, threading.Lock] = {}
_user_locks_guard = threading.Lock()
logger = logging.getLogger("mori.extraction")
_last_runs = {}


def _lock_for(user_id: str) -> threading.Lock:
    with _user_locks_guard:
        return _user_locks.setdefault(user_id, threading.Lock())


class PipelineUnavailable(Exception):
    """缺少必要套件或設定，無法執行擷取。"""
    status = 503


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def should_extract(text: str) -> bool:
    t = (text or "").strip()
    return len(t) >= MIN_MESSAGE_CHARS and not _GREETING.match(t)


def needs_record(text):
    """空模型結果不是省略證據；只略過明確的交談控制與一般知識問題。"""
    return should_extract(text) and not re.fullmatch(
        r"(?:今天就先聊到這裡|先這樣就好|謝謝你的回答|請問什麼是[^。！？?]+[？?]?)", text.strip())


def make_search_record(memory: dict) -> dict:
    search_text = build_search_text(memory)
    vector, model_name = safe_embedding(search_text, strict=True)
    return {
        "search_text": search_text,
        "text_hash": compute_text_hash(search_text),
        "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
        "vector_json": json.dumps(vector),
        "embedding_model": model_name,
        "dimension": len(vector),
        "prep_version": tokenization_version(),
    }


def merge_candidate(db_path,user_id,cand,*,memory_service=None):
    from .models import SourceRef
    if memory_service is None: raise PipelineUnavailable('請使用 MemoryService。')
    result=memory_service.add_memory(user_id,{k:cand[k] for k in ('content','kind','event_time') if k in cand},[SourceRef('message',cand['message_id'])])
    return {'added':'stored','corrected':'stored','updated':'stored','duplicate':'duplicate','conflict':'review_conflict','unsupported':'unsupported'}[result.status]

def _chunks(messages: list[dict]) -> Iterable[list[dict]]:
    chunk: list[dict] = []
    size = 0
    for m in messages:
        if chunk and (m["session_id"] != chunk[0]["session_id"] or size + len(m["text"]) > BATCH_MAX_CHARS):
            yield chunk
            chunk, size = [], 0
        chunk.append(m)
        size += len(m["text"]) + 1
    if chunk:
        yield chunk


def run_extraction_batch(db_path: str, user_id: str, *,
                         extractor: Callable[[str], Any] | None = None,
                         retry: bool = False, message_ids=None, memory_service=None) -> dict:
    """處理待擷取訊息，保留部分成功並記錄未完成項目。

    同一使用者同時只會有一個批次在跑（背景掃描與手動、日記讀取可能同時觸發）。
    """
    if extractor is mock_extractor:
        return {"processed": 0, "stored": 0, "error": None, "mock": True}
    key = (str(db_path), user_id)
    with _lock_for(key):
        _last_runs[key] = {"state": "running"}
        try:
            result = _run_extraction_batch(db_path, user_id, extractor, retry=retry, message_ids=message_ids, memory_service=memory_service)
            state = "partial" if result["error"] and (result["stored"] or result["processed"]) else "failed" if result["error"] else "success"
            _last_runs[key] = {"state": state, "summary": result}
            logger.info("result state=%s processed=%s stored=%s incomplete=%s reasons=%s", state,
                        result["processed"], result["stored"], result["incomplete"], result["rejections"])
            return result
        except Exception:
            _last_runs[key] = {"state": "database_or_internal_error"}
            logger.exception("extraction internal failure", exc_info=False)
            raise


def extraction_status(db_path, user_id):
    pending = db_pending_user_messages(db_path, user_id)
    parked = db_pending_user_messages(db_path, user_id, min_attempts=3, max_attempts=2147483647)
    return {**_last_runs.get((str(db_path), user_id), {"state": "idle"}),
            "pending": len(pending), "parked": len(parked)}


def mock_extractor(_text):
    return {"facts": []}


def _run_extraction_batch(
    db_path, user_id, extractor, *, retry=False, message_ids=None, memory_service=None
):
    from .event_time import validate_fields, source_rule
    from .context import dialogue_refs, CONTEXT_MESSAGES, no_record
    from .extraction_input import build_batch_payload
    from .models import MemoryValidationError
    summary = dict(
        pending=0,
        skipped=0,
        processed=0,
        facts=0,
        stored=0,
        duplicates=0,
        reviews=0,
        discarded=0,
        incomplete=0,
        error=None,
        rejections={},
        coverage_unverified=0,
        recovery_calls=0,
        model_calls=0,
        failures=[]
    )
    summary["failures"] = []
    pending = db_pending_user_messages(db_path, user_id, message_ids=message_ids)
    parked = db_pending_user_messages(
        db_path,
        user_id,
        min_attempts=3,
        max_attempts=2147483647,
        message_ids=message_ids,
    )
    if retry:
        pending.extend(parked)
    elif parked:
        summary.update(incomplete=len(parked), error="部分訊息等待手動重新擷取。")
    summary["pending"] = len(pending)
    if not pending:
        return summary
    if memory_service is None:
        raise PipelineUnavailable("擷取必須提供 MemoryService。")
    if extractor is None:
        raise PipelineUnavailable("擷取必須提供已配置的 extractor。")
    extract = extractor
    todo = [
        m
        for m in pending
        if not m["id"].startswith("U_CORR_")
        and not no_record(m["text"])
        and (
            needs_record(m["text"])
            or re.fullmatch(
                r"(?:對|對啊|是|是的|沒錯|不是|不對|沒問題|確實)[。！!\s]*",
                m["text"].strip(),
            )
        )
    ]
    skipped = [m for m in pending if m not in todo]
    db_mark_messages_extracted(
        db_path, user_id, [(m["id"], "skipped", 0) for m in skipped], _now().isoformat()
    )
    summary["skipped"] = len(skipped)
    for chunk in _chunks(todo):
        if summary["model_calls"] >= 6:
            summary["incomplete"] += len(chunk)
            summary["error"] = "已達擷取呼叫上限。"
            continue
        by_id = {m["id"]: m for m in chunk}
        counts = {mid: 0 for mid in by_id}
        failed = set()
        try:
            windows = {
                m["id"]: db_extraction_context(
                    db_path,
                    user_id,
                    m,
                    with_ids=True,
                    include_assistant=True,
                    limit=CONTEXT_MESSAGES,
                )
                for m in chunk
            }
            # One copy per context row, with explicit per-target context IDs.
            payload=build_batch_payload(chunk,windows)
            text=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
            summary["model_calls"] += 1
            result = extract(text)
            facts = _get(result, "facts")
            if not isinstance(facts, list):
                raise ValueError("invalid facts")

            def resolve_index(index):
                return chunk[index]['id'] if type(index) is int and 0<=index<len(chunk) else None
            def record_invalid(index,reason):
                mid=resolve_index(index)
                failed.update([mid] if mid is not None else by_id)
                summary['discarded']+=1
                summary['failures'].append(dict(
                    stage=('extraction_source_validation'
                        if reason in ('invalid_source_index','invalid_source_quote')
                        else 'extraction_fact_validation'),
                    source_index=index,
                    source_message_id=mid,
                    reason=reason
                    )
                )
            for invalid in getattr(result,'_invalid_facts',[]):
                summary['facts']+=1
                record_invalid(invalid['source_index'],invalid['reason'])
            for fact in facts:
                summary["facts"] += 1
                index=_get(fact,'source_index'); mid=resolve_index(index); quote=_get(fact,'source_quote')
                if mid is None:
                    record_invalid(index,'invalid_source_index')
                    continue
                if not isinstance(quote,str) or not quote.strip() or quote not in by_id[mid]['text']:
                    record_invalid(index,'invalid_source_quote')
                    continue
                try:
                    rule = _get(fact, "event_time")
                    if hasattr(rule, "model_dump"):
                        rule = rule.model_dump()
                    elif hasattr(rule, "dict"):
                        rule = rule.dict()
                    fields = validate_fields(
                        dict(
                            content=_get(fact, "content"),
                            kind=_get(fact, "kind"),
                            event_time=source_rule(rule, by_id[mid]["timezone"]),
                        )
                    )
                    refs, context_ids = dialogue_refs(windows[mid], mid)
                    r = memory_service.add_memory(
                        user_id,
                        fields,
                        refs,
                        context_message_ids=context_ids,
                        primary_source_id=mid,
                    )
                    if r.status == "unsupported":
                        summary["discarded"] += 1
                        summary["rejections"]["unsupported"] = (
                            summary["rejections"].get("unsupported", 0) + 1
                        )
                        continue
                    summary[
                        {
                            "added": "stored",
                            "corrected": "stored",
                            "updated": "stored",
                            "duplicate": "duplicates",
                            "conflict": "reviews",
                        }[r.status]
                    ] += 1
                    counts[mid] += 1
                except Exception as exc:
                    failed.add(mid);summary['discarded']+=1
                    summary['failures'].append(dict(stage='memory_write',source_index=index,source_message_id=mid,error_type=type(exc).__name__,error=str(exc) if isinstance(exc,MemoryValidationError) else '記憶寫入失敗。'))
                    logger.exception('記憶寫入失敗')
        except Exception as exc:
            failed.update(by_id)
            summary['failures'].append(dict(stage='extraction',error_type=type(exc).__name__,reason='batch_failed'))
            logger.exception('記憶擷取失敗')

        done = [
            (mid, "done", count) for mid, count in counts.items() if mid not in failed
        ]
        db_mark_messages_extracted(db_path, user_id, done, _now().isoformat())
        db_record_extraction_failures(db_path, user_id, sorted(failed))
        summary["processed"] += len(done)
        summary["incomplete"] += len(failed)
        if failed:
            summary["error"] = "部分訊息擷取未完成，成功寫入的記憶已保留。"
    return summary


def due_reason(pending: int, last_sent_at: str, now: datetime) -> str | None:
    if pending >= TRIGGER_PENDING:
        return "count"
    last = local_instant(last_sent_at)
    if pending > 0 and now - last >= timedelta(minutes=TRIGGER_IDLE_MINUTES):
        return "idle"
    return None


def process_due_users(db_path: str, *, now: datetime | None = None,
                      extractor: Callable[[str], Any] | None = None, memory_service=None) -> list[dict]:
    """掃描所有使用者，對達到觸發條件者執行批次擷取（供背景執行緒定期呼叫）。"""
    now = now or _now()
    results = []
    for row in db_users_with_pending_messages(db_path):
        reason = due_reason(row["pending"], row["last_sent_at"], now)
        if reason:
            results.append({"user_id": row["user_id"], "reason": reason,
                            "summary": run_extraction_batch(db_path, row["user_id"], extractor=extractor, memory_service=memory_service)})
    return results


def list_open_reviews(db_path,user_id):
    from .repository import MemoryRepository
    return MemoryRepository(db_path).list_reviews(user_id)

def resolve_review(db_path,user_id,review_id,action):
    from .repository import MemoryRepository
    from .conflict_resolver import ConflictResolver
    return ConflictResolver(MemoryRepository(db_path)).select(user_id,review_id,action)

def reindex_embeddings(db_path: str, user_id: str | None = None) -> dict:
    """為 embedding_model 與目前設定不同（含先前失敗標為 none）的記憶重新建立向量。

    向量服務不可用時立即停止，不會逐筆重試。
    """
    model = embedding_model_name()
    rows = db_memories_needing_embedding(db_path, user_id, model)
    updated = 0
    for row in rows:
        vector, used = safe_embedding(row["search_text"])
        if used == "none":
            return {"updated": updated, "remaining": len(rows) - updated, "error": "向量服務無法使用。"}
        db_update_memory_embedding(db_path, row["user_id"], row["memory_id"],
                                   json.dumps(vector), used, len(vector))
        updated += 1
    return {"updated": updated, "remaining": 0, "error": None}
