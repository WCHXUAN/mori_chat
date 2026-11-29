"""Offline corpus validation, quota estimation, and research approval locking."""
import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime, timezone, date
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from statistics import mean

from run_research_protocol import ROOT, MODEL, EMBEDDING, TEMPERATURE, DELAY, budget, digest, read_json, CATEGORIES
HOME = ROOT/"datasets"/"protocol"
FORMAL = HOME/"formal_v2.json"
EXPLORE = HOME/"exploratory_v2.json"
SCHEMES = ("36","18","12","exploratory")
QUESTION_IDS = ("Q1_current","Q2_history","Q3_retained","Q4_pending")

def cases_for(scheme, dataset=None):
    path = dataset or (EXPLORE if scheme=="exploratory" else FORMAL)
    cases=read_json(path)
    if scheme!="exploratory":
        selected=read_json(HOME/"schemes.json")[scheme]
        by_id={c["case_id"]:c for c in cases}
        return [by_id[i] for i in selected]
    return cases

def validate(cases, scheme):
    issues=[]
    def check(ok, case, reason):
        if not ok: issues.append(f"{case} {reason}")
    counts=Counter(c["category"] for c in cases)
    families=[c["event_family_id"] for c in cases]
    ids=[c["case_id"] for c in cases]
    explore=scheme=="exploratory"
    check(len(ids)==(10 if explore else int(scheme)) and len(set(ids))==len(ids),"全批","案例數或 ID 重複")
    check(len(set(families))==len(ids) and all(families),"全批","事件家族重複或缺少")
    if explore:
        check(Counter(c["memory_scale_target"] for c in cases)=={30:3,60:4,100:3},"探索","記憶配置不符")
        check(len(Counter(c["objective"] for c in cases))==5 and all(n==2 for n in Counter(c["objective"] for c in cases).values()),"探索","探索類別配置不符")
    else:
        per_cell=Counter((c["category"],c["topic_domain"]) for c in cases)
        check(all(counts[k]==int(scheme)//3 for k in CATEGORIES),"正式","三種修正原因分配不均")
        check(len(per_cell)==9 and all(n==int(scheme)//9 for n in per_cell.values()) if scheme!="12" else
              len(per_cell)==9 and all(n in (1,2) for n in per_cell.values()),"正式","主題與原因配置不符")
        check(len(set(c["event_label"] for c in cases))==len(ids),"正式","事件名稱重複")
    for c in cases:
        cid=c["case_id"]
        owner_pattern=r"X[0-9]{2}" if explore else r"F[0-9]{2}"
        check(re.fullmatch(owner_pattern,cid) is not None,cid,"案例 ID 格式不合法")
        msgs=c["messages"]; sessions=c["conversations"]; mems=c["memories"]; gold=c["ground_truth"]
        source={m["id"]:m for m in msgs if m["role"]=="user"}
        mem={m["id"]:m for m in mems}
        claims={x["claim_id"]:x for x in c["note_claims"]}
        noteids={x["note_id"] for x in c["notes"]}
        n_session=6 if explore else 3
        check(len(sessions)==n_session,cid,"會話數不符")
        check(48<=len(msgs)<=72 if explore else 18<=len(msgs)<=24,cid,"歷史長度不符")
        check(len({m["id"] for m in msgs})==len(msgs),cid,"訊息 ID 重複")
        check(all(m["session_id"] in {x["id"] for x in sessions} for m in msgs),cid,"訊息缺會話")
        for session in sessions:
            turns=sorted((m for m in msgs if m["session_id"]==session["id"]),key=lambda m:m["sent_at"])
            check((8<=len(turns)<=12 if explore else 6<=len(turns)<=8) and
                  [m["role"] for m in turns]==["user","assistant"]*(len(turns)//2),cid,"會話長度或角色順序")
            check(all(datetime.fromisoformat(m["sent_at"])>=datetime.fromisoformat(session["started_at"])
                      and m["sent_at"]<c["correction_at"] for m in turns),cid,"對話日期與修正先後不一致")
        refs=c["memory_sources"]
        check({r["memory_id"] for r in refs}==set(mem),cid,"記憶來源覆蓋不全")
        check(all(r["message_id"] in source and (not r.get("quote") or r["quote"] in source[r["message_id"]]["text"])
                  for r in refs),cid,"引用非使用者原話或引用片段不存在")
        check(all(r["memory_id"] in mem and r["claim_id"] in claims for r in c["claim_refs"])
              and all(x["note_id"] in noteids for x in claims.values()),cid,"段落或來源關係缺漏")
        target=c["correction_operation"]["target_memory_id"]; selected=c["correction_operation"]["selected_claim_id"]
        direct={r["claim_id"] for r in c["claim_refs"] if r["memory_id"]==target}
        check(2<=len(direct)<=4 and selected in direct and set(c["comparison_candidate_claim_ids"])==direct,cid,"共同修改範圍不符直接引用")
        check(all(p["source_ids"] and set(p["source_ids"])<=source.keys() and p["value"] and p["event"]
                  for p in gold["necessary_propositions"]) and bool(gold["necessary_propositions"]),cid,"RQ1 必要命題缺原話")
        q_a=gold["followup_questions"]
        check(tuple(q["q_id"] for q in q_a)==QUESTION_IDS and all(q["rubric"] and q["mode"]=="at_date"
              and date.fromisoformat(q["query_date"]) and type(q.get("old_error_applicable")) is bool for q in q_a),cid,"四題缺日期、答案或適用標記")
        check(not q_a[2]["old_error_applicable"] and not q_a[3]["old_error_applicable"],cid,"獨立與待確認題誤列為舊錯誤復現")
        check(gold["cause"]["label"]==c["category"] and set(gold["cause"]["original_sources"])<=source.keys(),cid,"原因缺來源")
        check(bool(gold["P_retained_facts"]) and not ({p["logical_id"] for p in gold["P_retained_facts"]}&
              {e["logical_id"] for e in gold["E_required_modifications"]}),cid,"E 與 P 重疊或缺 P")
        if c["category"]=="keep_or_reword":
            check(not gold["E_required_modifications"] and not gold["N_affected_claims"] and not any(
                  q["old_error_applicable"] for q in q_a),cid,"維持控制的 E、N、舊錯誤復現應不適用")
            check(set(gold["residual_rules"]["permitted_text_only_changes"]) in (set(),{selected}),cid,"控制組擴大措辭範圍")
        else:
            check(set(gold["N_affected_claims"])==direct and len(gold["E_required_modifications"])==1,
                  cid,"必要修改或殘留範圍缺漏")
            for fact in gold["E_required_modifications"]:
                check(fact["expected_subject"] and fact["expected_new_value"] and fact["effective_from"]
                      and set(fact["source_ids"])<=set(source)|{"CORRECTION"},cid,"E 缺人物、時間或支持來源")
        if explore:
            check(len(mems)==c["memory_scale_target"] and any(x["status"]=="historical" for x in mems)
                  and c["parent_development_case_id"] in {f"DEV_{i:02}" for i in range(1,13)},
                  cid,"探索家族譜系、記憶規模或歷史版本不符")
            post=c["gold_post_snapshot"]
            post_by={m["id"]:m for m in post["memories"]}
            check({r["memory_id"] for r in post["memory_sources"]}==set(post_by)
                  and {r["message_id"] for r in post["memory_sources"]}<=source.keys()|{m["id"] for m in post["added_messages"]},cid,"標準快照缺來源")
            for q in c["exploration_questions"]:
                day=q["query_date"]
                actual=[post_by[mid] for mid in q["required_version_ids"] if mid in post_by]
                check(len(actual)==len(q["required_version_ids"]) and 1<=len(actual)<=3 and
                  all(x["status"]!="corrected" and x["valid_from"]<=day and (not x["valid_to"] or day<x["valid_to"])
                      for x in actual),cid,"探索必要版本與有效日期不相容")
    return issues

def read_review(path, cases):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        indexed={}
        for row in csv.DictReader(stream):
            if row["案例"] in indexed: raise ValueError("人工驗收表有重複案號")
            indexed[row["案例"]]=row
    for case in cases:
        row=indexed.get(case["case_id"],{})
        if (row.get("家族")!=case["event_family_id"] or row.get("分類")!=case["category"] or
                any(row.get(key,"").strip().upper()!="PASS" for key in ("評分者A","評分者B","裁定"))):
            raise ValueError(f'{case["case_id"]} 缺兩位獨立驗收與最終 PASS')
    return hashlib.sha256(path.read_bytes()).hexdigest()

def artifacts():
    source=(list((ROOT/"backend").rglob("*.py")) +
            [ROOT/"scripts"/name for name in ("run_research_protocol.py","research_preflight.py",
             "score_research_protocol.py","compare_reviewers.py","build_protocol_dataset.py")] +
            [ROOT/"research_grading.html", ROOT/"docs/RESEARCH_PROTOCOL.md", ROOT/"docs/FORMAL_READY.md",
             ROOT/"requirements.txt", HOME/"schemes.json"])
    return {p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in source if p.exists()}

def make_spec(cases, scheme, args):
    dependencies={}
    for package in ("openai","groq","pydantic","jieba"):
        try: dependencies[package]=version(package)
        except PackageNotFoundError: dependencies[package]=None
    return {"scheme":scheme,"dataset_hash":digest(cases),"case_ids":[case["case_id"] for case in cases],
            "files":artifacts(),"dependencies":dependencies,"model":MODEL,"embedding":EMBEDDING,
            "dimension":3072,"temperature":TEMPERATURE,"repeats":1 if scheme=="exploratory" else 2,
            "delay_hash":digest(DELAY),"top_k":5,"rrf_k":60,"pause":args.pause,
            "llm_limit":args.llm_limit,"embedding_limit":args.embedding_limit}

def require_approved(cases, args):
    lock=read_json(args.approved_lock)
    review=read_review(args.review,cases)
    if lock.get("state")!="approved" or not lock.get("api_authorization_ref") or not lock.get("billing_project_label"):
        raise ValueError("缺少簽核與指定 Gemini 專案")
    if lock.get("review_sha256")!=review or lock.get("spec")!=make_spec(cases,args.scheme,args):
        raise ValueError("正式資料、程式設定、審查表或額度與鎖定版本不符")
    if not args.api_authorization or args.api_authorization!=lock["api_authorization_ref"]:
        raise ValueError("缺少本次 API 授權代號")
    if args.scheme in ("18","12") and not lock.get("teacher_ref"):
        raise ValueError("縮減方案缺教師同意")
    return lock

def estimate(cases, scheme, args):
    pilot=read_json(ROOT/"research_results/protocol_pilot_20261128.json")
    by={}
    for item in pilot["llm_calls"]:
        if item.get("usage"):
            by.setdefault(item["stage"],[]).append(item)
    n=len(cases)
    if scheme=="exploratory":
        each={"correction_plan":n,"direct_dependency_check":n,"followup":n*2}
        vectors_max=5*n
        vector_texts=sum(len(c["memories"])+len(c["gold_post_snapshot"]["memories"])+3 for c in cases)
    else:
        each={"rq1_extraction":6*n,"rq1_notes":6*n,"correction_plan":6*n,"direct_dependency_check":2*n,"followup":24*n}
        vectors_max=11*n
        vector_texts=13*n
    # Allow a wider initial-user corpus and longer task instructions via per-stage headroom.
    tokens_in=round(sum(v*mean(t["usage"].get("prompt_tokens") or 0 for t in by[k]) for k,v in each.items()))
    tokens_out=round(sum(v*mean(t["usage"].get("completion_tokens") or 0 for t in by[k]) for k,v in each.items()))
    sec=sum(v*mean(t["seconds"] for t in by[k]) for k,v in each.items())
    calls=sum(each.values())
    tok_embed=vector_texts*96
    price=lambda inp,out,emb: round((.30*inp+2.50*out+.15*emb)/1_000_000,2)
    # Headroom for newly visible follow-up sources and longer formal histories.
    planning_input = round(tokens_in * 1.8)
    result={"generation_calls":calls,"embedding_http_cap":vectors_max,"embedded_text_cap":vector_texts,
            "input_tokens_pilot_scaled":tokens_in,"output_tokens_pilot_scaled":tokens_out,
            "input_planning":planning_input,"output_planning":round(tokens_out*1.5),"embedding_tokens_assumed":tok_embed,
            "base_usd":price(tokens_in,tokens_out,tok_embed),"planning_usd":price(planning_input,tokens_out*1.5,tok_embed),
            "serial_minutes_base":round((sec+args.pause*(calls-1)+.4*vectors_max)/60),
            "serial_minutes_headroom":round((sec*1.5+args.pause*(calls-1)+2*vectors_max)/60)}
    if args.rpm and args.tpm and args.rpd:
        result["quota_lower_bound_minutes"]=math.ceil(max(calls/args.rpm,result["input_planning"]/args.tpm))
        result["quota_reset_windows_min"]=math.ceil(calls/args.rpd)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("audit","estimate","draft","approve"))
    p.add_argument("--scheme",choices=SCHEMES,default="36")
    p.add_argument("--dataset",type=Path)
    p.add_argument("--output",type=Path)
    p.add_argument("--review",type=Path)
    p.add_argument("--reviewer-a")
    p.add_argument("--reviewer-b")
    p.add_argument("--api-authorization")
    p.add_argument("--billing-project-label")
    p.add_argument("--teacher-ref")
    p.add_argument("--pause",type=float,default=5)
    p.add_argument("--llm-limit",type=int)
    p.add_argument("--embedding-limit",type=int)
    for limit in ("rpm","tpm","rpd"):
        p.add_argument("--"+limit,type=int)
    args=p.parse_args()
    cases=cases_for(args.scheme,args.dataset)
    issues=validate(cases,args.scheme)
    report={"scheme":args.scheme,"cases":len(cases),"issues":issues}
    cost=estimate(cases,args.scheme,args)
    if args.action in ("audit","estimate"):
        print(json.dumps(report if args.action=="audit" else cost,ensure_ascii=False,indent=2))
        if issues: raise SystemExit(1)
        return
    if issues or not args.output:
        p.error(f"資料未通過或缺少新輸出路徑：{issues}")
    if args.llm_limit is None: args.llm_limit=cost["generation_calls"]
    if args.embedding_limit is None: args.embedding_limit=cost["embedding_http_cap"]
    if args.pause<0 or args.llm_limit<1 or args.embedding_limit<1:
        p.error("呼叫上限與間隔不合法")
    lock={"state":"review_pending","spec":make_spec(cases,args.scheme,args),"estimate":cost}
    if args.action=="approve":
        if (not args.review or not args.reviewer_a or not args.reviewer_b or args.reviewer_a==args.reviewer_b
            or not args.api_authorization or not args.billing_project_label or
            (args.scheme in ("18","12") and not args.teacher_ref)):
            p.error("必須提供兩名審查者、驗收表、API 核准代號與專案；縮減方案另需教師確認參照")
        lock.update(state="approved",review_sha256=read_review(args.review,cases),
                    reviewers=[args.reviewer_a,args.reviewer_b],api_authorization_ref=args.api_authorization,
                    billing_project_label=args.billing_project_label,teacher_ref=args.teacher_ref,
                    locked_at=datetime.now(timezone.utc).isoformat())
    with args.output.open("x",encoding="utf-8") as file:
        json.dump(lock,file,ensure_ascii=False,indent=2)
if __name__=="__main__":
    main()

