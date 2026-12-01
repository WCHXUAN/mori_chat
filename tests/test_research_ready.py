import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Command-line research modules import each other as siblings.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import run_research_protocol as run
from compare_reviewers import compare
from research_preflight import cases_for, validate

class ResearchReadyTests(unittest.TestCase):
    def test_common_payload_withholds_direct_refs_and_followup_can_observe_residue(self):
        case = cases_for("36")[0]
        common = run.model_evidence(run.shared_evidence(case))
        self.assertEqual(set(common) & {"ground_truth", "editable_claim_ids", "claim_refs"}, set())
        claim = case["note_claims"][0]
        payload = {"query_date": "2026-12-31", "retrieved_memories": [],
                   "retrieved_notes": [{"claim_id": claim["claim_id"], "sentence": claim["sentence"]}]}
        snapshot = {"memories": [], "claim_sources": []}
        self.assertEqual(run.scope_followup(payload, case, snapshot)["retrieved_notes"][0]["claim_id"], claim["claim_id"])

    def test_four_candidate_schemes_are_valid_and_controls_are_balanced(self):
        formal=cases_for("36")
        families={case["event_family_id"] for case in formal}
        for scheme in ("36","18","12","exploratory"):
            cases=cases_for(scheme)
            self.assertEqual(validate(cases,scheme),[])
            if scheme!="exploratory":
                from collections import Counter
                self.assertEqual(Counter(case["ground_truth"]["cause"]["expected_operation"] for case in cases
                    if case["category"]=="keep_or_reword"),{"keep":int(scheme)//6,"reword":int(scheme)//6})
            else:
                self.assertTrue(families.isdisjoint(case["event_family_id"] for case in cases))

    def test_request_journal_recovers_success_after_crash_and_separates_repeat_and_group(self):
        calls=[]
        response=SimpleNamespace(model="fixed",choices=[SimpleNamespace(finish_reason="stop",
            message=SimpleNamespace(content="answer"))],usage=None)
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kw: (calls.append(kw), response)[1])))
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ,{"GROQ_API_KEY":"offline"}), patch("openai.OpenAI",return_value=client):
            path=Path(root)/"ledger.json"
            model=run.Model(10,0)
            model.scope=("F01",1,"B")
            model.save=lambda: path.write_text(json.dumps(model.calls))
            self.assertEqual(model("followup/Q1","question",{"data":1}),"answer")
            restarted=run.Model(10,0); restarted.calls=json.loads(path.read_text())
            restarted.scope=("F01",1,"B")
            self.assertEqual(restarted("followup/Q1","question",{"data":1}),"answer")
            self.assertEqual(len(calls),1)
            with self.assertRaisesRegex(RuntimeError,"已改變"):
                restarted("followup/Q1","question",{"data":2})
            restarted("followup/Q2","question",{"data":1})
            restarted.scope=("F01",2,"B")
            restarted("followup/Q1","question",{"data":1})
            restarted.scope=("F01",1,"C")
            restarted("followup/Q1","question",{"data":1})
            self.assertEqual(len(calls),4)

    def test_unknown_remote_outcome_is_not_resent(self):
        with patch.dict(os.environ,{"GROQ_API_KEY":"offline"}), patch("openai.OpenAI") as factory:
            model=run.Model(10,0); model.scope=("F01",1,"D")
            model.calls=[{"key":["F01",1,"D","followup/Q2"],"state":"pending",
                          "input_hash":run.digest([run.MODEL,run.TEMPERATURE,3000,"question",{}])}]
            with self.assertRaisesRegex(RuntimeError,"無法確認"):
                model("followup/Q2","question",{})
            factory.return_value.chat.completions.create.assert_not_called()

    def test_vector_cache_survives_reopen_and_preserves_batch_order(self):
        seen=[]
        def provider(text):
            seen.append(text)
            return [1. if text=="a" else 2.]*1024
        with tempfile.TemporaryDirectory() as root:
            result={"embedding_calls":[]}
            model=SimpleNamespace(save=lambda:None,stop=False)
            db=Path(root)/"vectors.db"
            first=run.embedding_meter(provider,result,model,20,db,"ollama:bge-m3","test-digest")
            self.assertEqual([first(t)[0] for t in ("a","b","a")],[1,2,1])
            second=run.embedding_meter(provider,result,model,20,db,"ollama:bge-m3","test-digest")
            self.assertEqual(second("b")[0],2)
            self.assertEqual(seen,["a","b"])
            self.assertEqual(len(result["embedding_calls"]),2)
            changed=run.embedding_meter(provider,result,model,20,db,"ollama:bge-m3","new-digest")
            self.assertEqual(changed("b")[0],2)
            self.assertEqual(seen,["a","b","b"])

    def test_interrupted_trial_recovers_persisted_commit_skips_prior_answers(self):
        from backend.services import import_case_to_db
        from backend.database import get_connection
        case=next(c for c in cases_for("36") if c["category"]=="state_change")
        evidence=run.shared_evidence(case)
        m=evidence["target_memory"]; expected=case["ground_truth"]["E_required_modifications"][0]
        plan={"operation":"successor","cause":"state_change","reason":"離線替身",
              "subject":expected["expected_subject"],"value":expected["expected_new_value"],
              "valid_from":expected["effective_from"],"source_ids":["CORRECTION"],
              "claims":[{"claim_id":cid,"decision":"rewrite","reference":"updated","sentence":"替身文字"}
                       for cid in evidence["editable_claim_ids"]]}
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ,{"EMBEDDING_PROVIDER":"mock"}):
            folder=Path(root); shared=folder/"shared.db"; delayed=folder/"delayed.db"; progress=folder/"row.json"
            run.new_db(shared); import_case_to_db(str(shared),run.USER,case)
            row={}; generations=[]
            def model(stage,*args,**kwargs):
                generations.append(stage)
                return json.dumps(plan)
            seen=[]
            def first_followup(db,question,*args):
                self.assertEqual(hashlib_file(db),hashlib_file(delayed))
                seen.append(question["q_id"])
                if len(seen)==2: raise KeyboardInterrupt
                return {"answer":"completed"}
            def save(): progress.write_text(json.dumps(row, ensure_ascii=False),encoding="utf-8")
            with patch.object(run,"followup",first_followup):
                with self.assertRaises(KeyboardInterrupt):
                    run.run_trial(case,"B",shared,folder,model,row,save,delayed)
            row=json.loads(progress.read_text(encoding="utf-8"))
            self.assertEqual(list(row["answers"]),["Q1_current"])
            with patch.object(run,"followup",side_effect=lambda db,q,*args: (
                    seen.append(q["q_id"]),{"answer":"next"})[1]):
                run.run_trial(case,"B",shared,folder,model,row,save,delayed)
            self.assertEqual(generations,["correction_plan"])
            self.assertEqual(seen,["Q1_current","Q2_history","Q2_history","Q3_retained","Q4_pending"])
            self.assertEqual(row["status"],"captured_ungraded")
            with get_connection(str(delayed)) as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM revisions").fetchone()[0],1)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM messages WHERE session_id='study:fixed-delay'").fetchone()[0],10)
                self.assertGreater(con.execute("SELECT MIN(sent_at) FROM messages WHERE session_id='study:fixed-delay'").fetchone()[0],
                                   case["correction_at"])

    def test_two_independent_reviewer_exports_report_disagreements(self):
        def form(alias, bit):
            return {"grading_packet_hash":"paper","review":{"alias":alias,"phase":"independent"},
                    "rows":[{"blind_id":"R0001","grade":{"required":[{"correct":bit}]}}]}
        out=compare(form("A",True),form("B",False))
        self.assertEqual(len(out["discrepancies_or_missing"]),1)
        self.assertEqual(out["fields"]["required/correct"]["agreement"],0)
        with self.assertRaises(ValueError):
            compare(form("A",True),form("A",False))

def hashlib_file(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

