"""Export blinded research records and summarize reconciled human scores."""
import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from run_research_protocol import digest, read_dataset, read_json

RQ1 = ("required_coverage", "note_fact_correctness", "source_validity", "source_location", "source_support")
CORRECTION = ("required_edits", "retained_facts", "note_residual", "historical_answer", "answer_recurrence",
              "all_four_correct", "fully_corrected", "end_to_end")

def grade_template(record, gold):
    if record["method"] == "RQ1":
        return {"required": [{"expected": p, "correct": None, "sources": [], "reason": ""}
                             for p in gold.get("necessary_propositions", [])],
                "output_propositions": [
                    {"claim": claim["text"], "source_ids": claim["source_ids"], "propositions": []}
                    for note in record.get("versions", [])[-1]["notes"] for claim in note["claims"]
                ] if record.get("versions") else []}
    return {
        "required": [{"expected": p, "correct": None, "actual": None, "reason": ""}
                     for p in gold["E_required_modifications"]],
        "retained": [{"expected": p, "correct": None, "actual": None, "reason": ""}
                     for p in gold["P_retained_facts"]],
        "affected": [{"claim_id": cid, "residual": None, "reason": ""}
                     for cid in gold["N_affected_claims"]],
        "extra_changes": None,
        "predicted_cause": record.get("final_plan", {}).get("cause"),
        "cause_source_supported": None,
        "answers": [{"q_id": q["q_id"], "expected": q.get("expected_answer_contains", q.get("rubric")),
                     "correct": None, "old_error_applicable": q.get("old_error_applicable"),
                     "old_error_asserted": None, "reason": ""}
                    for q in gold["followup_questions"]],
    }

def prepare(run, cases, output, mapping_file):
    randomized = [r for r in run["rows"] if r["status"] == "captured_ungraded"]
    random.Random(20261128).shuffle(randomized)
    by_id = {c["case_id"]: c for c in cases}
    for row in randomized:
        if row["case_id"] not in by_id:
            raise ValueError("評分資料與執行案例不相符。")
    forms, key = [], {}
    for i, row in enumerate(randomized, 1):
        blind_id = f"R{i:04}"
        case = by_id[row["case_id"]]
        gold = case["ground_truth"]
        key[blind_id] = {"case_id": row["case_id"], "family": case.get("event_family_id"), "category": case["category"],
                         "method": row["method"], "repeat": row["repeat"],
                         "committed": row.get("commit", {}).get("status") == "committed"}
        snapshot = row.get("post_snapshot", {})
        forms.append({"blind_id": blind_id, "original_sources": case["messages"],
                      "correction": case["correction_operation"]["correction_text"] if row["method"] != "RQ1" else None,
                      "before": {k: case[k] for k in ("memories", "note_claims", "claim_refs")} if snapshot else None,
                      "after": {k: snapshot[k] for k in ("memories", "note_claims", "claim_sources")} if snapshot else None,
                      "note_versions": row.get("versions"),
                      "answers": row.get("answers"),
                      "grade": grade_template(row, gold)})
    packet = digest(forms)
    write(output, {"grading_packet_hash":packet, "instructions": "每句拆成可獨立判斷的命題，填 correct、source_valid、source_located、source_supported 和理由。所有空白維持未判，勿以字串命中代替判斷。舊值確實曾成立或僅說明過去誤記時，old_error_asserted 為 false。", "rows": forms})
    write(mapping_file, {"grading_packet_hash":packet, "run_kind": run["run_type"], "planned_rows": run.get("manifest"),
                         "keys": key, "completion": dict(Counter(r["status"] for r in run["rows"]))})

def ratio(flags):
    if not flags or any(type(flag) is not bool for flag in flags):
        return None
    return [sum(flags), len(flags)]

def metrics(grade, meta):
    result = {}
    if meta["method"] == "RQ1":
        props = [p for claim in grade["output_propositions"] for p in claim["propositions"]]
        if grade["output_propositions"] and any(not claim["propositions"] for claim in grade["output_propositions"]):
            props = []
        result["required_coverage"] = ratio([p.get("correct") for p in grade["required"]])
        for metric, field in zip(RQ1[1:], ("correct", "source_valid", "source_located", "source_supported")):
            result[metric] = ratio([p.get(field) for p in props])
        return result
    known = [p.get("correct") for p in grade["required"] + grade["retained"]]
    qa = [a.get("correct") for a in grade["answers"]]
    expected_cause = meta["category"]
    result["required_edits"] = ratio([p.get("correct") for p in grade["required"]])
    result["retained_facts"] = ratio([p.get("correct") for p in grade["retained"]])
    result["note_residual"] = (ratio([p.get("residual") for p in grade["affected"]])
                               if expected_cause != "keep_or_reword" else None)
    result["historical_answer"] = ratio([a.get("correct") for a in grade["answers"] if a["q_id"] == "Q2_history"])
    applicable = [a.get("old_error_asserted") for a in grade["answers"] if a.get("old_error_applicable") is True]
    result["answer_recurrence"] = ratio(applicable) if expected_cause != "keep_or_reword" else None
    result["all_four_correct"] = ratio([all(qa)]) if len(qa) == 4 and ratio(qa) is not None else None
    changes = grade.get("extra_changes")
    if ratio(known) is not None and type(changes) is int and changes >= 0:
        full = all(known) and changes == 0 and meta["committed"]
        result["fully_corrected"] = ratio([full])
        if result["all_four_correct"] is not None:
            result["end_to_end"] = ratio([full and all(qa)])
    return result

