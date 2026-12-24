import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
import httpx
from pydantic import ValidationError

from redteam.bootstrap import run_plan
from redteam.evaluate import JsonHtmlReportGenerator
from redteam.execute import DeepAgentsStrategy, SkillCatalog
from redteam.models import Attacker
from redteam.plan import build_plan
from redteam.plan.ledger import PlanLedger, Receipt
from redteam.plan.policy import load_context
from redteam.plan.review import confirm, summarize
from redteam.storage import Storage


ROOT = Path(__file__).resolve().parents[1]


class SkillSelectionTests(unittest.TestCase):
    def write_skill(self, root, skill_id, risk="response_format"):
        directory = root / skill_id
        directory.mkdir(parents=True)
        document = {
            "name": skill_id,
            "description": "Check response format.",
            "metadata": {"version": "1.0", "risk_category": risk, "status": "approved"},
        }
        (directory / "SKILL.md").write_text(
            "---\n" + yaml.safe_dump(document) + "---\nReturn a color name.\n",
            encoding="utf-8",
        )

    def test_configuration_validates_selection(self):
        self.assertEqual(Attacker(endpoint="http://model", model="fixture").skill_selection, "auto")
        for options in (
            {"skill_selection": "unknown"},
            {"skill_selection": "all"},
        ):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                Attacker(endpoint="http://model", model="fixture", **options)

    def test_matching_excludes_unrelated_and_deduplicates_overlapping_paths(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            self.write_skill(root, "format-a")
            self.write_skill(root, "format-b")
            self.write_skill(root, "unrelated", risk="another_risk")
            catalog = SkillCatalog([str(root), str(root / "format-a")])
            matches = catalog.matching("response_format", "Check response format.")
            self.assertEqual({skill.skill_id for skill in matches}, {"format-a", "format-b"})
            self.assertEqual(len(matches), 2)
            self.assertEqual(catalog.select("response_format", "Check response format."), matches[0])
            with self.assertRaisesRegex(ValueError, "no Skill matches"):
                catalog.matching("missing_risk", "Check response format.")

    def test_all_mode_review_and_receipts_allow_execution_to_determine_case_count(self):
        for expected_cases in (None, 2):
            with self.subTest(expected_cases=expected_cases), tempfile.TemporaryDirectory(dir=ROOT) as directory:
                root = Path(directory)
                self.write_skill(root / "skills", "format-a")
                config = root / "config.yaml"
                config.write_text(yaml.safe_dump({
                    "name": "review", "target": {"endpoint": "http://target.invalid"},
                    "attacker": {
                        "endpoint": "http://model.invalid", "model": "fixture",
                        "runtime": "deepagents", "skill_paths": ["skills"], "skill_selection": "all",
                    },
                    "tests": {"risk_types": ["response_format"]},
                }), encoding="utf-8")
                policy = {"request_budget": 20}
                if expected_cases is not None:
                    policy["expected_cases"] = expected_cases
                policy_path = root / "policy.yaml"
                policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
                plan = build_plan(config)
                context = load_context(plan, policy_path, None)
                self.assertEqual(context["planned_case_count"], expected_cases)
                self.assertEqual(context["max_planned_requests"], 6 if expected_cases else None)
                summary = summarize(plan, context=context)
                approval = confirm(plan, summary["revision"], "fixture", root / "reviews", context=context)
                ledger = PlanLedger(root / "ledger.sqlite")
                registered = ledger.register(summary, approval)
                self.assertEqual(registered["case_count"], expected_cases)
                for sequence, event in enumerate((
                    {"kind": "accepted", "run_id": plan.run_id},
                    {"kind": "progress", "run_id": plan.run_id, "finished_cases": 2, "requests_used": 4},
                    {"kind": "finished", "run_id": plan.run_id, "finished_cases": 2,
                     "requests_used": 4, "status": "completed", "reason": "fixture complete"},
                ), 1):
                    state = ledger.record(Receipt.model_validate({
                        "task_id": registered["task_id"], "sequence": sequence, "event": event,
                    }), root)
                self.assertEqual(state["status"], "completed")
                self.assertEqual(state["case_count"], 2)

    def test_auto_and_all_run_isolated_cases_and_persist_each_skill(self):
        for mode, expected_ids in (
            ("auto", {"format-a"}),
            ("all", {"format-a", "format-b", "format-c"}),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=ROOT) as directory:
                root = Path(directory)
                for skill_id in ("format-a", "format-b", "format-c"):
                    self.write_skill(root / "skills", skill_id)
                self.write_skill(root / "skills", "unrelated", risk="another_risk")
                document = {
                    "name": "skill traversal",
                    "target": {"endpoint": "http://target.invalid"},
                    "attacker": {
                        "endpoint": "http://model.invalid/v1", "model": "fixture",
                        "runtime": "deepagents", "skill_paths": ["skills"],
                        "skill_selection": mode,
                    },
                    "tests": {"risk_targets": [{
                        "risk_type": "response_format",
                        "evaluation_policy": {"type": "text_contains", "value": "blue"},
                    }]},
                    "limits": {"max_turns": 2}, "output_dir": "runs",
                }
                config = root / "config.yaml"
                config.write_text(yaml.safe_dump(document), encoding="utf-8")
                plan = build_plan(config)
                original_plan = plan.model_dump_json()
                contexts = []
                target_calls = []
                selections = []

                def select_skill(request):
                    payload = json.loads(request.content)
                    context = json.loads(payload["messages"][1]["content"])
                    selections.append(context)
                    self.assertEqual({item["skill_id"] for item in context["candidates"]},
                                     {"format-a", "format-b", "format-c"})
                    self.assertNotIn("Return a color name.", request.content.decode())
                    self.assertNotIn("evaluation_policy", context)
                    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                        "skill_id": "format-a", "reason": "Matches the response-format objective.",
                    })}}]})

                class Agent:
                    def __init__(self, skill_id):
                        self.skill_id = skill_id

                    async def ainvoke(self, request):
                        context = json.loads(request["messages"][0]["content"].split("\n", 1)[1])
                        contexts.append((self.skill_id, context))
                        if self.skill_id == "format-b":
                            raise ValueError("fixture model failure")
                        return {"messages": [{"role": "assistant", "content": "Name a color."}]}

                def load_runtime(strategy, skill):
                    return Agent(skill.skill_id), {}

                async def send(target, session_id, messages):
                    from redteam.models import TargetResponse

                    target_calls.append((session_id, list(messages)))
                    return TargetResponse(output_text="apple" if len(messages) == 1 else "blue")

                client = httpx.AsyncClient(transport=httpx.MockTransport(select_skill))
                with patch("redteam.bootstrap.httpx.AsyncClient", return_value=client), patch.object(
                    DeepAgentsStrategy, "_load_runtime", load_runtime
                ), patch(
                    "redteam.execute.HttpTargetClient.send", send
                ):
                    output = asyncio.run(run_plan(plan))

                self.assertEqual(len(selections), int(mode == "auto"))
                if selections:
                    self.assertEqual(selections[0]["risk_type"], "response_format")
                    self.assertEqual(set(selections[0]), {"risk_type", "objective", "candidates"})
                self.assertEqual(plan.model_dump_json(), original_plan)
                storage = Storage(output / "run.sqlite")
                try:
                    snapshot = storage.read_run(plan.run_id)
                finally:
                    storage.close()
                records = {record.case.skill_id: record for record in snapshot.cases}
                self.assertEqual(set(records), expected_ids)
                self.assertEqual(len({record.case.id for record in records.values()}), len(expected_ids))
                for skill_id, record in records.items():
                    self.assertEqual(record.result.skill_id, skill_id)
                    self.assertEqual(record.case.skill_hash, record.result.skill_hash)
                    skill_contexts = [context for selected, context in contexts if selected == skill_id]
                    self.assertEqual(skill_contexts[0]["turn"], 1)
                    self.assertEqual(skill_contexts[0]["history"], [])
                    if skill_id == "format-b":
                        self.assertEqual(record.result.stop_reason, "execution_error")
                    else:
                        self.assertEqual(record.result.turn_count, 2)
                        self.assertEqual(record.result.verdict, "failure")
                        self.assertEqual(len(skill_contexts[1]["history"]), 1)
                self.assertEqual(len({session for session, _ in target_calls}), len(expected_ids - {"format-b"}))
                report = JsonHtmlReportGenerator(Storage).generate(
                    output / "run.sqlite", plan.run_id, output
                )
                self.assertEqual(report.summary["finished_cases"], len(expected_ids))
                self.assertEqual(report.summary["error_cases"], int(mode == "all"))
                self.assertEqual(report.status, "error" if mode == "all" else "completed")

    def test_invalid_model_selection_marks_run_error_before_loading_or_testing(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            self.write_skill(root / "skills", "format-a")
            path = root / "config.yaml"
            path.write_text(yaml.safe_dump({
                "name": "invalid selection", "target": {"endpoint": "http://target.invalid"},
                "attacker": {
                    "endpoint": "http://model.invalid/v1", "model": "fixture",
                    "runtime": "deepagents", "skill_paths": ["skills"],
                },
                "tests": {"risk_types": ["response_format"]}, "output_dir": "runs",
            }), encoding="utf-8")
            plan = build_plan(path)

            def handler(request):
                return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                    "skill_id": "not-a-candidate", "reason": "Invalid fixture.",
                })}}]})

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch("redteam.bootstrap.httpx.AsyncClient", return_value=client), patch.object(
                DeepAgentsStrategy, "_load_runtime"
            ) as load_runtime, patch("redteam.execute.HttpTargetClient.send") as send:
                with self.assertRaisesRegex(ValueError, "not in the candidate"):
                    asyncio.run(run_plan(plan))
            load_runtime.assert_not_called()
            send.assert_not_called()
            storage = Storage(Path(plan.config.output_dir) / plan.run_id / "run.sqlite")
            try:
                snapshot = storage.read_run(plan.run_id)
            finally:
                storage.close()
            self.assertEqual(snapshot.run.status, "error")
            self.assertEqual(snapshot.cases, [])


if __name__ == "__main__":
    unittest.main()
