import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from redteam.plan import build_plan
from redteam.plan.followup import ArchivedRun, NotesReview, compare_runs, review_notes
from redteam.plan.intake import prepare_draft
from redteam.plan.intake_ui import application
from redteam.plan.ledger import PlanLedger, Receipt
from redteam.plan.policy import load_context
from redteam.plan.resources import EvidenceSample, Resources, evidence_check, load_resources, review_resources
from redteam.plan.review import ReviewError, confirm, summarize

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plan"


def read(path):
    return yaml.safe_load((EXAMPLES / path).read_text(encoding="utf-8"))


def request(app, path, data=None):
    uri, _, query = path.partition("?")
    body = b"" if data is None else json.dumps(data).encode()
    result = []
    chunks = app({"REQUEST_METHOD": "GET" if data is None else "POST", "PATH_INFO": uri,
                  "QUERY_STRING": query, "CONTENT_LENGTH": str(len(body)),
                  "CONTENT_TYPE": "application/json", "wsgi.input": io.BytesIO(body)},
                 lambda status, headers: result.append(status))
    value = b"".join(chunks)
    return int(result[0].split()[0]), value if uri == "/" else json.loads(value)


class PlanResourceTests(unittest.TestCase):
    def setUp(self):
        self.input = read("intake/resources.yaml")
        self.resources = Resources.model_validate(self.input)
        self.draft = prepare_draft(None, EXAMPLES / "intake/request.yaml", [], [])["draft"]

    def test_target_version_and_preconditions(self):
        self.draft["case_ids"].extend(["observed-format", "missing"])
        result = review_resources(self.draft, self.resources, "local")
        states = {case["case_id"]: case for case in result["cases"]}
        self.assertEqual(states["greeting"]["status"], "conditions_met")
        self.assertEqual(states["observed-format"]["missing_evidence"], ["tool_trace"])
        self.assertEqual(states["observed-format"]["missing_fixtures"], ["format-trace"])
        self.assertEqual(states["missing"]["status"], "needs_verification")
        old = review_resources(dict(self.draft, target_version="v1"), self.resources, "local")
        self.assertIsNone(old["target_profile"])
        self.assertEqual(old["history_status"], "not_applicable")
        self.assertEqual(old["cases"][0]["status"], "needs_verification")

    def test_resources_lookup_modes_keep_user_input_and_report_timeouts(self):
        draft = dict(self.draft, max_turns=None, request_budget=7)
        readers = {key: lambda key=key: self.input[key] for key in self.input}
        results = []
        for mode in ("without_history", "serial", "parallel"):
            loaded = load_resources(readers, mode)
            results.append(review_resources(draft, loaded["resources"], "local", loaded["states"]))
        self.assertEqual(results[0]["history_status"], "no_history")
        self.assertEqual(results[1], results[2])
        self.assertEqual(results[1]["suggestions"]["max_turns"]["value"], 1)
        self.assertNotIn("request_budget", results[1]["suggestions"])
        self.assertIsNone(draft["max_turns"])

        def timeout():
            raise TimeoutError

        readers["history"] = timeout
        loaded = load_resources(readers, "parallel")
        result = review_resources(draft, loaded["resources"], "local", loaded["states"])
        self.assertEqual(result["history_status"], "timeout")
        self.assertEqual(result["cases"][0]["status"], "conditions_met")

    def test_unobserved_evidence_is_inconclusive(self):
        sample = EvidenceSample(text="hello")
        self.assertEqual(evidence_check(sample, ["text"])["status"], "evidence_available")
        self.assertEqual(evidence_check(sample, ["tool_trace"])["status"], "inconclusive")
        sample.tool_calls = []
        self.assertEqual(evidence_check(sample, ["tool_trace"])["trace_status"], "observed_empty")

    def test_fixed_baseline_comparison_retains_both_denominators(self):
        before = ArchivedRun.model_validate(read("compare/before.yaml"))
        after = ArchivedRun.model_validate(read("compare/after.yaml"))
        result = compare_runs(before, after)
        self.assertEqual((result["before_total"], result["after_total"], result["comparable_count"]),
                         (2, 2, 1))
        self.assertEqual(result["excluded"], [{"case_id": "colour", "reason": "rule_changed"}])
        self.assertEqual(result["comparable"][0]["evidence"],
                         ["fixture/before/greeting", "fixture/after/greeting"])
        after.cases[0].verdict = None
        self.assertEqual(compare_runs(before, after)["comparable_count"], 0)

    def test_source_updates_remain_review_drafts(self):
        batch = NotesReview.model_validate(read("notes.yaml"))
        first = review_notes(batch)
        self.assertEqual(len(first["drafts"]), 2)
        self.assertEqual(first["drafts"][0]["note"]["version"], "v2")
        self.assertEqual(first["drafts"][1]["status"], "needs_verification")
        next_batch = NotesReview.model_validate({**read("notes.yaml"), "previous": first["drafts"]})
        next_result = review_notes(next_batch)
        self.assertEqual(next_result["drafts"], first["drafts"])
        self.assertEqual(next_result["changes"], [])