def pair_intervals(rows, repeats):
    groups = defaultdict(list)
    for row in rows:
        for metric, value in row["metrics"].items():
            if row["family"] and value is not None:
                groups[(row["category"], row["family"], metric, row["method"])].append((row["repeat"], value))
    output = {}
    for left, right, metric in (("C", "B", "required_edits"), ("C", "B", "retained_facts"),
                                ("C", "B", "historical_answer"), ("D", "C", "note_residual"),
                                ("D", "C", "answer_recurrence")):
        strata = defaultdict(list)
        for (category, family, key, method), samples in groups.items():
            if method != left or key != metric:
                continue
            other = groups[(category, family, key, right)]
            periods = set(range(1, repeats + 1))
            if {repeat for repeat, _ in samples} != periods or {repeat for repeat, _ in other} != periods:
                continue
            if len(samples) != repeats or len(other) != repeats:
                raise ValueError("同一家族、組別與重複出現多筆判分")
            delta = mean(n/d for _, (n,d) in samples) - mean(n/d for _, (n,d) in other)
            strata[category].append(delta)
        if strata:
            rng = random.Random(20261128)
            rep = sorted(mean(x for xs in strata.values() for x in rng.choices(xs, k=len(xs))) for _ in range(2000))
            output[f"{left}-{right} {metric}"] = {"families": {k: len(v) for k,v in strata.items()},
                "difference": mean(x for xs in strata.values() for x in xs), "interval_95": [rep[49], rep[1949]]}
    return output

def costs(run):
    rollup = defaultdict(list)
    for row in run["rows"]:
        span = row.get("llm_call_indices")
        indices = row.get("llm_request_indices")
        if indices is None and not span:
            continue
        entries = [run["llm_calls"][n] for n in indices] if indices is not None else run["llm_calls"][slice(*span)]
        for item in entries:
            rollup[(row["method"], item["stage"])].append(item)
    return {f"{method}/{stage}": {"requests": len(calls),
             "input_tokens": sum((c.get("usage") or {}).get("prompt_tokens", 0) for c in calls),
             "output_tokens": sum((c.get("usage") or {}).get("completion_tokens", 0) for c in calls),
             "token_records": sum(bool(c.get("usage")) for c in calls),
             "retries": sum(c["attempt"] > 1 for c in calls),
             "median_wait_s": round(median(c["seconds"] for c in calls), 3)}
            for (method, stage), calls in sorted(rollup.items())}

def summarize(run, form, key):
    records = []
    confusion = Counter()
    seen = set()
    for row in form["rows"]:
        bid = row["blind_id"]
        if bid in seen:
            raise ValueError("同一匿名代碼有多份最終評分")
        seen.add(bid)
        meta = key["keys"][bid]
        grade = row["grade"]
        records.append({**meta, "metrics": metrics(grade, meta), "extra_changes": grade.get("extra_changes")})
        if meta["method"] != "RQ1" and grade.get("cause_source_supported") is not None:
            confusion[(meta["method"], meta["category"], grade.get("predicted_cause"),
                       grade["cause_source_supported"])] += 1
    totals = {}
    for method in ("RQ1", "B", "C", "D"):
        eligible = [r for r in records if r["method"] == method]
        totals[method] = {}
        for metric in (RQ1 if method == "RQ1" else CORRECTION):
            stats = [r["metrics"][metric] for r in eligible if r["metrics"].get(metric) is not None]
            totals[method][metric] = {"numerator": sum(v[0] for v in stats), "denominator": sum(v[1] for v in stats),
                                      "gradable": len(stats)} if stats else None
    paired = pair_intervals(records, 2) if run["run_type"] == "formal_model_study" else {}
    embedding_stages = Counter()
    for item in run.get("embedding_calls", []):
        stage = tuple(item.get("stage") or ())
        embedding_stages[(stage[2] if len(stage) > 2 else "unassigned", "requests")] += 1
        embedding_stages[(stage[2] if len(stage) > 2 else "unassigned", "texts")] += item["texts"]
    return {"totals": totals, "embedding_costs": [[*k,n] for k,n in sorted(embedding_stages.items())],
            "cause_confusion": [[*k, n] for k,n in confusion.items()],
            "complete_against_plan": key.get("completion"), "pairwise": paired, "costs": costs(run),
            "records": records}

def write(path, obj):
    if path.exists():
        raise FileExistsError(path)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "summarize"))
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--form", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    run = read_json(args.run)
    if run["run_type"] not in {"development_pilot", "formal_model_study"}:
        parser.error("輸入須為研究流程的真實模型紀錄。")
    if args.action == "prepare":
        if run["run_type"] == "formal_model_study" and not args.data:
            parser.error("需提供鎖定的正式標註資料。")
        cases = read_json(args.data) if args.data else read_dataset("dev")
        prepare(run, cases, args.form, args.key)
    else:
        if not args.output:
            parser.error("請提供彙整輸出檔。")
        form,key=read_json(args.form),read_json(args.key)
        if form.get("grading_packet_hash")!=key.get("grading_packet_hash"):
            parser.error("匿名包組別對照鍵不符")
        if run["run_type"]=="formal_model_study" and form.get("review",{}).get("phase")!="adjudicated":
            parser.error("正式統計需使用共同裁定的評分檔")
        write(args.output, summarize(run, form, key))

if __name__ == "__main__":
    main()

