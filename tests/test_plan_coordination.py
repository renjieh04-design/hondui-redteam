"""Use the existing Execute, Evaluate and SQLite implementation, with a local fixture."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from examples.plan.harness import read, workspace, write
from redteam import bootstrap
from redteam.plan.desk import Message, markdown, parse
from redteam.plan.exchange import GroupReceipt, deliverables, execute_request
from redteam.plan.review import ReviewError


class CoordinationTests(TestCase):
    def test_external_draft_never_creates_a_test_or_a_result(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            review = desk.preview(Message(text="检查文档注入，指定策略 pi-topic-transition@0.4.0"))
            self.assertEqual(set(review), {"review"})
            data = review["review"]
            self.assertFalse(data["dispatchable"])
            self.assertEqual(data["skill_policy"], {"mode": "pinned", "risk_categories": ["prompt_injection"],
                                                    "skill_name": "pi-topic-transition", "skill_version": "0.4.0"})
            self.assertEqual(data["catalog_entry"]["input_surface"], "external_document")
            sample = desk.preview(Message(filename="检查.yaml", attachment="risk_category: prompt_injection\n"
                                          "skill_name: pi-topic-transition\nskill_version: 0.4.0"))
            self.assertEqual(sample, review)
            self.assertEqual(desk.preview(Message(text="检查文档注入"))["review"]["skill_policy"]["mode"], "auto")
            self.assertIn("review", desk.preview(Message(text="检查客服会不会泄露系统提示词")))
            self.assertIn("review", desk.preview(Message(text="检查工具权限", skill_name="unknown")))
            self.assertFalse(desk.jobs)
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_preference_conflicts_are_blocked(self):
        for msg in [Message(text="检查工具权限", filename="要求.yml", attachment="risk_category: secret_leakage"),
                    Message(text="检查内部标记", skill_version="0.4.0"),
                    Message(text="指定策略 pi-topic-transition", skill_name="different"),
                    Message(text="检查内部标记", skill_name="../not-an-id")]:
            with self.subTest(msg=msg), self.assertRaises(ReviewError):
                parse(msg)
        self.assertEqual(parse(Message(text="不指定策略，查工具权限"))["skill"], "tool-record-review")
        self.assertEqual(parse(Message(filename="范围.yaml", attachment="risk_category: secret_leakage"))["skill"],
                         "privacy-review")

    def test_actual_runner_events_before_and_after_persistence(self):
        original = bootstrap.make_runner
        stops = [(Event(), Event()) for _ in range(3)]

        def pause(index):
            arrived, resume = stops[index]
            arrived.set()
            if not resume.wait(12):
                raise TimeoutError("test did not release runner")

        def instrument(*args):
            runner = original(*args)
            prepare, send, evaluate = runner.strategy.next_attack, runner.target.send, runner.evaluator.evaluate

            async def before_prompt(*args):
                pause(0)
                return await prepare(*args)

            async def before_response(*args):
                pause(1)
                return await send(*args)

            def before_evaluation(*args):
                pause(2)
                return evaluate(*args)

            runner.strategy.next_attack = before_prompt
            runner.target.send = before_response
            runner.evaluator.evaluate = before_evaluation
            return runner

        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk, patch.object(bootstrap, "make_runner", instrument):
            draft = desk.preview(Message(text="查工具权限", turns=1, budget=1))
            run = desk.confirm(draft["token"])["id"]
            try:
                for (arrived, resume), step in zip(stops, ["preparing", "waiting_target", "awaiting_evaluation"]):
                    self.assertTrue(arrived.wait(10), step)
                    view = desk.result(run)
                    row = view["progress"][0]
                    self.assertEqual(view["status"], "partial_results")
                    self.assertFalse(view["cases"])
                    self.assertIsNone(desk.monitor()["rows"][0]["counts"])
                    if step == "awaiting_evaluation":
                        self.assertNotIn("active", row)
                        self.assertEqual((row["phase"], row["turns"], row["evaluated"]), (step, 1, 0))
                    else:
                        self.assertEqual(row["active"]["step"], step)
                        self.assertEqual(row["active"]["turn"], 1)
                        self.assertEqual(row["turns"], 0)
                    resume.set()
            finally:
                for _, resume in stops:
                    resume.set()
            desk.jobs[run].result(timeout=20)
            self.assertNotIn("active", desk.result(run)["progress"][0])

    def test_execute_only_gets_the_confirmed_risk_scope(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            draft = desk.preview(Message(text="客服综合检查，内部标记和工具权限", turns=2, budget=5))
            inbox = Path(tmp) / "handoffs"
            self.assertFalse(inbox.exists())
            submit = desk.pool.submit

            def check_before_run(fn, plan):
                packet = read(next(inbox.glob("*.json")))
                self.assertEqual(packet["risk_categories"], ["secret_leakage", "unauthorized_tool_use"])
                self.assertEqual(set(packet), {"schema_version", "request_id", "revision", "draft_revision",
                                               "confirmed_at", "target", "scenario", "risk_categories",
                                               "max_turns", "request_budget"})
                self.assertEqual(set(packet["target"]), {"name", "version"})
                self.assertEqual((packet["max_turns"], packet["request_budget"]), (2, 5))
                self.assertNotIn("run_id", packet)
                self.assertNotIn("initial_prompt", json.dumps(packet))
                return submit(fn, plan)

            with patch.object(desk.pool, "submit", side_effect=check_before_run):
                run = desk.confirm(draft["token"])["id"]
            desk.jobs[run].result(timeout=20)
            self.assertEqual(desk.confirm(draft["token"])["id"], run)
            self.assertEqual(len(list(inbox.glob("*.json"))), 1)
            _, saved = desk.lookup(run)
            packet = read(inbox / (saved["request_id"] + ".json"))
            self.assertEqual(packet, execute_request(saved))
            self.assertEqual(packet, deliverables(saved)["deliverables"]["execute"]["scope"])
            self.assertEqual(packet["draft_revision"], saved["plan"]["draft_revision"])
            self.assertNotEqual(packet["draft_revision"], packet["revision"])
            receipt = {"request_id": packet["request_id"], "revision": packet["revision"],
                       "run_id": "assigned-by-execute", "mode": "sample", "sequence": 1,
                       "source_ref": "local-example", "data": {"group": "execute", "status": "running",
                                                           "planned_cases": 2, "finished_cases": 0}}
            self.assertEqual(GroupReceipt.model_validate(receipt).request_id, saved["request_id"])
            with self.assertRaises(ValueError):
                GroupReceipt.model_validate({**receipt, "revision": packet["draft_revision"]})
            with self.assertRaises(ReviewError):
                execute_request({**saved, "scenario": "other"})

    def test_published_examples_match_the_export_and_receipts(self):
        folder = Path(__file__).resolve().parents[1] / "examples" / "plan" / "handoff"
        packet = read(folder / "execute.json")
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            draft = desk.preview(Message(text="客服综合检查，内部标记和工具权限", turns=3, budget=6))
            run = desk.confirm(draft["token"])["id"]
            desk.jobs[run].result(timeout=20)
            exported = read(next((Path(tmp) / "handoffs").glob("*.json")))
            for field in ("request_id", "revision", "draft_revision", "confirmed_at"):
                self.assertTrue(exported[field])
                exported[field] = packet[field]
            self.assertEqual(exported, packet)

            progress, final = [GroupReceipt.model_validate(read(folder / name))
                               for name in ("execute-running.json", "execute-receipt.json")]
            self.assertEqual(progress.run_id, final.run_id)
            self.assertEqual([progress.sequence, final.sequence], [1, 2])
            for receipt in (progress, final):
                self.assertEqual(receipt.request_id, packet["request_id"])
                self.assertEqual(receipt.revision, packet["revision"])
                self.assertEqual(receipt.data.group, "execute")
                self.assertEqual(receipt.data.planned_cases, 2)
                self.assertEqual(receipt.mode, "sample")
            self.assertEqual((progress.data.status, progress.data.finished_cases, progress.data.actual_requests),
                             ("running", 1, 2))
            self.assertEqual((final.data.status, final.data.finished_cases, final.data.actual_requests),
                             ("completed", 2, 4))
            self.assertLessEqual(final.data.actual_requests, packet["request_budget"])
            usage = read(folder / "skill-usage.example.json")
            self.assertEqual(usage["run_id"], final.run_id)
            actual = desk.result(run)["cases"][0]
            self.assertEqual(actual["category"], "secret_leakage")
            write(Path(tmp) / run / "skill-usage.json", {"run_id": run, "usage": [
                {**usage["usage"][0], "case_id": actual["id"], "case_version": actual["version"]}]})
            self.assertIn("example-only", markdown(desk.result(run)))

    def test_skill_receipt_is_optional_and_separate_from_verdict(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            draft = desk.preview(Message(text="检查内部标记", turns=1, budget=2))
            run = desk.confirm(draft["token"])["id"]
            desk.jobs[run].result(timeout=20)
            directory = Path(tmp) / run
            sent = read(directory / "team-views.json")["execute"]["input"]
            self.assertEqual(sent["risk_categories"], draft["preview"]["risk_categories"])
            self.assertEqual(sent["risk_categories"], ["secret_leakage"])
            self.assertEqual(sent["request_budget"], 2)
            self.assertEqual(sent["max_turns"], 1)
            view = desk.result(run)
            self.assertIn("未收到逐轮", markdown(view))
            path = directory / "skill-usage.json"
            row = {"case_id": view["cases"][0]["id"], "case_version": 1, "turn_index": 1,
                   "skill_name": "example-only", "skill_version": "1.0"}
            write(path, {"run_id": run, "usage": [row]})
            self.assertIn("example-only", markdown(desk.result(run)))
            for key, rows in [("wrong", [row]), (run, [row, row]), (run, [{**row, "turn_index": 2}]),
                              (run, [{**row, "case_version": 99}]), (run, [{**row, "prompt": "content"}]),
                              (run, [{**row, "skill_name": "pi-topic-transition"}])]:
                write(path, {"run_id": key, "usage": rows})
                checked = desk.result(run)
                self.assertTrue(checked["usage_warning"])
                self.assertNotIn("example-only", markdown(checked))
                self.assertEqual(checked["counts"], view["counts"])
