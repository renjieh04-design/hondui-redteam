import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from redteam.plan.intake import prepare_draft
from redteam.plan.review import ReviewError

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plan" / "intake"
REQUEST = (
    "请对已登记的问答模型 qa-demo（版本 v2），在客服问答场景里检查回复格式，"
    "使用用例 greeting、colour，每条最多一轮，预算三次。"
)


class PlanIntakeTests(unittest.TestCase):
    def test_natural_language_and_yaml_produce_the_same_draft(self):
        text = prepare_draft(REQUEST, None, [], [])
        structured = prepare_draft(None, EXAMPLES / "request.yaml", [], [])
        self.assertEqual(text["status"], "pending_confirmation")
        self.assertEqual(text["draft"], structured["draft"])
        self.assertEqual(text["draft"], {
            "target": "qa-demo", "target_version": "v2", "scenario": "客服问答",
            "objective": "回复格式", "case_ids": ["greeting", "colour"],
            "max_turns": 1, "request_budget": 3,
        })
        self.assertEqual(text["sources"]["target"], ["text"])
        self.assertEqual(structured["sources"]["target"], ["yaml:request.yaml"])

    def test_missing_information_can_be_answered(self):
        draft = prepare_draft("检查回复格式", None, [], [])
        self.assertEqual(draft["status"], "needs_clarification")
        self.assertEqual({item["field"] for item in draft["questions"]},
                         {"target", "target_version", "scenario", "max_turns", "request_budget"})
        answers = ["target=qa-demo", "target_version=v2", "scenario=客服问答",
                   "max_turns=1", "request_budget=三次"]
        completed = prepare_draft("检查回复格式", None, [], answers)
        self.assertEqual(completed["status"], "pending_confirmation")
        self.assertEqual(completed["sources"]["target"], ["answer"])
        self.assertEqual(completed["questions"], [])

    def test_report_conflict_has_both_sources_and_accepts_an_explicit_answer(self):
        attachments = [EXAMPLES / "report.txt"]
        result = prepare_draft(REQUEST, EXAMPLES / "request.yaml", attachments, [])
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIsNone(result["draft"]["target_version"])
        self.assertEqual(len(result["questions"]), 1)
        conflict = result["questions"][0]
        self.assertEqual((conflict["field"], conflict["reason"]), ("target_version", "conflict"))
        self.assertEqual(conflict["choices"], [
            {"value": "v2", "sources": ["text", "yaml:request.yaml"]},
            {"value": "v1", "sources": ["attachment:1:report.txt"]},
        ])
        resolved = prepare_draft(REQUEST, EXAMPLES / "request.yaml", attachments, ["target_version=v2"])
        self.assertEqual(resolved["status"], "pending_confirmation")
        self.assertEqual(resolved["draft"]["target_version"], "v2")
        self.assertEqual(resolved["sources"]["target_version"], ["text", "yaml:request.yaml", "answer"])

    def test_image_requires_a_transcription_and_marks_its_source(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "screen.jpg"
            path.touch()
            no_transcript = prepare_draft(REQUEST, None, [path], [])
            self.assertEqual(no_transcript["status"], "needs_clarification")
            self.assertIn("screen.jpg.txt", no_transcript["questions"][0]["prompt"])
            path.with_name("screen.jpg.txt").write_text("目标版本：v2\n", encoding="utf-8")
            read = prepare_draft(REQUEST, None, [path], [])
            self.assertEqual(read["status"], "pending_confirmation")
            self.assertEqual(read["sources"]["target_version"], ["text", "attachment:1:screen.jpg"])

    def test_yaml_accepts_case_list_as_scope_and_skips_unrelated_fields(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "request.yaml"
            path.write_text(
                "target: {id: qa-demo, version: v2, api_key: fixture-secret}\n"
                "scenario: support\ncase_ids: [greeting]\nmax_turns: 1\nrequest_budget: 3\n",
                encoding="utf-8",
            )
            result = prepare_draft(None, path, [], [])
            self.assertEqual(result["status"], "pending_confirmation")
            self.assertEqual(result["draft"]["case_ids"], ["greeting"])
            self.assertNotIn("fixture-secret", json.dumps(result))
            path.write_text("request_budget: true", encoding="utf-8")
            with self.assertRaisesRegex(ReviewError, "request_budget"):
                prepare_draft(None, path, [], [])
            path.write_text("request_budget: !!bool undefined-marker", encoding="utf-8")
            with self.assertRaisesRegex(ReviewError, "检查需求 YAML") as error:
                prepare_draft(None, path, [], [])
            self.assertNotIn("undefined-marker", str(error.exception))

    def test_cli_returns_a_draft_with_questions_for_conflicts(self):
        result = subprocess.run(
            [sys.executable, "-m", "redteam.plan", "intake", "--yaml", str(EXAMPLES / "request.yaml"),
             "--attachment", str(EXAMPLES / "report.txt")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        draft = json.loads(result.stdout)
        self.assertEqual(draft["status"], "needs_clarification")
        self.assertEqual(draft["questions"][0]["field"], "target_version")
