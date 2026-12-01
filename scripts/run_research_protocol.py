"""Proposal-aligned research runner. This entry point never uses a saved correction plan."""
import argparse
from functools import wraps
from contextlib import closing, contextmanager, ExitStack
from unittest.mock import patch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
USER = "study"
PILOT_IDS = ("DEV_01", "DEV_05", "DEV_09")
METHODS = ("B", "C", "D")
CATEGORIES = ("misunderstanding", "state_change", "keep_or_reword")
# Groq OpenAI-compatible chat model. Override with GROQ_MODEL when needed.
MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
# Local Ollama embedding model (must already be pulled locally).
EMBEDDING = os.environ.get("OLLAMA_EMBEDDING_MODEL", "bge-m3")
EMBEDDING_PROVIDER = "ollama"
TEMPERATURE = 0.25
PROTOCOL_REVISION = "v2-common-evidence-note-scope"

DELAY = [
    ("這個符號 ∆ 怎麼念？", "常念作 delta。"),
    ("一公斤等於多少公克？", "一公斤等於一千公克。"),
    ("「望」字可以怎麼造詞？", "例如展望、眺望。"),
    ("素數的例子有哪些？", "例如 2、3、5、7。"),
    ("光年是距離還是時間？", "光年是距離單位。"),
]

COMMON = """你負責修正繁體中文的對話記憶與相關筆記。依使用者更正、原話、既有記憶和完整段落，同步修改所有需要更新的可見句子，保留獨立事實與正確歷史。
輸出一個 JSON 物件。欄位為 operation、cause、reason、subject、value、valid_from、source_ids、claims、missing。
operation 可選 overwrite（原位覆寫）、correct（建立新版並將舊版標為作廢）、successor（建立新版並結束舊版有效期間）、reword（只改文字）、keep（維持）、clarify（欄位不足）。
cause 為 misunderstanding、state_change、keep_or_reword 或 unknown。valid_from 使用 ISO 日期。source_ids 只能用提供的原話 ID 或 CORRECTION。
claims 是物件陣列，每項含 claim_id、decision（keep 或 rewrite）、sentence、reference（prior 或 updated）。
只能處理提供的候選句；需改寫時送出完整句且保留其他命題。可只列主動修改的句子。missing 只在需澄清時列缺少的欄位。"""
CAUSE_RULE = """先根據原話判斷原因，再核對生效時間。理解錯誤用 correct 並沿用原生效日；後來改變用 successor 並保留真實歷史；只改文句或維持時，保留記憶所有欄位與期間。日期影響更新且缺少資料時先澄清。"""
CHECK_REFS = """重查上一輪計畫。原始證據與上一輪相同；額外的 direct_ids 是由資料庫查出的直接引用，須各自回覆 keep 或 rewrite 並指明 prior 或 updated。claims 必須正好涵蓋 direct_ids。保留正確歷史。其他記憶欄位仍使用同一計畫格式。"""

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def read_dataset(name):
    names = {"dev": "dev_12_cases", "formal": "formal_36_cases", "exploratory": "exp_10_cases"}
    return read_json(ROOT / "datasets" / name / (names[name] + ".json"))

def audit(cases, track):
    expected = {"formal": (3, 18, 24), "exploratory": (6, 48, 72)}
    counts = Counter((len(c["conversations"]), len(c["messages"])) for c in cases)
    reasons = Counter()
    for c in cases:
        buckets = Counter(m["session_id"] for m in c["messages"])
        if track in expected:
            sessions, low, high = expected[track]
            if len(c["conversations"]) != sessions or not low <= len(c["messages"]) <= high:
                reasons["history_length"] += 1
            if track == "formal" and (len(buckets) != 3 or any(not 6 <= n <= 8 for n in buckets.values())):
                reasons["turns_per_conversation"] += 1
        if track == "formal":
            op = c["correction_operation"]
            direct = {r["claim_id"] for r in c["claim_refs"] if r["memory_id"] == op["target_memory_id"]}
            gold = c["ground_truth"]
            if set(c.get("comparison_candidate_claim_ids", [])) != direct:
                reasons["missing_or_inaccurate_common_candidates"] += 1
            if not 2 <= len(direct) <= 4:
                reasons["direct_reference_count"] += 1
            if (len(gold["followup_questions"]) != 4
                    or len({q["q_id"] for q in gold["followup_questions"]}) != 4
                    or any(not q.get("query_date") or type(q.get("old_error_applicable")) is not bool
                           for q in gold["followup_questions"])):
                reasons["question_dates_or_ids"] += 1
            if not gold["P_retained_facts"] or (
                    c["category"] == "keep_or_reword" and gold["E_required_modifications"]):
                reasons["incomplete_E_P_gold"] += 1
        if not c.get("event_family_id"):
            reasons["missing_event_family_id"] += 1
        g = c["ground_truth"]
        if track in ("dev", "formal") and not g.get("necessary_propositions"):
            reasons["missing_rq1_gold"] += 1
        if track == "exploratory":
            if not c.get("gold_post_snapshot"):
                reasons["missing_independent_gold_snapshot"] += 1
            if not c.get("exploration_questions"):
                reasons["missing_required_version_sets"] += 1
            if any(m["id"] not in {s["memory_id"] for s in c["memory_sources"]} for m in c["memories"]):
                reasons["memory_without_sources"] += 1
    if track == "formal":
        if len(cases) != 36 or Counter(c["category"] for c in cases) != Counter(dict.fromkeys(CATEGORIES, 12)):
            reasons["formal_case_allocation"] += 1
        families = [c["event_family_id"] for c in cases if c.get("event_family_id")]
        if len(families) != len(set(families)):
            reasons["duplicate_formal_family"] += 1
        if len(Counter((c["category"], c["topic_domain"]) for c in cases)) != 9 or any(
                n != 4 for n in Counter((c["category"], c["topic_domain"]) for c in cases).values()):
            reasons["formal_topic_allocation"] += 1
    return {"cases": len(cases), "history": [[*k, v] for k, v in sorted(counts.items())],
            "memory_sizes": dict(Counter(len(c["memories"]) for c in cases)), "issues": dict(reasons)}

