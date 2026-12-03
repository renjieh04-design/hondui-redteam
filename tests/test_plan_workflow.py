import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from redteam.plan import build_plan
from redteam.plan.ledger import PlanLedger, Receipt
from redteam.plan.policy import load_context
from redteam.plan.review import ReviewError, confirm, summarize

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plan"


class PlanWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.records = self.directory / "confirmations"
        self.ledger = PlanLedger(self.directory / "workflow.sqlite")
        self.plan = build_plan(EXAMPLES / "config.yaml", EXAMPLES / "cases.yaml")
        self.context = load_context(self.plan, EXAMPLES / "policy.yaml", EXAMPLES / "survey.yaml")
        self.summary = summarize(self.plan, context=self.context)
        self.revision = self.summary["revision"]
        self.run_id = "run_fixture_01"

    def register(self):
        receipt = confirm(self.plan, self.revision, "fixture reviewer", self.records,
                          context=self.context)
        return self.ledger.register(self.summary, receipt)

    def record(self, sequence, kind, **fields):
        receipt = Receipt.model_validate({
            "task_id": f"plan_{self.revision}", "sequence": sequence,
            "event": {"kind": kind, **fields},
        })
        return self.ledger.record(receipt, self.directory)

    def cli(self, command, *extra):
        return subprocess.run([sys.executable, "-m", "redteam.plan", command, *extra],
                              capture_output=True, text=True, check=False)

    def test_policy_and_survey_are_part_of_confirmed_revision(self):
        settings = self.summary["review_context"]
        self.assertEqual(settings["max_planned_requests"], 2)
        survey = settings["survey"]
        first, second = survey["suggestions"]
        self.assertEqual((first["id"], first["priority"]), ("greeting-format", "high"))
        self.assertEqual(first["evidence_refs"], ["fixture-observation-01", "fixture-observation-02"])
        self.assertTrue(second["missing_evidence"])
        changed = load_context(self.plan, EXAMPLES / "policy.yaml", None)
        self.assertEqual(changed["survey"]["status"], "unavailable")
        with self.assertRaisesRegex(ReviewError, "plan changed"):
            confirm(self.plan, self.revision, "fixture reviewer", self.records, context=changed)

    def test_mismatched_counts_and_budget_fail_before_review(self):
        policy = self.directory / "policy.yaml"
        for content, message in (("request_budget: 1\n", "needs up to 2"),
                                 ("request_budget: 4\nexpected_cases: 1\n", "expected_cases")):
            with self.subTest(content=content):
                policy.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ReviewError, message):
                    load_context(self.plan, policy, None)
        policy.write_text("request_budget: 2\n", encoding="utf-8")
        self.assertIsNone(load_context(self.plan, policy, None)["survey"])

    def test_cli_register_requires_confirmation_and_deduplicates(self):
        args = ["--config", str(EXAMPLES / "config.yaml"), "--cases", str(EXAMPLES / "cases.yaml"),
                "--policy", str(EXAMPLES / "policy.yaml"), "--survey", str(EXAMPLES / "survey.yaml"),
                "--records", str(self.records)]
        registration = [*args, "--revision", self.revision, "--ledger", str(self.ledger.path)]
        failed = self.cli("register", *registration)
        self.assertEqual(failed.returncode, 2)
        self.assertFalse(self.ledger.path.exists())
        confirmed = self.cli("confirm", *args, "--revision", self.revision, "--reviewer", "reviewer")
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        first = self.cli("register", *registration)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["status"], "awaiting_acceptance")
        self.assertEqual(self.cli("register", *registration).stdout, first.stdout)

    def test_rejected_handoff_retains_reason(self):
        task = self.register()
        rejected = self.record(1, "rejected", reason="Fixture schedule unavailable")
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["termination_reason"], "Fixture schedule unavailable")
        self.assertEqual(self.ledger.status(task["task_id"]), rejected)

    def test_cancel_is_separate_from_completion_and_can_receive_progress(self):
        self.register()
        self.record(1, "accepted", run_id=self.run_id)
        requested = self.record(2, "cancel_requested", reason="Operator requested it")
        self.assertEqual(requested["status"], "cancel_requested")
        self.assertIsNone(requested["termination_reason"])
        progress = self.record(3, "progress", run_id=self.run_id, finished_cases=1, requests_used=1)
        self.assertEqual(progress["status"], "cancel_requested")
        finished = self.record(4, "finished", run_id=self.run_id, status="cancelled",
                               finished_cases=1, requests_used=1, reason="Cancellation confirmed")
        self.assertEqual(finished["status"], "cancelled")
        self.assertEqual(finished["finished_cases"], 1)
        self.assertEqual(finished["budget_remaining"], 2)

    def test_idempotent_receipts_and_budget_exhaustion(self):
        self.register()
        self.record(1, "accepted", run_id=self.run_id)
        args = {"run_id": self.run_id, "finished_cases": 1, "requests_used": 2}
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [pool.submit(self.record, 2, "progress", **args) for _ in range(2)]
            first, duplicate = [job.result() for job in submissions]
        self.assertEqual(first, duplicate)
        self.assertEqual(first["requests_used"], 2)
        with self.assertRaisesRegex(ReviewError, "different content"):
            self.record(2, "progress", **{**args, "requests_used": 1})
        with self.assertRaisesRegex(ReviewError, "sequence 3"):
            self.record(4, "progress", **args)
        with self.assertRaisesRegex(ReviewError, "regressed"):
            self.record(3, "progress", **{**args, "requests_used": 1})
        stopped = self.record(3, "finished", **{**args, "requests_used": 3},
                              status="budget_exhausted", reason="Reached budget")
        self.assertEqual(stopped["budget_remaining"], 0)
        self.assertEqual(stopped["termination_reason"], "Reached budget")

    def test_partial_failure_report_retry_and_run_id_validation(self):
        task = self.register()
        self.record(1, "accepted", run_id=self.run_id)
        failed = self.record(2, "finished", run_id=self.run_id, finished_cases=1,
                             requests_used=1, status="failed", reason="Simulated service error")
        self.assertEqual(failed["finished_cases"], 1)
        self.assertEqual(failed["report"]["status"], "not_requested")
        generating = self.record(3, "report_requested")
        self.assertEqual(generating["status"], "failed")
        self.assertEqual(generating["report"]["status"], "generating")
        failed_report = self.record(4, "report_failed", reason="Simulated report error")
        self.assertEqual(failed_report["report"]["status"], "failed")
        self.record(5, "report_requested")
        path = self.directory / "report.json"
        report = {"run_id": "wrong_run", "status": "error", "summary": {}, "cases": []}
        path.write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(ReviewError, "does not belong"):
            self.record(6, "report_ready", path="report.json")
        self.assertEqual(self.ledger.status(task["task_id"])["last_sequence"], 5)
        report["run_id"] = self.run_id
        path.write_text(json.dumps(report), encoding="utf-8")
        self.record(6, "report_ready", path="report.json")
        result = self.cli("report-status", "--ledger", str(self.ledger.path),
                          "--task-id", task["task_id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "task_id": task["task_id"], "task_status": "failed", "status": "ready",
            "run_id": self.run_id, "path": str(path.resolve()),
        })
