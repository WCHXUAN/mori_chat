"""用隔離的 SQLite 快照重播資料。固定輸出與模型執行各自輸出逐案 JSON。"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from random import Random
from statistics import mean
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.database import db_eval_claim, db_eval_memory, db_insert_user, db_topic_claims, init_db
from backend.memory.extraction import extract_with_model
from backend.memory.embedding import embedding_model_name, safe_embedding
from backend.memory.pipeline import run_extraction_batch
from backend.model_router import GeminiChatError, ModelRouter, SYSTEM_INSTRUCTION
from backend.memory.retrieval import hybrid_search
from backend.services import (
    confirm_correction_commit, create_correction_preview, import_case_to_db, preview_note_correction,
)

USER = "research"
SETS = {"dev": "dev/dev_12_cases.json", "formal": "formal/formal_36_cases.json",
        "exploratory": "exploratory/exp_10_cases.json"}
QUERY_DAY = "2026-04-05"


def read_hits(db_path, question, mode, ranking="rrf", *, mock=False):
    started = perf_counter()
    hits = hybrid_search(db_path, question, mode=mode, query_date=QUERY_DAY, user_id=USER,
                         top_k=10, ranking=ranking, allow_mock=mock)
    keys = ("id", "logical_id", "relation", "subject_id", "value", "modality", "status",
            "valid_from", "valid_to", "bm25", "cosine", "rrf_score")
    return [{k: hit[k] for k in keys} for hit in hits], round((perf_counter() - started) * 1000, 2)


def score_snapshot(db_path, case):
    gold = case["ground_truth"]
    operation = case["correction_operation"]
    e_rows = []
    for target in gold["E_required_modifications"]:
        logical_id = target["logical_id"]
        current = db_eval_memory(db_path, USER, logical_id, status="current")
        initial = db_eval_memory(db_path, USER, logical_id, version=1)
        e_rows.append({"target": target, "current": current, "initial": initial,
                       "passed": bool(current and initial and current["value"] == target["expected_new_value"]
                                      and initial["status"] == target["expected_old_status"])})
    p_rows = []
    for target in gold["P_retained_facts"]:
        current = db_eval_memory(db_path, USER, target["logical_id"], status="current")
        p_rows.append({"target": target, "actual": current, "passed": bool(
            current and all(current[key.removeprefix("expected_")] == value
                            for key, value in target.items() if key.startswith("expected_")))})
    old_value = next(m["value"] for m in case["memories"] if m["id"] == operation["target_memory_id"])
    n_rows = []
    for cid in gold["N_affected_claims"]:
        actual = db_eval_claim(db_path, USER, cid)
        applicable = operation["operation"] in ("correct", "successor")
        n_rows.append({"claim_id": cid, "actual": actual, "lexical_residual": bool(
            applicable and actual and old_value in actual["sentence"] and operation["new_value"] not in actual["sentence"])})
    return {"required": e_rows, "retained": p_rows, "claims": n_rows}


def evaluate_case(db_path, case, method, router, mock):
    import_case_to_db(db_path, USER, case)
    op = case["correction_operation"]
    started = perf_counter()
    if router:
        outcome = preview_note_correction(db_path, USER, op["selected_claim_id"],
                                          op["correction_text"], router.complete, method=method)
        draft = outcome["draft"]
        if not draft:
            return {"status": "clarification_needed", "question": outcome["question"]}
    else:
        draft = create_correction_preview(db_path, USER, op["selected_claim_id"],
                                          op["correction_text"], method=method, explicit_plan=op)
    committed = confirm_correction_commit(db_path, USER, draft["preview_id"], draft["request_id"])
    out = {"status": committed["status"], "plan": draft, **score_snapshot(db_path, case),
           "correction_ms": round((perf_counter() - started) * 1000, 2)}
    followups = []
    for question in case["ground_truth"]["followup_questions"]:
        mode = question["mode"]
        if question["q_id"] == "Q2_history" and op["operation"] == "correct" and not router:
            mode = "current"
        hits, elapsed = read_hits(db_path, question["question"], mode, mock=mock)
        expected = question["expected_answer_contains"]
        expected_in_hits = any(expected in h["value"] or expected == h["modality"] for h in hits[:5])
        result = {"id": question["q_id"], "query": question["question"], "mode": mode, "expected": expected,
                  "hits": hits, "query_ms": elapsed, "expected_in_top5": expected_in_hits}
        if router:
            try:
                result["model_answer"] = router.complete(
                    SYSTEM_INSTRUCTION,
                    json.dumps({"question": question["question"], "memories": [
                        {key: hit[key] for key in ("relation", "subject_id", "value", "modality", "status",
                                                   "valid_from", "valid_to")} for hit in hits[:5]]}, ensure_ascii=False),
                    max_output_tokens=512)
                result["human_grading"] = "pending"
            except GeminiChatError as exc:
                result.update(failure=str(exc), http_status=exc.status)
                out.update(status="partial", commit_status=committed["status"])
        followups.append(result)
        if result.get("http_status") == 429:
            break
    out["followups"] = followups
    if case["case_id"].startswith("EXP_"):
        questions = case["ground_truth"]["followup_questions"][:2]
        logical_id = next(m["logical_id"] for m in case["memories"] if m["id"] == op["target_memory_id"])
        out["exploration"] = []
        for question in questions:
            mode = question["mode"]
            target = db_eval_memory(db_path, USER, logical_id, status="historical" if mode == "original" else "current")
            if target is None:
                target = db_eval_memory(db_path, USER, logical_id, status="current")
            for ranker in ("bm25", "vector", "rrf"):
                hits, elapsed = read_hits(db_path, question["question"], mode, ranker, mock=mock)
                ids = [h["id"] for h in hits]
                out["exploration"].append({"question_id": question["q_id"], "ranking": ranker,
                                           "required_version": target["id"] if target else None,
                                           "recall_at_5": int(bool(target and target["id"] in ids[:5])),
                                           "recall_at_10": int(bool(target and target["id"] in ids)),
                                           "with_vector_scores": any(h["cosine"] > 0 for h in hits),
                                           "returned": ids, "query_ms": elapsed})
    return out


def evaluate_organization(db_path, case, router):
    original = {k: case[k] for k in ("case_id", "conversations", "messages")}
    import_case_to_db(db_path, USER, original)
    summary = run_extraction_batch(db_path, USER, extractor=lambda text: extract_with_model(text, router.complete))
    claims = db_topic_claims(db_path, USER, materialize=True)
    from backend.database import db_list_memories
    return {"status": "partial" if summary["error"] else "captured",
            "extraction": summary, "claims": claims, "memories": db_list_memories(db_path, USER),
            "human_grading": "pending"}


def structural_summary(rows, repeats):
    """只彙整可由資料庫覆核的指標。模型回答由提案的語意標註評定。"""
    methods = {}
    pairs = defaultdict(lambda: defaultdict(list))
    for method in ("B", "C", "D"):
        cases = [row for row in rows if row["method"] == method and "required" in row]
        if not cases:
            continue
        required = [x["passed"] for row in cases for x in row["required"]]
        retained = [x["passed"] for row in cases for x in row["retained"]]
        residual = [x["lexical_residual"] for row in cases if row["required"] for x in row["claims"]]
        methods[method] = {key: {"numerator": sum(data), "denominator": len(data)} for key, data in
                           (("required", required), ("retained", retained), ("lexical_residual", residual))}
        for row in cases:
            if not row["required"]:
                continue
            key = (row["category"], row["case_id"])
            pairs[key][method].append({"required": mean(x["passed"] for x in row["required"]),
                                      "lexical_residual": mean(x["lexical_residual"] for x in row["claims"])
                                      if row["claims"] else None})
    completed = {}
    for first, second, metric in (("C", "B", "required"), ("D", "C", "lexical_residual")):
        strata = defaultdict(list)
        for (category, _), case in pairs.items():
            left = [r[metric] for r in case[first] if r[metric] is not None]
            right = [r[metric] for r in case[second] if r[metric] is not None]
            if len(left) == len(right) == repeats:
                strata[category].append(mean(left) - mean(right))
        if not strata:
            continue
        rng = Random(20260405)
        samples = sorted(mean(x for group in strata.values() for x in rng.choices(group, k=len(group)))
                         for _ in range(2000))
        completed[f"{first}-{second} {metric}"] = {
            "case_counts": {category: len(group) for category, group in strata.items()},
            "mean_difference": mean(x for group in strata.values() for x in group),
            "bootstrap_95": [samples[49], samples[1949]],
        }
    return {"method_totals": methods, "paired_structural_differences": completed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", choices=SETS, default="formal")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--case-id", action="append", help="只執行指定案例，可重複指定。")
    parser.add_argument("--live", choices=("gemini", "groq", "ollama", "openai"))
    parser.add_argument("--model")
    parser.add_argument("--embedding", choices=("mock", "bm25", "gemini", "ollama", "openai"), default="mock")
    args = parser.parse_args()
    if args.live and args.embedding in ("mock", "bm25"):
        parser.error("真實研究需要指定真實向量供應商。")
    path = args.dataset or ROOT / "datasets" / SETS[args.set]
    raw = path.read_bytes()
    cases = json.loads(raw.decode("utf-8-sig"))
    if args.case_id:
        cases = [case for case in cases if case["case_id"] in args.case_id]
        if len(cases) != len(set(args.case_id)):
            parser.error("資料集中找不到指定案例。")
    cases = cases[:args.limit]
    repeats = args.repeats or (2 if args.set == "formal" else 1)
    os.environ["EMBEDDING_PROVIDER"] = args.embedding
    router = ModelRouter(args.live, args.model) if args.live else None
    evidence = {"dataset": path.name, "dataset_sha256": hashlib.sha256(raw).hexdigest(),
                "run_type": "live_ungraded" if router else "fixed_plan_replay",
                "model": router.model if router else None, "embedding": embedding_model_name(),
                "repeats": repeats, "case_ids": [case["case_id"] for case in cases], "rows": []}
    sources = [Path(__file__), *(ROOT / "backend").glob("*.py")]
    evidence["source_sha256"] = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in sorted(sources)}
    output = args.output or ROOT / "lab" / f"{args.set}_{evidence['run_type']}.json"
    output.parent.mkdir(parents=True, exist_ok=True)

    def record(row):
        evidence["rows"].append(row)
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    if router:
        vector, _ = safe_embedding("測試資料：虛構的散步與展覽行程")
        if not vector:
            record({"status": "blocked", "failure": "真實向量服務無法使用"})
            raise SystemExit("真實向量服務無法使用，已記錄阻礙。")
        evidence["preflight"] = {"embedding_dimension": len(vector), "model_returned_text": False}
        try:
            answer = router.complete("請用繁體中文回答。", "請回覆「服務測試」。", max_output_tokens=256)
        except Exception as exc:
            record({"status": "blocked", "failure": str(exc), "http_status": getattr(exc, "status", None)})
            raise SystemExit("真實生成服務無法使用，已記錄阻礙。")
        evidence["preflight"]["model_returned_text"] = bool(answer)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        db_path = str(Path(directory) / "replay.db")
        init_db(db_path)
        db_insert_user(db_path, {"id": USER, "email": "test@local.invalid", "display_name": "研究",
                                 "created_at": datetime.now(timezone.utc).isoformat()}, "!DISABLED!")
        for case in cases:
            for repetition in range(1, repeats + 1):
                methods = ["D"] if args.set == "exploratory" else ["B", "C", "D"]
                if router and args.set != "exploratory":
                    methods.insert(0, "RQ1")
                for method in methods:
                    row = {"case_id": case["case_id"], "category": case["category"],
                           "method": method, "repetition": repetition}
                    try:
                        result = (evaluate_organization(db_path, case, router) if method == "RQ1" else
                                  evaluate_case(db_path, case, method, router, args.embedding == "mock"))
                        row.update(result)
                        row.setdefault("status", "captured")
                    except Exception as exc:
                        row.update(status="failed", failure=type(exc).__name__ + ": " + str(exc))
                    record(row)
    counts = {}
    for row in evidence["rows"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    evidence["summary"] = structural_summary(evidence["rows"], repeats)
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{args.set}: {len(evidence['rows'])} rows, {counts}. {output}")


if __name__ == "__main__":
    main()