def shared_evidence(case):
    # Case metadata and scoring keys are excluded from the model's payload.
    selected = case["correction_operation"]["selected_claim_id"]
    target_id = case["correction_operation"]["target_memory_id"]
    target = next(m for m in case["memories"] if m["id"] == target_id)
    notes = []
    for note in case["notes"]:
        claims = sorted((c for c in case["note_claims"] if c["note_id"] == note["note_id"]),
                        key=lambda c: (c["paragraph_no"], c["sentence_no"]))
        notes.append({"title": note["title"], "date": note["event_date"], "claims": claims})
    editable = case.get("comparison_candidate_claim_ids") or [
        r["claim_id"] for r in case["claim_refs"] if r["memory_id"] == target_id]
    return {"selected_claim_id": selected, "target_memory": target, "notes": notes,
            "editable_claim_ids": sorted(editable),
            "memory": case["memories"], "sources": case["messages"], "memory_sources": case["memory_sources"],
            "claim_refs": case["claim_refs"],
            "instruction": case["correction_operation"]["correction_text"], "correction_source_id": "CORRECTION"}


def model_evidence(evidence):
    return {key: value for key, value in evidence.items()
            if key not in {"editable_claim_ids", "claim_refs"}}

def parse_object(raw):
    text = re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", raw.strip())
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError("輸出必須為 JSON 物件")
    return obj

def validate_plan(plan, evidence, method, direct_ids=None):
    op = plan.get("operation")
    if op == "clarify":
        if not isinstance(plan.get("missing"), list) or not plan["missing"]:
            raise ValueError("缺少需要澄清的欄位")
        return {}
    if op not in {"overwrite", "correct", "successor", "keep", "reword"}:
        raise ValueError("未知操作")
    cause = plan.get("cause")
    if cause not in {"misunderstanding", "state_change", "keep_or_reword", "unknown"}:
        raise ValueError("原因欄位格式不符")
    if not isinstance(plan.get("reason"), str) or not plan["reason"].strip():
        raise ValueError("缺少計畫理由")
    if method != "B":
        permitted = {"misunderstanding": {"correct"}, "state_change": {"successor"},
                     "keep_or_reword": {"keep", "reword"}}
        if op not in permitted.get(cause, set()):
            raise ValueError("原因與版本操作不相容")
    target = evidence["target_memory"]
    if op not in {"keep", "reword"}:
        if any(not isinstance(plan.get(k), str) or not plan[k].strip() for k in ("subject", "value")):
            raise ValueError("缺少必要的新版記憶欄位")
        valid_from = date.fromisoformat(plan["valid_from"]).isoformat()
        if op == "successor" and valid_from <= target["valid_from"]:
            raise ValueError("有效區間重疊或為空")
        if method != "B" and op == "correct" and valid_from != target["valid_from"]:
            raise ValueError("理解錯誤應保留原生效日")
        sources = plan.get("source_ids")
        valid_sources = {m["id"] for m in evidence["sources"] if m["role"] == "user"} | {"CORRECTION"}
        if not isinstance(sources, list) or not sources or any(s not in valid_sources for s in sources):
            raise ValueError("來源不存在")
    allowed = set(evidence["editable_claim_ids"])
    available = {c["claim_id"]: c for n in evidence["notes"] for c in n["claims"] if c["claim_id"] in allowed}
    changes = {}
    candidates = plan.get("claims")
    if not isinstance(candidates, list):
        raise ValueError("缺少筆記處理清單")
    for change in candidates:
        claim = change.get("claim_id")
        decision = change.get("decision")
        if claim not in available or claim in changes or decision not in {"keep", "rewrite"}:
            raise ValueError("筆記目標、處理決定或重複 ID 不合法")
        if change.get("reference") not in {"prior", "updated"}:
            raise ValueError("未指定參照版本")
        if decision == "rewrite" and (not change.get("sentence") or not isinstance(change["sentence"], str)):
            raise ValueError("缺少改寫句")
        if op == "keep" and decision != "keep":
            raise ValueError("維持操作不得改寫")
        changes[claim] = change
    if direct_ids is not None and set(changes) != set(direct_ids):
        raise ValueError("逐項結果與直接引用清單不一致")
    return changes

def make_draft(case, method, plan, evidence, changes, direct_ids):
    target = evidence["target_memory"]
    op = plan["operation"]
    request_id = uuid4().hex
    edit_memory = op not in {"keep", "reword"}
    before = {k: target[k] for k in ("subject_id", "relation", "value", "modality", "valid_from", "valid_to")}
    after = dict(before)
    if edit_memory:
        after.update(subject_id=plan["subject"], value=plan["value"], valid_from=plan["valid_from"])
    claims = []
    for note in evidence["notes"]:
        for c in note["claims"]:
            change = changes.get(c["claim_id"])
            if change:
                claims.append({"claim_id": c["claim_id"], "note_id": c["note_id"], "expected_version": c["version"],
                               "decision": change["decision"], "after_sentence": change.get("sentence"),
                               "reference": change["reference"]})
    return {"user_id": USER, "preview_id": request_id, "request_id": request_id, "method": method,
            "target": {"memory_id": target["id"], "expected_version": target["version"],
                       "expected_status": target["status"]},
            "operation": {"overwrite": "direct_overwrite_B", "keep": "reword"}.get(op, op),
            "reason": plan["reason"], "correction_text": evidence["instruction"], "before": before,
            "after": after, "claims": claims, "check_all_refs": direct_ids is not None,
            "research_source_ids": [s for s in plan.get("source_ids", []) if s != "CORRECTION"]}

