# -*- coding: utf-8 -*-
"""批次擷取 → 長期記憶（保守合併）。

流程：
1. 取出尚未擷取的使用者訊息，先用規則過濾問候與過短內容（不呼叫模型）。
2. 把剩下的訊息分批送進 extract_facts（一批只付一次固定 prompt 的成本）。
3. 每筆資訊的 source_quote 必須能在某一則訊息中找到，找不到就丟棄。
4. 保守合併：
   - 使用者明示不確定 → 保留語氣；模型理解不確定 → memory_reviews 請使用者確認
   - 與目前有效記憶完全相同 → 只補一筆來源連結
   - 同一主體、事件、關係但內容不同 → 不自動覆蓋，放進 memory_reviews 詢問
   - 其餘 → 新增記憶
5. 擷取狀態記在 extraction_state，同一則訊息不會重複擷取；擷取失敗的訊息保持未處理，下次重試。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from backend.database import (
    build_search_text, compute_text_hash,
    db_add_memory_source, db_extraction_context, db_find_current_memories, db_get_memory, db_get_review,
    db_insert_review, db_list_reviews, db_mark_messages_extracted, db_list_memories,
    db_memories_needing_embedding, db_pending_user_messages, db_replace_memory_version,
    db_record_extraction_failures, db_resolve_review, db_store_memory, db_update_memory_embedding,
    db_users_with_pending_messages,
)
from .embedding import embedding_model_name, safe_embedding, tokenize_chinese, tokenization_version
from backend.temporal import local_instant

SELF_ALIASES = {"我", "自己", "本人", "我自己", "使用者", "user"}
STORE_MODALITIES = {"已確定", "意向"}
REVIEW_MODALITIES = {"不確定", "待確認"}

BATCH_MAX_CHARS = 1500       # 單次送進擷取模型的文字上限
MIN_MESSAGE_CHARS = 4        # 少於這個字數的訊息直接略過
TRIGGER_PENDING = 8          # 累積幾則未處理訊息就觸發
TRIGGER_IDLE_MINUTES = 10    # 最後一則訊息閒置幾分鐘就觸發

_GREETING = re.compile(
    r"^(你好|哈囉|嗨|hi|hello|hey|早安|午安|晚安|謝謝|感謝|好的?|嗯+|ok|okay|掰掰|再見|哈+|xd)[!！。.~～\s]*$",
    re.IGNORECASE,
)

RESOLVE_ACTIONS = {
    "uncertain": {"accept": "accepted", "reject": "rejected"},
    # replace＝狀態改變（舊版轉為歷史，過去的內容不變）；correct＝理解錯誤（舊版作廢，新版沿用原日期）
    "update_suspect": {"replace": "replaced", "correct": "corrected",
                       "keep_both": "kept_both", "reject": "rejected"},
}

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


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def normalize_subject(subject: str) -> str:
    subject = (subject or "").strip()
    return "使用者" if subject.lower() in SELF_ALIASES else subject


def resolve_valid_from(time_expression: str | None, sent_at: str) -> str:
    """把使用者說的時間換算成日期（Asia/Taipei）。

    支援常見相對日、相對星期及 ISO／中文日期。找不到明確日期時沿用發言當天。
    """
    base = local_instant(sent_at).date()
    expr = (time_expression or "").strip()
    if not expr:
        return base.isoformat()
    for words, delta in ((("大前天",), -3), (("前天",), -2), (("昨天", "昨日", "昨晚"), -1),
                         (("今天", "今日", "今晚", "今早", "今天早上"), 0),
                         (("明天", "明日", "明晚", "明早"), 1), (("大後天",), 3), (("後天",), 2)):
        if any(w in expr for w in words):
            return (base + timedelta(days=delta)).isoformat()
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", expr)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return base.isoformat()
    m = re.search(r"(\d{1,2})月(\d{1,2})[日號]?", expr)
    if m:
        try:
            return date(base.year, int(m[1]), int(m[2])).isoformat()
        except ValueError:
            return base.isoformat()
    m = re.search(r"(上|本|這|下|下下)(?:週|周|星期|禮拜)([一二三四五六日天])", expr)
    if m:
        weeks = {"上": -1, "本": 0, "這": 0, "下": 1, "下下": 2}[m[1]]
        weekday = "一二三四五六日".index(m[2].replace("天", "日"))
        return (base + timedelta(days=weeks * 7 + weekday - base.weekday())).isoformat()
    return base.isoformat()


def should_extract(text: str) -> bool:
    t = (text or "").strip()
    return len(t) >= MIN_MESSAGE_CHARS and not _GREETING.match(t)


def fact_to_candidate(fact: Any, message: dict) -> dict | None:
    """把擷取到的一筆資訊轉成可寫入 memories 的候選資料；必要欄位為空則回傳 None。"""
    subject = normalize_subject(_get(fact, "subject", ""))
    relation = (_get(fact, "relation", "") or "").strip()
    value = (_get(fact, "value", "") or "").strip()
    if not subject or not relation or not value:
        return None
    time_expression = _get(fact, "time_expression")
    scope = _get(fact, "temporal_scope", "未知") or "未知"
    topic_id = _get(fact, "fact_type", "其他") or "其他"
    quote = _get(fact, "source_quote", "")
    if topic_id == "偏好" and scope == "未知" and re.search(r"平常|平時|一向|一直|習慣|通常", quote):
        scope = "長期性"
    valid_from = resolve_valid_from(time_expression, message["sent_at"])
    if scope == "單次事件":
        valid_from = min(valid_from, resolve_valid_from(None, message["sent_at"]))
    return {
        "topic_id": topic_id,
        "subject_id": subject,
        "event_id": (_get(fact, "event") or "").strip() or (
            "EVENT_" + message["id"] if scope in {"單次事件", "週期性"} or re.search("活動|地點|學習頻率", relation) else "GENERAL"),
        "relation": relation,
        "value": value,
        "modality": _get(fact, "modality", "已確定"),
        "temporal_scope": scope,
        "valid_from": valid_from,
        "time_expression": time_expression,
        "message_id": message["id"],
        "quote": quote,
        "effective_observed_at": message["sent_at"],
        "event_date": resolve_valid_from(time_expression, message["sent_at"]) if scope == "單次事件" and time_expression else None,
    }


def needs_record(text):
    """空模型結果不是省略證據；只略過明確的交談控制與一般知識問題。"""
    return should_extract(text) and not re.fullmatch(
        r"(?:今天就先聊到這裡|先這樣就好|謝謝你的回答|請問什麼是[^。！？?]+[？?]?)", text.strip())


def _literal_mismatch(cand, message_text):
    quote, value = cand["quote"], cand["value"]
    timing = cand.get("time_expression") or ""
    target = re.split(r"改期到|改到|改成|延到|提前到",quote,maxsplit=1)
    if len(target)==2 and re.search("日期|時間",cand["relation"]) and value not in target[1]:
        return True
    numbers = lambda s: set(re.findall(r"\d+(?:\.\d+)?", s))
    if not numbers(value) <= numbers(quote) or not numbers(timing) <= numbers(message_text):
        return True
    units = lambda s: set(re.findall(r"\d+(?:年|月|日|號|點|分|元|次|個)", re.sub(r"\s+", "", s)))
    if not units(value) <= units(quote) or not units(timing) <= units(message_text):
        return True
    chinese_amounts = lambda s: set(re.findall(r"[零〇一二兩三四五六七八九十百千萬]+(?:年|月|日|點|元|次|個)",s))
    if not chinese_amounts(value) <= chinese_amounts(quote) or not chinese_amounts(timing) <= chinese_amounts(message_text):
        return True
    negative = r"不喜歡|不愛|不想|不再|沒有|並非|不是|取消|討厭"
    clauses = [s for s in re.split(r"[，,。；;！!？?]", quote) if value in s]
    if clauses and all(bool(re.search(negative,s)) != bool(re.search(negative,cand["relation"]+value)) for s in clauses):
        return True
    if re.search("價格|票價|地點|日期|頻率|時間|關係",cand["relation"]) and value not in quote:
        if not (value == "尚未確定" and _UNKNOWN.search(quote)):
            return True
    return False


def locate_fact_source(fact: Any, messages: Iterable[dict]) -> dict | None:
    quote = _get(fact, "source_quote", "") or ""
    source_id = _get(fact, "source_message_id")
    matches = [message for message in messages
               if quote.strip() and quote in message["text"] and (not source_id or message["id"] == source_id)]
    return matches[0] if len(matches) == 1 else None


def _obvious_source_conflict(candidate):
    """逐字定位之後，拒絕可用明確字面線索辨認的人物或偏好錯置。"""
    quote = candidate["quote"]
    subject = candidate["subject_id"]
    relation = candidate["relation"]
    # 類型可藏在 relation 或 value。只找到人物名字不能證明其關係。
    for label in ("朋友", "好友", "死黨", "閨蜜", "知己", "老友", "同學", "同事", "伴侶", "情侶", "親戚", "家人", "室友"):
        if label in relation + candidate["value"] and label not in quote:
            return True
    if subject == "使用者" and re.match(r"^(她|他)(?:有|剛|這次)?(?:點|喝|選|想|喜歡)", quote):
        return True
    if subject != "使用者" and subject not in quote and re.match(r"^我(?:有|剛|還是|平常)?(?:點|喝|選|喜歡)", quote):
        return True
    if (candidate["topic_id"] == "偏好" or re.search("喜歡|偏好|習慣", relation)) and re.search(
        "今天|這次|剛剛|(?:點|喝|買)了|適合", quote
    ) and not re.search("平常|平時|習慣|偏好|喜歡|每次|一向|通常|不愛|討厭", quote):
        return True
    return False


_PRICE_FIELD = re.compile("價格|票價|費用")
_UNKNOWN = re.compile("不確定|未確定|還沒確定|尚未決定|未定|不清楚")


def _normalize_relationship_duration(candidate, message):
    quote = candidate["quote"]
    source_end = message["text"].index(quote) + len(quote)
    compound = re.fullmatch(r"([^，。；、和與及跟]{1,12})[與和跟及、]([^，。；、和與及跟]{1,12})", candidate["subject_id"])
    if compound:
        left, right = compound[1].strip(), compound[2].strip()
        other = right if left.lower() in SELF_ALIASES else left if right.lower() in SELF_ALIASES else None
        if other:
            if (other in message["text"][:source_end]
                    and (candidate["topic_id"] in {"人物", "人物關係"}
                         or re.search(r"關係|認識|互動|相處|同行", candidate["relation"]))):
                candidate["subject_id"] = other
                if re.search(r"互動|相處", candidate["relation"]):
                    candidate["topic_id"] = "人物關係"
            elif candidate["topic_id"] in {"事件", "日期", "地點"} or candidate["event_id"] != "GENERAL":
                candidate["subject_id"] = "使用者"
    if (re.search(r"認識", quote + candidate["relation"] + str(candidate.get("event_id", "")))
            and re.search(r"[\d零一二兩三四五六七八九十幾]+(?:個?月|年|天|週|禮拜)", candidate["value"])):
        if candidate["subject_id"] == "使用者" and re.match(r"(?:我們)?(?:已經)?認識", quote):
            prefix = message["text"].split(quote, 1)[0]
            last_clause = re.split(r"[，。；]", prefix.rstrip("，。；"))[-1].strip()
            person = (
                re.fullmatch(r"([^，。；、和與及跟]{1,12})是我(?:的)?[^，。；]+", last_clause)
                or re.fullmatch(r"我(?:和|跟|與)([^，。；、和與及跟]{1,12})是[^，。；]+", last_clause)
                or re.search(r"認識([^，。；、和與及跟\d零一二兩三四五六七八九十幾]{1,12})[\d零一二兩三四五六七八九十幾]+", quote)
            )
            if person:
                candidate["subject_id"] = person[1]
        if candidate["subject_id"] != "使用者":
            candidate.update(relation="認識時間", event_id="GENERAL",
                             topic_id="人物關係", temporal_scope="長期性")
    if (candidate["subject_id"] == "使用者" and candidate["event_id"] == "GENERAL"
            and candidate["relation"] in {"關係", "人物關係", "與使用者的關係"}):
        rel_match = re.fullmatch(r"([^，。；、和與及跟]{1,12})是(?:使用者|我)的?(.+)", candidate["value"])
        if rel_match and rel_match[1] in quote and rel_match[2] in quote:
            candidate["subject_id"] = rel_match[1].strip()
            candidate["value"] = rel_match[2].strip()
    if (candidate["subject_id"] != "使用者" and candidate["event_id"] == "GENERAL"
            and candidate["relation"] in {"關係", "人物關係", "與使用者的關係", "人物身份", "人物身分", "身份", "身分"}):
        val = re.sub(r"^(?:使用者的|我的)", "", candidate["value"]).strip()
        if val and (candidate["value"] != val or "是我" in quote
                    or re.search(r"同學|同事|朋友|家人|親戚|伴侶|室友|學[長姊姐弟妹]|老師", val)):
            specific = re.search(r"((?:大學|高中|國中|國小|研究所|同班|前)" + re.escape(val) + r")", quote)
            candidate["value"] = specific[1] if specific else val
            candidate["topic_id"] = "人物關係"
            candidate["relation"] = "與使用者的關係"
            if candidate["temporal_scope"] == "未知":
                candidate["temporal_scope"] = "長期性"


def validate_fact(fact, messages, *, event_id=None):
    """安全診斷僅含類別；原文、候選值與金鑰不進入執行紀錄。"""
    source_id = _get(fact, "source_message_id")
    ids = {m["id"] for m in messages}
    if source_id and source_id not in ids:
        return None, "message_id"
    message = locate_fact_source(fact, messages)
    if not message:
        quote = _get(fact, "source_quote", "")
        return None, "message_id" if source_id and quote and any(quote in m["text"] for m in messages) else "quote"
    cand = fact_to_candidate(fact, message)
    if not cand:
        return None, "field"
    if (_PRICE_FIELD.search(cand["relation"])
            and (cand["modality"] in REVIEW_MODALITIES or _UNKNOWN.search(cand["value"]))
            and _UNKNOWN.search(cand["quote"]) and re.search(r"價格|票價|費用|多少錢", cand["quote"])):
        # 正規化整句「多少錢尚未確定」的值，只有證據確認未知時才適用。
        if _UNKNOWN.search(cand["value"]) and not re.search(r"\d|[一二兩三四五六七八九十百千萬]+元", cand["value"]):
            cand["value"] = "尚未確定"
            cand["modality"] = "待確認"
            if cand["relation"].endswith("確認") and len(cand["relation"]) > 2:
                cand["relation"] = cand["relation"][:-2]
            if cand["topic_id"] == "日期":
                cand["topic_id"] = "其他"
            label = _get(fact, "event")
            if not event_id and (label and label not in message["text"]
                                 or not label and cand["relation"] not in cand["quote"]):
                return None, "attribution"
            if event_id and label and cand["subject_id"] not in message["text"]:
                suffix = cand["subject_id"].removeprefix(label)
                if cand["subject_id"].startswith(label) and (not suffix or suffix in cand["quote"]):
                    cand["subject_id"] = "使用者"
    _normalize_relationship_duration(cand, message)
    # 單次餐飲或物品選擇被標成偏好時，若已綁定事件或屬單次／暫時範圍且無習慣詞，正規化為單次事件選擇。
    if ((cand["topic_id"] == "偏好" or cand["relation"].endswith("偏好"))
            and re.search(r"(?:點|喝|吃|選|買)了|還是(?:喝|點|吃|選)", cand["quote"])
            and not re.search(r"平常|平時|習慣|偏好|喜歡|每次|一向|通常|不愛|討厭", cand["quote"])
            and (cand["temporal_scope"] in {"單次事件", "暫時性"} or _get(fact, "event") or "選擇" in cand["relation"])):
        cand["topic_id"] = "事件"
        cand["temporal_scope"] = "單次事件"
        if cand["relation"].endswith("偏好"):
            cand["relation"] = cand["relation"][:-2] + "選擇"
        if cand["time_expression"]:
            cand["event_date"] = resolve_valid_from(cand["time_expression"], message["sent_at"])
            cand["valid_from"] = min(cand["valid_from"], resolve_valid_from(None, message["sent_at"]))
    # 特定場所環境評價（如安靜、適合做某事）不是個人情緒狀態，正規化為單次場所評價。
    if ((cand["topic_id"] == "情緒" or cand["relation"] in {"情緒狀態", "感受", "情緒"})
            and re.search(r"咖啡廳|餐廳|店|展場|圖書館|環境|場地|空間|那家|這家", message["text"])
            and re.search(r"適合|安靜|環境|空間|寬敞|吵", cand["value"] + cand["quote"])
            and not re.search(r"開心|高興|快樂|難過|傷心|生氣|焦慮|緊張|累|疲倦|壓力|煩|無聊|興奮|期待|失望|沮喪", cand["value"])):
        cand["topic_id"] = "地點"
        cand["relation"] = "場所評價"
        cand["temporal_scope"] = "單次事件"
        if cand["event_id"] == "GENERAL":
            cand["event_id"] = "EVENT_" + message["id"]
    if _obvious_source_conflict(cand):
        return None, "attribution"
    # 引文仍須逐字定位；時間等輔助欄位可由同一則完整訊息支持。
    source_end = message["text"].index(cand["quote"]) + len(cand["quote"])
    if cand["subject_id"] != "使用者" and cand["subject_id"] not in message["text"][:source_end]:
        return None, "attribution"
    if _literal_mismatch(cand, message["text"]):
        return None, "field"
    if ("頻率" in cand["relation"] and not re.search(r"每|一週|一周|一次|次/|週期", cand["value"])) or (
        re.search("價格|票價|費用", cand["relation"]) and re.search("多少|幾元|多少錢", cand["value"])):
        return None, "field"
    if event_id:
        cand["event_id"] = event_id
    elif cand["event_date"] and not cand["event_id"].startswith("EVENT_"):
        cand["event_id"] += "@" + cand["event_date"]
    return cand, None


def _prior_event_id(fact, prior_ids, memories):
    """只連到同一對話較早的唯一、已驗證行程；同名歧義保留未解。"""
    label = _get(fact, "event")
    prior_set = set(prior_ids)
    related = set()
    if label and len(label) >= 2:
        for memory in memories:
            if memory["status"] != "current" or memory["event_id"] == "GENERAL":
                continue
            base = memory["event_id"].split("@")[0]
            name_match = (
                base == label
                or label in memory["value"]
                or (not base.startswith("EVENT_") and len(base) >= 2 and (base in label or label in base))
            )
            if name_match and any(
                s["message_id"] in prior_set
                and (label in s["quote"] or label in (s.get("message_text") or "")
                     or (not base.startswith("EVENT_") and len(base) >= 2 and base in s["quote"]))
                for s in memory["sources"]
            ):
                related.add(memory["event_id"])
    if len(related) == 1:
        return next(iter(related))
    if (not related and isinstance(prior_ids, (list, tuple)) and prior_ids
            and (label and re.search(r"門票|票價|價格|報名費|費用", label)
                 or not label and _PRICE_FIELD.search(_get(fact, "relation") or "")
                 and _UNKNOWN.search(_get(fact, "source_quote") or ""))
            and re.search(r"門票|票價|價格|報名費|費用|多少錢|再查|待查",
                          (_get(fact, "relation") or "") + (_get(fact, "value") or "") + (_get(fact, "source_quote") or ""))):
        last_id = prior_ids[-1]
        last_events = {
            memory["event_id"] for memory in memories
            if memory["status"] == "current" and memory["event_id"] != "GENERAL"
            and any(s["message_id"] == last_id for s in memory["sources"])
        }
        if len(last_events) == 1:
            return next(iter(last_events))
    return None


_LIST_CONNECTOR = r"(?:、|和|與|及|以及|還有)"


def _uncovered_clauses(message, accepted):
    """保守核對完整子句。共同詞元只提供相關性，無法證明涵蓋。"""
    separator = r"[，,。；;！？!?\n]"
    for clause in re.split(separator, message["text"]):
        clause = _norm(clause)
        if len(clause) < MIN_MESSAGE_CHARS or not needs_record(clause):
            continue
        predicate = re.sub(r"^(?:我|使用者)", "", clause)
        anchored = []
        for fact in accepted:
            quote = _norm(fact["quote"])
            value = _norm(fact["value"])
            if clause not in quote:
                continue
            relation = _norm(fact["relation"])
            anchored.append((relation, value))
            if clause in re.split(separator, value) or predicate in {value, relation + value}:
                break
        else:
            # 明列的喜惡可以由數筆記憶共同支持，但每個並列值都須存在。
            preference = re.fullmatch(r"(不喜歡|喜歡)(.+)", predicate)
            parts = re.split(_LIST_CONNECTOR, preference[2]) if preference else []
            if len(parts) < 2 or not all(part and (preference[1], part) in anchored for part in parts):
                yield clause

def make_search_record(memory: dict) -> dict:
    search_text = build_search_text(memory)
    vector, model_name = safe_embedding(search_text)
    return {
        "search_text": search_text,
        "text_hash": compute_text_hash(search_text),
        "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
        "vector_json": json.dumps(vector),
        "embedding_model": model_name,
        "dimension": len(vector),
        "prep_version": tokenization_version(),
    }


def _new_memory(cand: dict, modality: str | None = None) -> dict:
    return {
        "id": "MEM_" + uuid.uuid4().hex[:16].upper(),
        "logical_id": "LOG_" + uuid.uuid4().hex[:16].upper(),
        "topic_id": cand["topic_id"], "subject_id": cand["subject_id"],
        "event_id": cand["event_id"], "relation": cand["relation"], "value": cand["value"],
        "modality": modality or cand["modality"],
        "temporal_scope": cand["temporal_scope"],
        "valid_from": cand["valid_from"],
        "effective_observed_at": cand.get("effective_observed_at"),
        "recurrence": recurrence_rule(cand.get("time_expression"), cand["valid_from"]) if cand["temporal_scope"] == "週期性" else None,
        "recorded_at": _now().isoformat(),
    }


def recurrence_rule(expression: str | None, start: str) -> dict | None:
    expression = expression or ""
    week = re.search(r"每(?:個)?(週|周|星期|禮拜)([一二三四五六日天])", expression)
    if week:
        day = "一二三四五六日".index(week[2].replace("天", "日"))
        weekdays = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
        return {"frequency": "WEEKLY", "weekdays": [weekdays[day]], "start_date": start}
    month = re.search(r"每月(\d{1,2})[日號]", expression)
    if month and 1 <= int(month[1]) <= 31:
        return {"frequency": "MONTHLY", "day_of_month": int(month[1]), "start_date": start}
    return None


def _sources(cand: dict) -> list[dict]:
    return [{"message_id": cand["message_id"], "quote": cand["quote"]}]


def _has_open_review(db_path: str, user_id: str, kind: str, cand: dict) -> bool:
    key = (cand["subject_id"], cand["event_id"], cand["relation"], _norm(cand["value"]))
    for r in db_list_reviews(db_path, user_id, "open"):
        if r["kind"] != kind:
            continue
        c = json.loads(r["candidate_json"])
        if (c["subject_id"], c["event_id"], c["relation"], _norm(c["value"])) == key:
            return True
    return False


def _add_review(db_path: str, user_id: str, kind: str, cand: dict, question: str,
                existing_memory_id: str | None = None) -> bool:
    if _has_open_review(db_path, user_id, kind, cand):
        return False
    db_insert_review(db_path, user_id, {
        "id": "REV_" + uuid.uuid4().hex[:16].upper(), "kind": kind, "question": question,
        "candidate_json": json.dumps(cand, ensure_ascii=False),
        "existing_memory_id": existing_memory_id, "source_message_id": cand["message_id"],
        "quote": cand["quote"], "created_at": _now().isoformat(),
    })
    return True


def merge_candidate(db_path: str, user_id: str, cand: dict) -> str:
    """保守合併一筆候選資料，回傳結果：stored／duplicate／review_uncertain／review_update／review_skipped。"""
    cand = dict(cand)
    cand["relation"] = cand["relation"].replace("飮", "飲")
    if cand["topic_id"] == "偏好" and cand["temporal_scope"] == "長期性":
        preference = re.fullmatch(r"(?:使用者|我)?(?:平常|平時|一向|通常)?(?:比較)?(不喜歡|喜歡)(?:喝|吃)?(.+)", cand["value"])
        if preference:
            cand.update(relation=preference[1], value=preference[2])
    if (cand["relation"] in {"同行人物", "同行者", "參與者"}
            and cand["subject_id"] != "使用者"
            and cand["value"] in {"同行", "同行者", "一起去", "共同參與", "參與者"}):
        cand.update(topic_id="事件", relation="同行人物", value="同行者")
    explicit_uncertainty = _UNKNOWN.search(cand["quote"]) or re.search("待查|再查|可能", cand["quote"])
    if cand["modality"] in REVIEW_MODALITIES and not explicit_uncertainty:
        question = (f"你提到「{cand['quote']}」，我理解成「{cand['subject_id']}"
                    f"{cand['relation']}：{cand['value']}」。這樣正確嗎？")
        return "review_uncertain" if _add_review(db_path, user_id, "uncertain", cand, question) \
            else "review_skipped"

    existing = db_find_current_memories(
        db_path, user_id, cand["subject_id"], cand["event_id"], cand["relation"])
    same = [m for m in existing if _norm(m["value"]) == _norm(cand["value"])
            and m["modality"] == cand["modality"]]
    if same:
        db_add_memory_source(db_path, user_id, same[0]["id"], cand["message_id"], cand["quote"])
        return "duplicate"
    if cand["value"] == "尚未確定" and _PRICE_FIELD.search(cand["relation"]):
        # 同事件同引文的泛稱與具名欄位可以去重，兩個不同的具名費用仍分開。
        for memory in db_list_memories(db_path, user_id):
            relation = memory["relation"]
            short, long = sorted((relation, cand["relation"]), key=len)
            if (memory["status"] == "current" and memory["event_id"] == cand["event_id"]
                    and memory["subject_id"] == cand["subject_id"] and memory["value"] == cand["value"]
                    and memory["modality"] == cand["modality"] and _PRICE_FIELD.fullmatch(short)
                    and short != long and long.endswith(short)
                    and any(s["message_id"] == cand["message_id"] and s["quote"] == cand["quote"]
                            for s in memory["sources"])):
                return "duplicate"
    additive = False
    if cand["topic_id"] in {"偏好", "物品"} and not re.search("改|不再|其實|不是", cand["quote"]):
        quote = _norm(cand["quote"])
        new_value = re.escape(_norm(cand["value"]))
        additive = bool(re.search("也|另外|還喜歡|還有", quote))
        for memory in existing:
            if additive:
                break
            if memory["modality"] == cand["modality"]:
                old_value = re.escape(_norm(memory["value"]))
                additive = bool(re.search(f"{old_value}{_LIST_CONNECTOR}{new_value}|"
                                          f"{new_value}{_LIST_CONNECTOR}{old_value}", quote))
    if existing and not additive:
        old = existing[-1]
        question = (f"之前記錄的是「{cand['subject_id']}{cand['relation']}：{old['value']}」，"
                    f"你現在說「{cand['quote']}」（{cand['value']}）。要更新成新的嗎？")
        return "review_update" if _add_review(
            db_path, user_id, "update_suspect", cand, question, old["id"]) else "review_skipped"

    memory = _new_memory(cand)
    db_store_memory(db_path, user_id, memory, make_search_record(memory), _sources(cand))
    return "stored"


def _default_extractor() -> Callable[[str], Any]:
    try:
        from .extraction import extract_facts
    except ImportError as exc:
        raise PipelineUnavailable("尚未安裝 pydantic／groq，請先執行 pip install -r requirements.txt。") from exc
    return lambda text: extract_facts(text, validate_quotes=False)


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
                         retry: bool = False, message_ids=None) -> dict:
    """處理待擷取訊息，保留部分成功並記錄未完成項目。

    同一使用者同時只會有一個批次在跑（背景掃描與手動、日記讀取可能同時觸發）。
    """
    if extractor is mock_extractor:
        return {"processed": 0, "stored": 0, "error": None, "mock": True}
    key = (str(db_path), user_id)
    with _lock_for(key):
        _last_runs[key] = {"state": "running"}
        try:
            result = _run_extraction_batch(db_path, user_id, extractor, retry=retry, message_ids=message_ids)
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


def _run_extraction_batch(db_path: str, user_id: str,
                          extractor: Callable[[str], Any] | None, *, retry=False, message_ids=None) -> dict:
    summary = {"pending": 0, "skipped": 0, "processed": 0, "facts": 0, "stored": 0,
               "duplicates": 0, "reviews": 0, "discarded": 0, "incomplete": 0, "error": None,
               "rejections": {"quote": 0, "message_id": 0, "field": 0, "attribution": 0, "empty": 0},
               "coverage_unverified": 0,
               "recovery_calls": 0, "model_calls": 0}
    pending = db_pending_user_messages(db_path, user_id, message_ids=message_ids)
    parked = db_pending_user_messages(db_path, user_id, min_attempts=3, max_attempts=2147483647,
                                      message_ids=message_ids)
    if retry:
        pending.extend(parked[:200])
    elif parked:
        summary.update(incomplete=len(parked), error="部分訊息等待手動重新擷取。")
    summary["pending"] = len(pending)
    if not pending:
        return summary

    now_iso = _now().isoformat()
    # 更正流程（U_CORR_）自動寫入的訊息是系統產生的，不當作使用者新說的話擷取。
    def wanted(m: dict) -> bool:
        return not m["id"].startswith("U_CORR_") and needs_record(m["text"])

    todo = [m for m in pending if wanted(m)]
    skipped = [m for m in pending if not wanted(m)]
    if skipped:
        db_mark_messages_extracted(db_path, user_id, [(m["id"], "skipped", 0) for m in skipped], now_iso)
        summary["skipped"] = len(skipped)
    if not todo:
        return summary

    extract = extractor or _default_extractor()
    work = [(chunk, False) for chunk in _chunks([m for m in todo if not m.get("attempts")])]
    work.extend(([m], True) for m in todo if m.get("attempts"))
    for chunk, recovery in work:
        if summary["model_calls"] >= 6 or recovery and summary["recovery_calls"] >= 2:
            summary["incomplete"] += len(chunk)
            summary["error"] = "本輪擷取已達呼叫上限，其餘訊息仍待處理。"
            continue
        try:
            context = db_extraction_context(db_path, user_id, chunk[0])
            inputs = "\n".join(f"【待擷取 {m['id']}｜{m['sent_at']}】\n{m['text']}" for m in chunk)
            selected_extractor = getattr(extract, "recover", extract) if recovery else extract
            summary["model_calls"] += 1
            summary["recovery_calls"] += int(recovery)
            result = selected_extractor("【上下文】\n" + "\n".join(context) + "\n" + inputs)
            facts = _get(result, "facts")
            if not isinstance(facts, list):
                raise ValueError("invalid extraction")
        except Exception as exc:
            summary["error"] = str(exc) if hasattr(exc, "status") else "資訊擷取失敗。"
            summary["incomplete"] += len(chunk)
            db_record_extraction_failures(db_path, user_id, [m["id"] for m in chunk])
            continue
        found: dict[str, int] = {m["id"]: 0 for m in chunk}
        unresolved = set(found) if not facts else set()
        if not facts:
            summary["rejections"]["empty"] += len(chunk)
        for source_id in getattr(result, "_invalid_source_ids", ()):
            summary["discarded"] += 1
            summary["rejections"]["field"] += 1
            unresolved.update([source_id] if source_id in found else found)
        order = {m["id"]: index for index, m in enumerate(chunk)}
        tracked = getattr(result, "_check_coverage", False)
        accepted = {mid: [] for mid in found}
        if tracked and recovery:
            for memory in db_list_memories(db_path, user_id):
                for source in memory["sources"]:
                    if source["message_id"] in accepted and memory["status"] == "current":
                        accepted[source["message_id"]].append(dict(memory, quote=source["quote"]))
        for fact in sorted(facts, key=lambda row: order.get(_get(row, "source_message_id"), len(order))):
            summary["facts"] += 1
            event_id = None
            source = locate_fact_source(fact, chunk)
            label = _get(fact, "event")
            time_expr = _get(fact, "time_expression") or ""
            if (source and (label and label not in _get(fact, "source_quote")
                            or not label and _PRICE_FIELD.search(_get(fact, "relation") or "")
                            and _UNKNOWN.search(_get(fact, "source_quote") or ""))
                    and (not re.search(r"今天|今日|昨天|明天|後天|前天|\d|週|周|星期|禮拜", time_expr)
                         or _get(fact, "temporal_scope") == "暫時性")):
                prior = db_extraction_context(db_path, user_id, source, with_ids=True)
                prior_list = [row["id"] for row in prior]
                for earlier in chunk[:order.get(source["id"], 0)]:
                    if earlier["id"] not in prior_list:
                        prior_list.append(earlier["id"])
                event_id = _prior_event_id(fact, prior_list,
                                           db_list_memories(db_path, user_id))
            cand, reason = validate_fact(fact, chunk, event_id=event_id)
            if reason:
                summary["discarded"] += 1
                summary["rejections"][reason] += 1
                source_id = _get(fact, "source_message_id")
                unresolved.update([source_id] if source_id in found else found)
                continue
            # 日期未重述的補充只接上唯一、同名的既有事件；不猜測同名多事件。
            if cand["event_id"] != "GENERAL" and not cand["event_date"]:
                related = {m["event_id"] for m in db_list_memories(db_path, user_id)
                           if m["event_id"].startswith(cand["event_id"] + "@") and m["status"] == "current"}
                if len(related) == 1:
                    cand["event_id"] = related.pop()
            found[cand["message_id"]] += 1
            if re.search("改期|改到|改成|延到|延期|提前", cand["quote"]) and cand["event_date"]:
                base = cand["event_id"].split("@")[0]
                matches = [m for m in db_list_memories(db_path,user_id) if m["status"] == "current"
                           and m["subject_id"] == cand["subject_id"] and m["relation"] == cand["relation"]
                           and m["event_id"].split("@")[0] == base]
                if len(matches) != 1:
                    unresolved.add(cand["message_id"])
                    summary["rejections"]["field"] += 1
                    continue
                cand["event_id"] = matches[0]["event_id"]
                # 改期是今天得知的新狀態；活動日期留在 value，不當作狀態生效日。
                cand["valid_from"] = local_instant(cand["effective_observed_at"]).isoformat()
            outcome = merge_candidate(db_path, user_id, cand)
            if outcome == "stored":
                summary["stored"] += 1
            elif outcome == "duplicate":
                summary["duplicates"] += 1
            elif outcome.startswith("review_") and outcome != "review_skipped":
                summary["reviews"] += 1
            if outcome in {"stored", "duplicate"}:
                accepted[cand["message_id"]].append(cand)
        # 批次有結果不等於每則都有結果；零項訊息沿用既有限次重試。
        missing = {mid for mid, count in found.items() if not count and mid not in unresolved}
        summary["rejections"]["empty"] += len(missing)
        unresolved.update(missing)
        hard_unresolved = set(unresolved)
        if tracked:
            gaps = {m["id"] for m in chunk if m["id"] not in unresolved
                    and any(_uncovered_clauses(m, accepted[m["id"]]))}
            summary["coverage_unverified"] += len(gaps)
            unresolved.update(gaps)
        # !!!
        db_mark_messages_extracted(db_path, user_id,
            [(mid, "done", count) for mid, count in found.items() if mid not in unresolved], _now().isoformat())
        recoverable = []
        if not recovery and hasattr(extract, "recover"):
            priority = ([m for m in chunk if m["id"] in hard_unresolved]
                        + [m for m in chunk if m["id"] in unresolved - hard_unresolved])
            recoverable = priority[:max(0, 2-summary["recovery_calls"])]
            work.extend(([m], True) for m in recoverable)
        deferred = unresolved - {m["id"] for m in recoverable}
        db_record_extraction_failures(db_path, user_id, sorted(deferred))
        summary["processed"] += len(chunk) - len(unresolved)
        if deferred:
            summary["incomplete"] += len(deferred)
            summary["error"] = ("部分訊息的擷取涵蓋仍待確認，合法項目已保存。" if summary["coverage_unverified"]
                                else "部分擷取項目的原文、訊息 ID 或欄位無法核對，合法項目已保存。")
    return summary


def due_reason(pending: int, last_sent_at: str, now: datetime) -> str | None:
    if pending >= TRIGGER_PENDING:
        return "count"
    last = local_instant(last_sent_at)
    if pending > 0 and now - last >= timedelta(minutes=TRIGGER_IDLE_MINUTES):
        return "idle"
    return None


def process_due_users(db_path: str, *, now: datetime | None = None,
                      extractor: Callable[[str], Any] | None = None) -> list[dict]:
    """掃描所有使用者，對達到觸發條件者執行批次擷取（供背景執行緒定期呼叫）。"""
    now = now or _now()
    results = []
    for row in db_users_with_pending_messages(db_path):
        reason = due_reason(row["pending"], row["last_sent_at"], now)
        if reason:
            results.append({"user_id": row["user_id"], "reason": reason,
                            "summary": run_extraction_batch(db_path, row["user_id"], extractor=extractor)})
    return results


def list_open_reviews(db_path: str, user_id: str) -> list[dict]:
    out = []
    for r in db_list_reviews(db_path, user_id, "open"):
        if r["kind"] == "conflict":
            continue  # new reviews handled by MemoryService, not legacy chat
        item = {k: r[k] for k in ("id", "kind", "question", "quote", "existing_memory_id",
                                  "source_message_id", "created_at")}
        item["candidate"] = json.loads(r["candidate_json"])
        item["actions"] = sorted(RESOLVE_ACTIONS[r["kind"]])
        if r["existing_memory_id"]:
            old = db_get_memory(db_path, user_id, r["existing_memory_id"])
            item["existing"] = {k: old[k] for k in ("subject_id", "relation", "value", "valid_from")} if old else None
        out.append(item)
    return out


def resolve_review(db_path: str, user_id: str, review_id: str, action: str) -> dict:
    """使用者回覆待確認項目。先寫入結果，成功後才把項目標為已處理。"""
    review = db_get_review(db_path, user_id, review_id)
    if not review or review["status"] != "open":
        raise ValueError("找不到待確認項目，或它已經處理過了。")
    if review["kind"] == "conflict":
        raise ValueError("請使用 MemoryService 解決此衝突。")
    allowed = RESOLVE_ACTIONS[review["kind"]]
    if action not in allowed:
        raise ValueError(f"這個項目只能選擇：{'、'.join(sorted(allowed))}。")
    cand = json.loads(review["candidate_json"])
    result: dict[str, Any] = {"status": "ok", "action": action}
    resolution = (review_id, allowed[action], _now().isoformat())

    if action == "accept":  # 使用者確認原本不確定的內容 → 視為已確定
        memory = _new_memory(cand, modality="已確定")
        db_store_memory(db_path, user_id, memory, make_search_record(memory), _sources(cand),
                        review_resolution=resolution)
        result["memory_id"] = memory["id"]
    elif action == "keep_both":
        memory = _new_memory(cand)
        db_store_memory(db_path, user_id, memory, make_search_record(memory), _sources(cand),
                        review_resolution=resolution)
        result["memory_id"] = memory["id"]
    elif action in ("replace", "correct"):
        memory = _new_memory(cand)
        db_replace_memory_version(
            db_path, user_id, review["existing_memory_id"], memory, make_search_record(memory),
            _sources(cand), mode="correct" if action == "correct" else "successor",
            review_resolution=resolution)
        result["memory_id"] = memory["id"]
    else:
        db_resolve_review(db_path, user_id, *resolution)
    return result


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