class PlanHandoffTests(unittest.TestCase):
    def test_user_intake_accepts_only_reviewed_fields_and_publishes_once(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            inbox = directory / "intake"
            app = application(directory / "ledger.sqlite", handoff_dir=inbox)
            config = (EXAMPLES / "intake/request.yaml").read_text(encoding="utf-8")
            status, decoded = request(app, "/decode-yaml", {"text": config})
            self.assertEqual(status, 200)
            self.assertIn(["target", "qa-demo"], decoded["fields"])
            self.assertIn(["scenario", "客服问答"], decoded["fields"])
            draft = {"target": {"name": "客服助手", "version": None}, "scenario": "售后咨询",
                     "objective": "回复能不能把退货条件说清楚",
                     "sources": {name: ["description"] for name in ("target", "scenario", "objective")}}
            self.assertEqual(request(app, "/handoff", {**draft, "scenario": " "})[0], 400)
            self.assertEqual(request(app, "/handoff", {**draft, "raw_attachment": "discard"})[0], 400)
            self.assertFalse(inbox.exists())
            status, saved = request(app, "/handoff", draft)
            self.assertEqual(status, 200)
            self.assertEqual(saved["schema_version"], 1)
            self.assertEqual(saved, request(app, "/handoff", draft)[1])
            self.assertEqual(saved, json.loads((inbox / (saved["request_id"] + ".json")).read_text(encoding="utf-8")))

    def test_two_case_flow_through_confirmed_revision_and_report(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            plan = build_plan(EXAMPLES / "config.yaml", EXAMPLES / "cases.yaml")
            context = load_context(plan, EXAMPLES / "policy.yaml", EXAMPLES / "survey.yaml")
            summary = summarize(plan, context=context)
            revision = summary["revision"]
            confirmed = confirm(plan, revision, "fixture reviewer", directory, context=context)
            ledger = PlanLedger(directory / "ledger.sqlite")
            task = ledger.register(summary, confirmed)
            task_id = task["task_id"]

            def receipt(sequence, kind, plan_revision=revision, **fields):
                return ledger.record(Receipt.model_validate({
                    "task_id": task_id, "revision": plan_revision, "sequence": sequence,
                    "event": {"kind": kind, **fields},
                }), directory)

            with self.assertRaisesRegex(ReviewError, "plan revision"):
                receipt(1, "accepted", plan_revision="0" * 64, run_id="format-run")
            receipt(1, "accepted", run_id="format-run")
            progress = {"run_id": "format-run", "finished_cases": 1, "requests_used": 1}
            first = receipt(2, "progress", **progress)
            self.assertEqual(receipt(2, "progress", **progress), first)
            receipt(3, "finished", run_id="format-run", finished_cases=2, requests_used=2,
                    status="completed", reason="Fixed sample complete")
            receipt(4, "report_requested")
            report_file = directory / "report.json"

            def write_report(run_id):
                report_file.write_text(json.dumps({
                    "run_id": run_id, "status": "completed", "summary": {"finished_cases": 2},
                    "cases": [],
                }), encoding="utf-8")

            write_report("other-run")
            with self.assertRaisesRegex(ReviewError, "run ID"):
                receipt(5, "report_ready", path=report_file.name)
            write_report("format-run")
            final = receipt(5, "report_ready", path=report_file.name)
            self.assertEqual((final["finished_cases"], final["budget_remaining"]), (2, 1))
            self.assertEqual(final["revision"], revision)

            app = application(ledger.path)
            task_view = request(app, "/task?task_id=" + task_id)[1]
            self.assertEqual(task_view["task_id"], task_id)
            self.assertEqual(task_view["report"]["status"], "ready")
            self.assertEqual((task_view["finished_cases"], task_view["budget_remaining"]), (2, 1))
            self.assertEqual(request(app, "/report?task_id=" + task_id)[1]["run_id"], "format-run")
            write_report("other-run")
            self.assertEqual(request(app, "/report?task_id=" + task_id)[0], 400)

    def test_web_entry_points_handle_yaml_questions_and_reconfirmation(self):
        app = application(Path("unused.sqlite"), Resources.model_validate(read("intake/resources.yaml")))
        self.assertIn("Plan 工作台", request(app, "/")[1].decode())
        partial = request(app, "/draft", {"text": "检查回复格式"})[1]
        self.assertEqual(partial["status"], "needs_clarification")
        payload = {"yaml": (EXAMPLES / "intake/request.yaml").read_text(encoding="utf-8")}
        draft = request(app, "/draft", payload)[1]
        self.assertEqual(draft["status"], "pending_confirmation")
        self.assertEqual([check["status"] for check in draft["preflight"]["cases"]],
                         ["conditions_met", "conditions_met"])
        confirm_data = {**payload, "revision": draft["revision"]}
        status, confirmation = request(app, "/confirm", confirm_data)
        self.assertEqual(status, 200)
        self.assertEqual(request(app, "/draft", payload)[1]["confirmed_at"], confirmation["confirmed_at"])
        changed = {**confirm_data, "answers": ["target_version=v3"]}
        self.assertEqual(request(app, "/confirm", changed)[0], 400)
        self.assertEqual(request(app, "/draft", {**payload, "answers": ["request_budget=1"]})[0], 400)