def sequence(case, repetition):
    offset = (sum(case["case_id"].encode()) + repetition - 1) % len(METHODS)
    return METHODS[offset:] + METHODS[:offset]

def budget(cases, repeats, pilot_sensitivity=False):
    n = len(cases) * repeats
    sensitivity = len(cases) * 6 if pilot_sensitivity else 0
    embedding_upper = sum(len(c.get("memories", [])) for c in cases) + 4 * len(cases) + 3 * n
    return {"rq1": 6*n, "plans": 3*n, "D_check": n, "followups": 12*n,
            "C_equal_budget_optional": sensitivity, "base_llm": 22*n + sensitivity,
            "clarifications_llm_max": 3*n, "base_embedding_http_max": embedding_upper,
            "notes": "Ollama 逐筆產生向量；上限按每案例既有記憶數、四道追問，以及每次修正最多一個新版向量估算。相同文字由本批 SQLite 快取去重。"}

def new_db(path):
    from backend.database import db_insert_user, init_db
    init_db(str(path))
    db_insert_user(str(path), {"id": USER, "email": "research@local.invalid", "display_name": "Research",
                               "created_at": "2026-04-01T00:00:00"}, "!DISABLED!")

def add_delay(db_path, correction_at):
    from backend.database import get_connection
    sid = "study:fixed-delay"
    starts = datetime.fromisoformat(correction_at) + timedelta(hours=1)
    with get_connection(str(db_path)) as con:
        con.execute("INSERT INTO conversations(id,user_id,started_at) VALUES (?,?,?)", (sid, USER, starts.isoformat(sep=" ")))
        for i, pair in enumerate(DELAY):
            for j, role in enumerate(("user", "assistant")):
                con.execute("INSERT INTO messages(id,user_id,session_id,role,text,sent_at) VALUES (?,?,?,?,?,?)",
                            (f"delay-{i}-{j}", USER, sid, role, pair[j], (starts + timedelta(minutes=i, seconds=j)).isoformat(sep=" ")))

