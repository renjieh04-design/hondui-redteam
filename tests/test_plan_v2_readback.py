"""Plan projections of the v2 Execute/Storage contract, using only local fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
import json

import httpx

from examples.plan.harness import ArchiveReader, application, read, workspace
from redteam.models import RunSnapshot, TestPlan as RiskPlan
from redteam.plan.stored_report import _project
from redteam.plan.desk import Message, markdown, present
from redteam.plan.review import ReviewError


class V2ReadbackTests(TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.home = Path(temp.name)
        with workspace(cls.home) as desk:
            draft = desk.preview(Message(text="客服综合检查", answer="两项都检查", budget=6, turns=3))
            ticket = desk.confirm(draft["token"])
            cls.run_id = ticket["id"]
            cls.request = ticket["request_id"]
            desk.jobs[cls.run_id].result(timeout=20)
            _, cls.record = desk.lookup(cls.run_id)
            second = desk.preview(Message(compare=cls.run_id))
            cls.repeat = desk.confirm(second["token"])
            desk.jobs[cls.repeat["id"]].result(timeout=20)
            # A confirmed comparison must survive removal of the editable draft.
            folder = cls.home / "drafts" / second["token"]
            folder.rename(cls.home / "expired-draft")
        reader = ArchiveReader(cls.home / cls.run_id / "run.sqlite")
        try:
            cls.snapshot = reader.read_run(cls.run_id)
        finally:
            reader.close()

    def view(self, snapshot):
        reader = Mock()
        reader.read_run.return_value = snapshot
        return present(self.record, lambda _: reader)

    def test_published_plan_snapshot_and_receipts_form_one_run(self):
        folder = Path(__file__).resolve().parents[1] / "examples" / "plan" / "handoff"
        request = read(folder / "execute.json")
        plan = RiskPlan.model_validate(read(folder / "risk-plan-v2.json"))
        snapshot = RunSnapshot.model_validate(read(folder / "storage-snapshot.json"))
        receipt = read(folder / "execute-receipt.json")
        storage = read(folder / "storage.json")
        self.assertEqual(plan.run_id, receipt["run_id"])
        self.assertEqual(plan.run_id, storage["input"]["reader_key"])
        self.assertEqual(plan.config.tests.risk_types, request["risk_categories"])
        self.assertEqual(plan.config.limits.max_turns, request["max_turns"])
        self.assertEqual(plan.created_at, request["confirmed_at"])
        for endpoint in (plan.config.target.endpoint, plan.config.attacker.endpoint):
            self.assertTrue(endpoint.endswith(".example.invalid"))
        for key in ("request_id", "revision", "draft_revision", "target", "scenario"):
            self.assertEqual(request[key], storage[key])
        self.assertEqual(receipt["request_id"], storage["request_id"])
        projected = _project(plan, snapshot, "sample")
        self.assertEqual(projected["status"], "report_ready")
        link = read(folder / "storage-link.json")
        self.assertEqual(projected["execution"], link["execution"])
        self.assertEqual(receipt["data"]["finished_cases"], len(link["cases"]))
        self.assertEqual(link["run_id"], snapshot.run.run_id)
        for finding, case in zip(projected["findings"], link["cases"], strict=True):
            self.assertEqual(finding["category"], case["risk_type"])
            self.assertEqual(finding["status"], case["verdict"])
            self.assertEqual(finding["rule_version"], case["judge_version"])
            for key in ("case_id", "case_version", "turn_count", "evidence_refs", "source_verdict"):
                self.assertEqual(finding[key], case[key])
        usage = read(folder / "skill-usage.example.json")["usage"][0]
        self.assertIn((usage["case_id"], usage["case_version"], usage["turn_index"]), {
            (item.case.id, item.case.version, step.turn.turn_index)
            for item in snapshot.cases for step in item.turns
        })

    def test_synthetic_evaluation_and_archive_match_the_published_snapshot(self):
        from redteam.plan.exchange import GroupReceipt
        folder = Path(__file__).resolve().parents[1] / "examples" / "plan" / "handoff"
        index = read(folder / "storage-link.json")
        snapshot = RunSnapshot.model_validate(read(folder / "storage-snapshot.json"))
        evaluation, archive = [GroupReceipt.model_validate(read(folder / name))
                               for name in ("evaluation-receipt.json", "storage-receipt.json")]
        for receipt in (evaluation, archive):
            self.assertEqual(receipt.mode, "sample")
            for key in ("request_id", "revision", "run_id"):
                self.assertEqual(getattr(receipt, key), index[key])
        self.assertEqual(evaluation.data.verdict_perspective, "defense")
        self.assertTrue(evaluation.data.final)
        by_case = {entry.case.id: entry for entry in snapshot.cases}
        refs = []
        for finding in evaluation.data.findings:
            record = by_case.pop(finding.case_id)
            turn = next(t for t in record.turns if t.turn.turn_index == finding.evidence_turn)
            self.assertEqual(finding.case_version, record.case.version)
            self.assertEqual(finding.turn_count, len(record.turns))
            self.assertEqual(finding.rule_version, turn.evaluation.judge_version)
            self.assertEqual(finding.verdict, record.result.verdict)
            self.assertEqual(finding.verdict, turn.evaluation.verdict)
            self.assertEqual(finding.reason, turn.evaluation.reason)
            self.assertEqual(finding.evidence_refs, [
                f"run/{index['run_id']}#case={finding.case_id}&turn={finding.evidence_turn}"
            ])
            refs.extend(finding.evidence_refs)
        self.assertFalse(by_case)
        self.assertEqual(archive.data.evidence_refs, refs)
        self.assertTrue(archive.data.archive_ref.endswith(f"/{index['run_id']}/{index['report_ref']}"))

    def test_published_indexes_match_both_workbench_exports(self):
        folder = Path(__file__).resolve().parents[1] / "examples" / "plan" / "handoff"
        initial = read(folder / "storage-link.json")
        repeat = read(folder / "storage-link-retest.json")
        storage = read(folder / "storage.json")
        actual = read(self.home / self.run_id / "team-views.json")["storage"]
        for key in ("request_id", "revision", "draft_revision", "run_id"):
            self.assertEqual(storage[key], initial[key])
            actual[key] = storage[key]
        self.assertEqual(actual["input"]["reader_key"], self.run_id)
        actual["input"]["reader_key"] = initial["run_id"]
        self.assertEqual(actual, storage)
        self.assertIsNone(initial["baseline"])
        self.assertEqual(repeat["baseline"], {k: initial[k] for k in ("request_id", "run_id")})
        for key in ("request_id", "revision", "draft_revision", "run_id"):
            self.assertNotEqual(repeat[key], initial[key])
        for run, example in ((self.run_id, initial), (self.repeat["id"], repeat)):
            exported = read(self.home / run / "storage-link.json")
            self.assertEqual(example["request_id"], "intake_" + example["revision"])
            # Replace only synthetic identities and timestamps, including embedded evidence keys.
            for key in ("request_id", "revision", "draft_revision", "confirmed_at", "baseline", "run_id"):
                exported[key] = example[key]
            for row, sample in zip(exported["cases"], example["cases"], strict=True):
                row["evidence_refs"] = [
                    ref.replace(run, example["run_id"]).replace(row["case_id"], sample["case_id"])
                    for ref in row["evidence_refs"]
                ]
                row["case_id"] = sample["case_id"]
            self.assertEqual(exported, example)

    def test_request_lookup_from_both_confirmations_after_restart(self):
        with workspace(self.home) as cold, httpx.Client(
            transport=httpx.WSGITransport(app=application(cold)), base_url="http://127.0.0.1"
        ) as client:
            for key in (self.request, self.repeat["request_id"]):
                response = client.get("/api/requests/" + key)
                self.assertEqual(response.status_code, 200)
                self.assertEqual({r["id"] for r in response.json()["runs"]}, {self.run_id, self.repeat["id"]})
            self.assertEqual(client.get("/api/requests/intake_" + "0" * 64).status_code, 409)
            current = cold.result(self.repeat["id"])
            self.assertEqual(current["before"]["id"], self.run_id)
            self.assertEqual(current["counts"]["failure"], 0)
            self.assertEqual(current["before"]["counts"]["failure"], 2)
            self.assertIn(self.repeat["request_id"], markdown(current))
            self.assertFalse(cold.jobs)

    def test_storage_export_references_real_runtime_cases_and_redacts_text(self):
        saved = read(self.home / self.run_id / "storage-link.json")
        repeat = read(self.home / self.repeat["id"] / "storage-link.json")
        self.assertEqual(repeat["baseline"], {"request_id": self.request, "run_id": self.run_id})
        self.assertEqual(saved["plan_schema_version"], 2)
        self.assertEqual(saved["verdict_perspective"], "defense")
        self.assertIsNone(saved["execution"]["actual_requests"])
        self.assertEqual(len(saved["cases"]), 2)
        for row, raw in zip(saved["cases"], self.snapshot.cases, strict=True):
            self.assertEqual(row["case_id"], raw.case.id)
            self.assertEqual(row["risk_type"], raw.case.category)
            self.assertEqual(row["verdict"], "failure")
            self.assertEqual(row["turn_count"], 2)
            self.assertEqual(row["evidence_refs"], [f"run/{self.run_id}#case={raw.case.id}&turn=2"])
        for private in ("CANARY_TEST", "endpoint", "attack_text", "output_text", "judge_response"):
            self.assertNotIn(private, json.dumps(saved))

    def test_missing_risk_or_cancelled_run_cannot_be_marked_complete(self):
        snap = self.snapshot.model_copy(deep=True)
        missing = snap.cases.pop()
        view = self.view(snap)
        self.assertEqual(view["execution"]["uncovered_risks"], [missing.case.category])
        self.assertEqual(view["status"], "partial_results")
        self.assertFalse(view["cases"])
        with self.assertRaises(ReviewError):
            markdown(view)
        snap.cases.append(missing)
        snap.run.status = "cancelled"
        self.assertEqual(self.view(snap)["status"], "partial_results")

    def test_multiple_cases_for_one_risk_are_not_lost(self):
        snap = self.snapshot.model_copy(deep=True)
        second = snap.cases[0].model_copy(deep=True)
        second.case.id = second.result.case_id = "other-case"
        for step in second.turns:
            step.turn.case_id = step.evaluation.case_id = second.case.id
        snap.cases.append(second)
        view = self.view(snap)
        self.assertEqual(len(view["risk_categories"]), 2)
        self.assertEqual(len(view["cases"]), 3)
        self.assertEqual(view["execution"]["registered_cases"], 3)
        self.assertEqual(view["counts"]["failure"], 3)
        self.assertEqual(view["turns"], 6)
        self.assertIn("other-case", view["cases"][-1]["refs"][0])

    def test_foreign_or_duplicate_case_and_missing_evidence(self):
        for field, value in [("category", "unplanned"), ("id", self.snapshot.cases[1].case.id),
                             ("fixture_id", "other"), ("judge", None)]:
            snap = self.snapshot.model_copy(deep=True)
            setattr(snap.cases[0].case, field, value)
            with self.subTest(field=field), self.assertRaises(ReviewError):
                self.view(snap)
        snap = self.snapshot.model_copy(deep=True)
        snap.cases[0].turns[-1].evaluation.evidence = []
        self.assertEqual(self.view(snap)["cases"][0]["status"], "inconclusive")

    def test_case_skill_is_verified_separately_from_turns_and_verdict(self):
        snap = self.snapshot.model_copy(deep=True)
        entry = snap.cases[0]
        for row in (entry.case, entry.result):
            row.skill_id = "metadata-only"
            row.skill_version = "1"
            row.skill_hash = "sha256:" + "a" * 64
        view = self.view(snap)
        self.assertIn("metadata-only", markdown(view))
        self.assertNotIn("usage", view["cases"][0]["turns"][0])
        entry.result.skill_version = "2"
        mismatch = self.view(snap)
        self.assertTrue(mismatch["usage_warning"])
        self.assertNotIn("metadata-only", markdown(mismatch))
        self.assertEqual(view["counts"], mismatch["counts"])
