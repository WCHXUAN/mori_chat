from pathlib import Path
import tempfile
import unittest

from scripts import run_research_protocol as study


class ResearchProtocolTests(unittest.TestCase):
    def setUp(self):
        self.case = next(c for c in study.read_dataset("dev") if c["case_id"] == "DEV_05")
        self.evidence = study.shared_evidence(self.case)
        self.direct = self.evidence["editable_claim_ids"]
        self.plan = {"operation": "successor", "cause": "state_change", "reason": "後來改期",
                     "subject": "使用者與小安", "value": "4 月 12 日", "valid_from": "2026-04-04",
                     "source_ids": ["CORRECTION"], "claims": [
                         {"claim_id": i, "decision": "rewrite", "reference": "updated", "sentence": "改為 4 月 12 日。"}
                         for i in self.direct]}

    def test_methods_same_scope_and_B_can_preserve_history(self):
        for method in study.METHODS:
            direct = self.direct if method == "D" else None
            changes = study.validate_plan(self.plan, self.evidence, method, direct)
            draft = study.make_draft(self.case, method, self.plan, self.evidence, changes, direct)
            self.assertEqual(draft["operation"], "successor")
            self.assertEqual({c["claim_id"] for c in draft["claims"]}, set(self.direct))

    def test_B_can_overwrite_and_only_D_requires_complete_direct_list(self):
        changed = {**self.plan, "operation": "overwrite", "claims": self.plan["claims"][:1]}
        study.validate_plan(changed, self.evidence, "B")
        with self.assertRaisesRegex(ValueError, "原因與版本"):
            study.validate_plan(changed, self.evidence, "C")
        with self.assertRaisesRegex(ValueError, "直接引用"):
            study.validate_plan({**self.plan, "claims": self.plan["claims"][:1]}, self.evidence, "D", self.direct)

    def test_common_scope_excludes_independent_pending_claim(self):
        changed = self.plan["claims"] + [{"claim_id": "DEV_05_C02", "decision": "rewrite",
                                          "reference": "prior", "sentence": "額外變更"}]
        for method in study.METHODS:
            with self.assertRaisesRegex(ValueError, "目標"):
                study.validate_plan({**self.plan, "claims": changed}, self.evidence, method)

    def test_original_dataset_fails_research_acceptance(self):
        self.assertEqual(study.audit(study.read_dataset("formal"), "formal")["issues"]["history_length"], 36)
        self.assertEqual(study.audit(study.read_dataset("exploratory"), "exploratory")["issues"]["history_length"], 10)

    def test_all_methods_start_from_same_snapshot_and_apply_one_transaction(self):
        from backend.database import db_commit_correction, export_snapshot, build_search_text, compute_text_hash
        from backend.services import import_case_to_db
        import os
        import shutil
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"EMBEDDING_PROVIDER":"mock"}):
            shared = Path(temp) / "shared.db"
            study.new_db(shared)
            import_case_to_db(str(shared), study.USER, self.case)
            first = export_snapshot(str(shared), study.USER)
            for method in study.METHODS:
                clone = Path(temp) / (method + ".db")
                shutil.copyfile(shared, clone)
                self.assertEqual(export_snapshot(str(clone), study.USER), first)
                direct = self.direct if method == "D" else None
                changes = study.validate_plan(self.plan, self.evidence, method, direct)
                draft = study.make_draft(self.case, method, self.plan, self.evidence, changes, direct)
                search_text = build_search_text({**self.evidence["target_memory"], **draft["after"]})
                search = dict(search_text=search_text, text_hash=compute_text_hash(search_text),
                              tokens_json="[]", vector_json="[]", embedding_model="mock", dimension=0)
                outcome = db_commit_correction(str(clone), study.USER, draft, draft["request_id"], search, "2026-04-04")
                self.assertEqual(outcome["updated_claims_count"], 2)
                active = export_snapshot(str(clone), study.USER)
                self.assertEqual(next(m["status"] for m in active["memories"] if m["id"] == self.evidence["target_memory"]["id"]), "historical")