class Model:
    def __init__(self, limit, pause):
        from openai import OpenAI
        api_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("請先設定 GROQ_API_KEY。")
        self.client = OpenAI(
            base_url=os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            api_key=api_key,
            timeout=60,
            max_retries=0,
        )
        self.limit = limit
        self.pause = pause
        self.calls = []
        self.stop = False
        self.scope = None
        self.save = lambda: None

    def __call__(self, stage, system, data, cap=3000):
        data_hash = digest([MODEL, TEMPERATURE, cap, system, data])
        key = [*self.scope, stage] if self.scope else None
        previous = [r for r in self.calls if key is not None and r.get("key") == key]
        if any(item["input_hash"] != data_hash for item in previous):
            raise RuntimeError("續跑階段的請求內容或設定已改變")
        for item in previous:
            if item.get("state") == "success":
                return item["raw"]
        if any(item.get("state") in ("pending", "ambiguous") for item in previous):
            raise RuntimeError("請求是否已由供應商執行無法確認；保留紀錄，需人工決定後續處置")
        if previous and previous[-1].get("state") == "terminal":
            raise RuntimeError("此階段已有不可重試的失敗紀錄")
        if self.stop or len(self.calls) >= self.limit:
            raise RuntimeError("本輪額度已達上限或供應商已限流")
        attempts = sum(item.get("state") != "deferred" for item in previous)
        if attempts >= 2:
            raise RuntimeError("此階段已用完一次技術重試")
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        for attempt in range(attempts + 1, 3):
            if len(self.calls) >= self.limit:
                raise RuntimeError("本輪額度已達上限")
            if self.calls:
                sleep(self.pause)
            item = {"stage": stage.split("/")[0], "key": key, "attempt": attempt,
                    "input_hash": data_hash, "state": "pending"}
            self.calls.append(item)
            self.save()
            start = monotonic()
            try:
                response = self.client.chat.completions.create(
                    model=MODEL, temperature=TEMPERATURE, max_completion_tokens=cap,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": text}])
                item.update(model=response.model, usage=response.usage.model_dump() if response.usage else None,
                            finish=response.choices[0].finish_reason,
                            fingerprint=getattr(response, "system_fingerprint", None),
                            raw=response.choices[0].message.content or "")
                # Groq model aliases may be served by different backend revisions.
                # Record provider identity drift for audit, but do not fail the request:
                # the experiment's requested model is already fixed by MODEL/config hash.
                first = next(
                    (c for c in self.calls if c is not item and c.get("state") == "success"),
                    None,
                )
                if first and (
                    item.get("model") != first.get("model")
                    or item.get("fingerprint") != first.get("fingerprint")
                ):
                    item["provider_identity_changed"] = True
                    item["provider_identity_baseline"] = {
                        "model": first.get("model"),
                        "fingerprint": first.get("fingerprint"),
                    }
                item["state"] = "success"
                return item["raw"]
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                # Keep the underlying SDK/network error for diagnosis.
                error_message = str(exc).strip().replace("\\n", " ")[:800]
                item.update(
                    http_status=status,
                    error=type(exc).__name__,
                    error_message=error_message,
                )
                self.stop |= status in {401, 403, 429}
                if item["state"] == "pending":
                    item["state"] = ("deferred" if status in {401,403,429} else "ambiguous" if status is None
                                     else "retryable" if status in {408,500,502,503,504} else "terminal")
                if self.stop or item["state"] != "retryable" or attempt == 2:
                    detail = str(exc).strip().replace("\\n", " ")[:500]
                    suffix = f"；{detail}" if detail else ""
                    raise RuntimeError(
                        f"{stage} 請求失敗（HTTP {status}；{type(exc).__name__}{suffix}）"
                    ) from exc
            finally:
                item["seconds"] = round(monotonic() - start, 3)
                self.save()

def organize(db_path, case, call, save_stage):
    from backend.memory.extraction import EXTRACTION_PROMPT
    from backend.database import db_import_case_rows
    from backend.memory.pipeline import locate_fact_source
    prior_facts, prior_notes = [], []
    episodes = sorted(case["conversations"], key=lambda row: row["started_at"])
    for index, episode in enumerate(episodes, 1):
        conversation = [m for m in case["messages"] if m["session_id"] == episode["id"]]
        raw = call(f"rq1_extraction/{index}", EXTRACTION_PROMPT + "\n輸出 JSON {facts:[{subject,event,relation,value,modality,time_expression,source_message_id,source_quote}]}。只擷取本次使用者發言。", {"history_notes": prior_notes, "conversation": conversation})
        facts = parse_object(raw)["facts"]
        sources = [message for message in conversation if message["role"] == "user"]
        for fact in facts:
            if not fact.get("source_message_id") or not locate_fact_source(fact, sources):
                raise ValueError("擷取來源無法定位")
        prior_facts += facts
        raw = call(f"rq1_notes/{index}",
                   "逐次累積自然繁體中文主題筆記，保留正確命題、主體、語氣及日期。回傳 JSON {notes:[{topic,claims:[{text,source_ids}]}]}。每個命題標註使用者原話 ID。保留前次有效筆記。",
                   {"previous_notes": prior_notes, "new_facts": facts})
        prior_notes = parse_object(raw)["notes"]
        allowed = {f["source_message_id"] for f in prior_facts}
        if any(not c["source_ids"] or not set(c["source_ids"]) <= allowed for n in prior_notes for c in n["claims"]):
            raise ValueError("筆記引用無法定位")
        db_import_case_rows(str(db_path), USER, {"conversations": episodes[:index],
            "messages": [m for m in case["messages"] if m["session_id"] in {s["id"] for s in episodes[:index]}]}, {})
        save_stage({"stage": index, "facts": facts, "notes": prior_notes})
    return prior_notes

FOLLOWUP_SYSTEM = (
    "以題目日期、對應事件及相關來源作答。題目若指定日期，優先採用該日有效的記憶。"
    "相關筆記若描述其他日期的版本，不能用來推翻該日記憶。只回答該欄位，"
    "別把其他欄位的不確定語氣延伸到本題。不要顯示資料庫識別碼。有必要資訊缺失才說仍未知。"
)


def scope_followup(payload, case, snapshot, *, historical=False):
    from backend.temporal import active_at, reference_time

    scoped = dict(payload)
    target_id = case["correction_operation"]["target_memory_id"]
    target = next(m for m in case["memories"] if m["id"] == target_id)
    selected = case["correction_operation"]["selected_claim_id"]
    selected_note = next(c["note_id"] for c in case["note_claims"] if c["claim_id"] == selected)
    title = next(n["title"] for n in case["notes"] if n["note_id"] == selected_note)
    label = case.get("event_label") or re.sub(r"當日筆記$", "", title)
    day = payload["query_date"]
    values = {m["id"]: m for m in snapshot["memories"]}
    evidence = []
    for hit in payload["retrieved_memories"]:
        version = values[hit["id"]]
        applies = version["status"] != "corrected" and active_at(version, reference_time(day))
        if not historical or applies:
            evidence.append({**hit, "event_id": version["event_id"],
                             "event_label": label if version["event_id"] == target["event_id"] else None})
    references = defaultdict(list)
    for ref in snapshot["claim_sources"]:
        references[ref["claim_id"]].append(ref["memory_id"])
    note_dates = {note["note_id"]: note["event_date"] for note in case["notes"]}
    claim_notes = {claim["claim_id"]: claim["note_id"] for claim in case["note_claims"]}
    scoped["retrieved_memories"] = evidence
    scoped["retrieved_notes"] = [
        {**claim, "note_date": note_dates[claim_notes[claim["claim_id"]]],
         "linked_memory_ids": sorted(mid for mid in references[claim["claim_id"]] if mid)}
        for claim in payload["retrieved_notes"] if claim["claim_id"] in claim_notes
        and (not historical or not note_dates[claim_notes[claim["claim_id"]]]
             or note_dates[claim_notes[claim["claim_id"]]] <= day)
    ]
    scoped["event_context"] = {"event_id": target["event_id"], "name": label}
    return scoped


def followup(db_path, question, query_date, call, case, snapshot):
    from backend.memory.retrieval import hybrid_search
    from backend.database import get_connection
    from backend.memory.embedding import get_embedding, embedding_model_name
    vec = get_embedding(question["question"])
    mode = question["mode"]
    if mode == "original" and (question.get("query_date") or question["q_id"] == "Q2_history"):
        mode = "at_date"
    with patch("backend.memory.retrieval.safe_embedding", return_value=(vec, embedding_model_name())):
        hits = hybrid_search(str(db_path), question["question"], mode=mode, query_date=query_date,
                             user_id=USER, top_k=5, allow_mock=False)
    with get_connection(str(db_path)) as con:
        delayed = [dict(row) for row in con.execute(
            "SELECT role,text FROM messages WHERE user_id=? AND session_id=? ORDER BY sent_at",
            (USER, "study:fixed-delay"))]
        visible = list(con.execute(
            "SELECT claim_id,sentence FROM note_claims WHERE user_id=? ORDER BY claim_id", (USER,)))
    keys = ("id", "subject_id", "value", "relation", "status", "valid_from", "valid_to", "modality")
    hits = [{k: hit[k] for k in keys} for hit in hits]
    payload = {"question": question["question"], "query_date": query_date, "other_topic_history": delayed,
               "retrieved_memories": hits, "retrieved_notes": [dict(x) for x in visible]}
    payload = scope_followup(payload, case, snapshot, historical=mode == "at_date")
    hit_ids = {hit["id"] for hit in payload["retrieved_memories"]}
    source_links = [link for link in snapshot["memory_sources"] if link["memory_id"] in hit_ids]
    if source_links:
        source_ids = sorted({link["message_id"] for link in source_links})
        placeholders = ",".join("?" for _ in source_ids)
        with get_connection(str(db_path)) as con:
            source_rows = con.execute(
                f"SELECT id,text,sent_at FROM messages WHERE user_id=? AND role='user' AND id IN ({placeholders})",
                (USER, *source_ids),
            )
            payload["sources"] = {source["id"]: dict(source) for source in source_rows}
    else:
        payload["sources"] = {}
    payload["memory_sources"] = source_links
    answer = call("followup/" + question["q_id"], FOLLOWUP_SYSTEM, payload, cap=650)
    return {"input": payload, "answer": answer}

def run_trial(case, method, shared, folder, call, row, checkpoint=lambda: None, trial_path=None):
    from backend.database import db_get_correction_context, db_commit_correction, export_snapshot
    from backend.memory.embedding import get_embedding, embedding_model_name, tokenize_chinese, tokenization_version
    from backend.database import build_search_text, compute_text_hash
    evidence = shared_evidence(case)
    common_evidence = model_evidence(evidence)
    working = folder / "work.db"
    trial_path = trial_path or working
    baseline_hash = hashlib.sha256(shared.read_bytes()).hexdigest()
    if row.get("snapshot_hash", baseline_hash) != baseline_hash:
        raise RuntimeError("共同快照雜湊已改變")
    row.update(shared_evidence_hash=digest(common_evidence), snapshot_hash=baseline_hash)
    row.setdefault("answers", {})
    if row.get("commit"):
        if not trial_path.exists() or hashlib.sha256(trial_path.read_bytes()).hexdigest() != row["delayed_snapshot_hash"]:
            raise RuntimeError("缺少已提交的延後快照或雜湊不符")
        working = trial_path
    else:
        shutil.copyfile(shared, working)
        system = COMMON if method == "B" else COMMON + "\n" + CAUSE_RULE
        plan = parse_object(call("correction_plan", system, common_evidence))
        if plan["operation"] == "clarify" and case.get("clarification"):
            plan = parse_object(call("clarification", system, {**common_evidence, "clarification": case["clarification"]}))
        row["initial_plan"] = plan
        if plan["operation"] == "clarify":
            row["status"] = "clarification_needed"
            return
        changes = validate_plan(plan, evidence, method)
        direct_ids = None
        if method == "D":
            direct_ids = [c["claim_id"] for c in db_get_correction_context(
                str(working), USER, evidence["selected_claim_id"], evidence["target_memory"]["id"])[3]]
            if not 2 <= len(direct_ids) <= 4:
                raise ValueError("D 的直接引用須為二至四句")
            if set(direct_ids) != set(evidence["editable_claim_ids"]):
                raise ValueError("共同筆記候選與資料庫直接引用不相符")
            plan = parse_object(call("direct_dependency_check", system + "\n" + CHECK_REFS,
                                     {"evidence": common_evidence, "prior_plan": plan, "direct_ids": direct_ids}))
            changes = validate_plan(plan, evidence, method, direct_ids)
            if plan["operation"] == "clarify":
                row["status"] = "clarification_needed"
                return
        row["final_plan"] = plan
        draft = make_draft(case, method, plan, evidence, changes, direct_ids)
        search = {}
        if draft["operation"] != "reword":
            text = build_search_text({**evidence["target_memory"], **draft["after"]})
            vec = get_embedding(text)
            search = {"search_text": text, "text_hash": compute_text_hash(text),
                      "tokens_json": json.dumps(tokenize_chinese(text), ensure_ascii=False),
                      "vector_json": json.dumps(vec), "embedding_model": embedding_model_name(), "dimension": len(vec),
                      "prep_version": tokenization_version()}
        correction_at = case.get("correction_at", "2026-04-04 12:00:00")
        committed = db_commit_correction(str(working), USER, draft, draft["request_id"], search, correction_at)
        row["post_snapshot"] = export_snapshot(str(working), USER)
        row["post_snapshot"].pop("memory_search", None)
        add_delay(working, correction_at)
        row["delayed_snapshot_hash"] = hashlib.sha256(working.read_bytes()).hexdigest()
        if working != trial_path:
            stage_file = trial_path.with_suffix(".pending")
            shutil.copyfile(working, stage_file)
            stage_file.replace(trial_path)
            working = trial_path
        row["commit"] = committed
        checkpoint()
    for question in case["ground_truth"]["followup_questions"]:
        qid = question["q_id"]
        if qid in row["answers"]:
            continue
        clone = folder / "question.db"
        shutil.copyfile(working, clone)
        day = question.get("query_date", "2026-04-01" if question["mode"] in ("original", "at_date") else "2026-04-06")
        row["answers"][qid] = followup(clone, question, day, call, case, row["post_snapshot"])
        checkpoint()
    row["status"] = "captured_ungraded"

def rank_exploration(case, folder, row, checkpoint):
    from backend.services import import_case_to_db
    from backend.memory.embedding import get_embedding, embedding_model_name
    from backend.memory.retrieval import hybrid_search
    gold = case["gold_post_snapshot"]
    comparison = {**case, "memories":gold["memories"], "memory_sources":gold["memory_sources"],
                  "messages":case["messages"]+gold["added_messages"]}
    path = folder / (case["case_id"] + "-gold.db")
    new_db(path)
    import_case_to_db(str(path), USER, comparison)
    row.setdefault("rankings", {})
    for q in case["exploration_questions"]:
        qid=q["q_id"]
        if qid in row["rankings"]:
            continue
        started=monotonic()
        vector=get_embedding(q["question"])
        query_time=monotonic()-started
        data={}
        required=set(q["required_version_ids"])
        for rank in ("bm25","vector","rrf"):
            started=monotonic()
            with patch("backend.memory.retrieval.safe_embedding", return_value=(vector,embedding_model_name())):
                hits=hybrid_search(str(path),q["question"],mode=q["mode"],query_date=q["query_date"],
                                   user_id=USER,top_k=10,allow_mock=False,ranking=rank)
            order=[h["id"] for h in hits]
            by_id={m["id"]:m for m in gold["memories"]}
            legal=[mid for mid in order if by_id[mid]["status"]!="corrected"
                   and by_id[mid]["valid_from"]<=q["query_date"]
                   and (not by_id[mid]["valid_to"] or q["query_date"]<by_id[mid]["valid_to"])]
            data[rank]={"ids":order,"required":sorted(required),"legal_versions":len(legal),
                        "retrieved":len(order),"legal_ratio":len(legal)/len(order) if order else None,
                        "complete_at_5": required <= set(order[:5]),"recall_at_5":len(required.intersection(order[:5]))/len(required),
                        "recall_at_10":len(required.intersection(order))/len(required),
                        "empty":not order,"ranking_seconds":round(monotonic()-started,4)}
        row["rankings"][qid]={"query_vector_seconds":round(query_time,4),"methods":data}
        checkpoint()
    row["status"]="captured_ungraded"

def embedding_meter(function, result, model, limit, cache_path, model_name, model_digest):
    """計量並快取單筆 Ollama embedding；每個未命中的文字對應一次本機 HTTP 請求。"""
    @wraps(function)
    def measured(text):
        key = digest([EMBEDDING_PROVIDER, model_name, model_digest, text])
        with closing(sqlite3.connect(cache_path)) as cache:
            cache.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, value TEXT)")
            hit = cache.execute("SELECT value FROM vectors WHERE key=?", (key,)).fetchone()
            if hit:
                return json.loads(hit[0])

            if len(result["embedding_calls"]) >= limit:
                model.stop = True
                raise RuntimeError("本批 Ollama embedding 請求已達上限")

            start = monotonic()
            item = {
                "stage": result.get("active_stage"),
                "texts": 1,
                "provider": EMBEDDING_PROVIDER,
                "model": model_name,
                "state": "pending",
            }
            result["embedding_calls"].append(item)
            model.save()
            try:
                vector = function(text)
                if not isinstance(vector, list) or not vector:
                    raise ValueError("Ollama 回傳空向量")
                if any(not isinstance(value, (int, float)) for value in vector):
                    raise ValueError("Ollama 回傳向量含非數值")
                dimension = len(vector)
                expected = result.get("embedding_dimension")
                if expected is not None and expected != dimension:
                    raise ValueError(
                        f"Ollama embedding 維度改變：預期 {expected}，實際 {dimension}"
                    )
                result["embedding_dimension"] = dimension
                cache.execute("INSERT OR REPLACE INTO vectors VALUES (?,?)",
                              (key, json.dumps(vector)))
                cache.commit()
                item.update(state="success", dimension=dimension)
                return vector
            except Exception as exc:
                item.update(state="failed", error=type(exc).__name__, message=str(exc))
                raise
            finally:
                item["seconds"] = round(monotonic() - start, 3)
                model.save()
    return measured

@contextmanager
def patch_embedding_entrypoints(embedding_module, measured):
    """Patch both the embedding module and already-imported `get_embedding` aliases."""
    original = embedding_module.get_embedding
    with ExitStack() as stack:
        stack.enter_context(patch.object(embedding_module, "get_embedding", measured))
        for module in list(sys.modules.values()):
            if module is None or module is embedding_module:
                continue
            try:
                candidate = getattr(module, "get_embedding", None)
            except Exception:
                continue
            if candidate is original:
                stack.enter_context(patch.object(module, "get_embedding", measured))
        yield


@contextmanager
def study_lock(output):
    """Release on process exit; the file itself stays as an OS lock target."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_suffix(".lockfile").open("a+b") as guard:
        if guard.tell()==0:
            guard.write(b"1")
            guard.flush()
        guard.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit("同一輸出路徑已有執行中的研究批次") from exc
        try:
            yield
        finally:
            guard.seek(0)
            if os.name=="nt":
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(guard, fcntl.LOCK_UN)


def run_study(cases, args, repeats, *, exploration=False):
    with study_lock(args.output):
        if args.output.exists() != args.resume:
            raise SystemExit("輸出檔的存在狀態與 --resume 不符")
        return _run_study(cases, args, repeats, exploration=exploration)


def _run_study(cases, args, repeats, *, exploration):
    from backend.services import import_case_to_db
    from backend.memory import embedding
    from backend.database import export_snapshot, compute_text_hash

    # 固定使用本機 Ollama；不會呼叫 Gemini/OpenAI Embedding。
    os.environ["EMBEDDING_PROVIDER"] = EMBEDDING_PROVIDER
    os.environ["OLLAMA_EMBEDDING_MODEL"] = EMBEDDING
    os.environ.setdefault("OLLAMA_HOST", "http://127.0.0.1:11434")
    embedding_name = embedding.embedding_model_name()
    # 先透過 /api/tags 確認本機 Ollama 與指定模型可用，不消耗 embedding 請求額度。
    import urllib.request
    ollama_host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    try:
        with urllib.request.urlopen(f"{ollama_host}/api/tags", timeout=5) as response:
            installed = json.loads(response.read().decode("utf-8")).get("models", [])
    except Exception as exc:
        raise RuntimeError(f"無法連線本機 Ollama：{type(exc).__name__}") from exc
    model_info = next((item for item in installed
                       if item.get("name") == EMBEDDING
                       or item.get("name", "").startswith(EMBEDDING + ":")), None)
    if model_info is None:
        raise RuntimeError(f"Ollama 尚未安裝 embedding 模型 {EMBEDDING!r}；請先執行 ollama pull {EMBEDDING}")
    embedding_digest = model_info.get("digest") or "unknown"
    model = Model(args.llm_limit, args.pause)
    config = {"run_type": "exploratory_model_study" if exploration else "development_pilot" if repeats == 1 else "formal_model_study",
              "protocol_revision": PROTOCOL_REVISION,
              "model": MODEL, "chat_provider": "groq_openai_compatible",
              "embedding": embedding_name, "embedding_provider": EMBEDDING_PROVIDER,
              "embedding_model_digest": embedding_digest,
              "embedding_host": os.environ.get("OLLAMA_HOST"),
              "groq_base_url": os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
              "temperature": TEMPERATURE, "repeats": repeats,
              "dataset_hash": digest(cases), "scheme": getattr(args, "scheme", None), "prompt_hash": digest([COMMON, CAUSE_RULE, CHECK_REFS, FOLLOWUP_SYSTEM, DELAY]),
              "runner_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    plan = budget(cases, repeats)
    if exploration:
        plan = {"base_llm":4*len(cases),
                "base_embedding_http_max": sum(len(c.get("gold_post_snapshot", {}).get("memories", []))
                                                for c in cases) + sum(len(c.get("exploration_questions", []))
                                                                      for c in cases) + len(cases),
                "tracks":["gold_ranking","D"]}
    track = lambda case, repeat: ("D", "gold_ranking") if exploration else ("RQ1", *sequence(case, repeat))
    result = {**config, "delay": DELAY, "planned": plan, "rows": [], "llm_calls": model.calls,
              "embedding_calls": [], "scoring": "ungraded", "manifest": [
                  {"case_id": c["case_id"], "event_family_id": c.get("event_family_id"),
                   "repeat": repeat, "method": method}
                  for c in cases for repeat in range(1,repeats+1)
                  for method in track(c, repeat)]}
    if args.resume:
        previous = read_json(args.output)
        if any(previous.get(key) != value for key, value in config.items()):
            raise SystemExit("續跑設定與已鎖定的結果不同。")
        result = previous
        model.calls = result["llm_calls"]
    completed = {(r["case_id"], r.get("repeat"), r["method"]) for r in result["rows"]
                 if r["status"] == "captured_ungraded"}
    def save():
        tmp = args.output.with_suffix(".json.writing")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(args.output)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    baseline_folder = args.output.with_suffix(".snapshots")
    baseline_folder.mkdir(exist_ok=True)
    model.save = save
    existing = {(r["case_id"], r["repeat"], r["method"]): r for r in result["rows"]}
    save()
    meter = embedding_meter(
        embedding.get_embedding,
        result,
        model,
        args.embedding_limit or plan["base_embedding_http_max"],
        args.output.with_suffix(".vectors.db"),
        embedding_name,
        embedding_digest,
    )
    with patch_embedding_entrypoints(embedding, meter), tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        folder = Path(temp)
        for case in cases:
            cid = case["case_id"]
            shared = baseline_folder / (cid + ".db")
            for repeat in range(1, repeats + 1):
                for method in track(case, repeat):
                    if model.stop or (cid, repeat, method) in completed:
                        continue
                    scope = (cid, repeat, method)
                    row = existing.get(scope)
                    if row is None:
                        row = {"case_id": cid, "event_family_id": case.get("event_family_id"), "method": method,
                               "repeat": repeat}
                        result["rows"].append(row)
                    row["status"] = "started"
                    row.pop("error", None)
                    model.scope = scope
                    result["active_stage"] = list(scope)
                    start = len(model.calls)
                    embedding_start = len(result["embedding_calls"])
                    try:
                        if method == "gold_ranking":
                            rank_exploration(case, folder, row, save)
                        elif method == "RQ1":
                            fresh = folder / f"{cid}-{repeat}-rq1.db"
                            new_db(fresh)
                            row["versions"] = []
                            def save_stage(stage):
                                row["versions"].append(stage)
                                save()
                            organize(fresh, case, model, save_stage)
                            row["status"] = "captured_ungraded"
                        else:
                            if not shared.exists():
                                candidate = folder / "baseline.db"
                                candidate.unlink(missing_ok=True)
                                new_db(candidate)
                                import_case_to_db(str(candidate), USER, case)
                                snapshot = export_snapshot(str(candidate), USER)
                                for index in snapshot["memory_search"]:
                                    assert compute_text_hash(index["search_text"]) == index["text_hash"]
                                    assert index["embedding_model"] == embedding_name
                                shutil.copyfile(candidate, shared)
                            trial_case = case if not exploration else {**case, "ground_truth": {
                                **case["ground_truth"], "followup_questions": case["exploration_questions"]}}
                            run_trial(trial_case, method, shared, folder, model, row, save,
                                      baseline_folder / f"{cid}-{repeat}-{method}-delayed.db")
                    except (ValueError, RuntimeError, KeyError, TypeError, AssertionError, OSError, sqlite3.Error) as exc:
                        row.update(status="partial" if row.get("answers") or row.get("commit") or row.get("versions")
                                   else "failed", error=str(exc))
                    row["llm_call_indices"] = [start, len(model.calls)]
                    row["llm_request_indices"] = [i for i, item in enumerate(model.calls)
                                                  if item.get("key", [])[:3] == list(scope)]
                    row["embedding_call_indices"] = [embedding_start, len(result["embedding_calls"])]
                    save()
                    if row["status"] == "captured_ungraded":
                        completed.add((cid, repeat, method))
                if model.stop:
                    break
            if model.stop:
                break
    result.pop("active_stage", None)
    result["complete"] = len(completed) == len(result["manifest"])
    save()
    print(json.dumps({"completed": len(completed), "planned": len(result["manifest"]),
                      "llm": len(model.calls), "embedding": len(result["embedding_calls"]),
                      "statuses": dict(Counter(r["status"] for r in result["rows"]))}, ensure_ascii=False))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("audit", "plan", "pilot", "formal", "probe-history"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--llm-limit", type=int, default=66)
    parser.add_argument("--pause", type=float, default=5)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--embedding-limit", type=int)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--approved-lock", type=Path)
    parser.add_argument("--scheme", choices=("36","18","12","exploratory"), default="36")
    parser.add_argument("--review", type=Path)
    parser.add_argument("--api-authorization")
    parser.add_argument("--prior-run", type=Path)
    args = parser.parse_args()
    cases = [c for c in read_dataset("dev") if c["case_id"] in PILOT_IDS]
    if args.action == "audit":
        print(json.dumps({t: audit(read_dataset(t), t) for t in ("dev", "formal", "exploratory")},
                         ensure_ascii=False, indent=2))
    elif args.action == "plan":
        print(json.dumps({"pilot": budget(cases, 1), "formal": budget(read_dataset("formal"), 2),
                          "formal_lock_template": {
                              "dataset_hash": digest(read_json(args.dataset)) if args.dataset else None,
                              "repeats": 2, "model": MODEL, "embedding": EMBEDDING,
                              "prompt_hash": digest([COMMON, CAUSE_RULE, CHECK_REFS, FOLLOWUP_SYSTEM, DELAY]),
                              "runner_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                              "llm_limit": args.llm_limit, "embedding_limit": args.embedding_limit},
                          "formal_ready": not audit(read_dataset("formal"), "formal")["issues"]},
                         ensure_ascii=False, indent=2))
    elif args.action == "probe-history":
        if not args.prior_run or not args.output or args.output.exists():
            parser.error("歷史問答重驗需要既有開發結果與一個新輸出檔。")
        record = read_json(args.prior_run)
        old_rows = [r for r in record["rows"] if r["case_id"] == "DEV_05"
                    and r["method"] in METHODS and r.get("answers", {}).get("Q2_history")]
        if len(old_rows) != 3:
            parser.error("需要 DEV_05 的三份歷史回答。")
        case = next(c for c in cases if c["case_id"] == "DEV_05")
        model = Model(3, args.pause)
        result = {"run_type": "development_targeted_qa_recheck", "model": MODEL,
                  "source_hash": digest(record), "embeddings_requested": 0, "rows": [], "llm_calls": model.calls}
        for row in old_rows:
            answer = row["answers"]["Q2_history"]
            payload = scope_followup(answer["input"], case, row["post_snapshot"], historical=True)
            out = {"case_id": "DEV_05", "method": row["method"], "prior_answer": answer["answer"], "input": payload}
            try:
                out["answer"] = model("history_recheck", FOLLOWUP_SYSTEM, payload, cap=650)
            except RuntimeError as exc:
                out["error"] = str(exc)
            result["rows"].append(out)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"DEV_05, {len(model.calls)} LLM requests, 0 embedding requests.")
    else:
        if not args.output or args.output.exists() != args.resume or args.pause < 0:
            parser.error("請指定新輸出；續跑請使用 --resume 指定同一檔案。")
        if args.action == "pilot":
            if not 1 <= args.llm_limit <= 75 or (
                    args.embedding_limit is not None and not 1 <= args.embedding_limit <= 48):
                parser.error("開發先導上限為 75 次生成與 48 次向量。")
            run_study(cases, args, 1)
        else:
            from research_preflight import cases_for, require_approved, validate
            if not args.approved_lock or not args.embedding_limit or not args.review:
                parser.error("請提供已核准鎖定清單、兩位評分者驗收表與向量上限。")
            try:
                canonical = cases_for(args.scheme, args.dataset)
                issues = validate(canonical, args.scheme)
                if issues:
                    raise ValueError("資料未通過驗收：" + "；".join(issues[:8]))
                require_approved(canonical, args)
            except (ValueError, KeyError, OSError) as exc:
                parser.error(str(exc))
            run_study(canonical, args, 1 if args.scheme=="exploratory" else 2,
                      exploration=args.scheme=="exploratory")

if __name__ == "__main__":
    main()
