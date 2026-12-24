"""Plan screen, coordinator and storage agree without creating a second runner."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx

from examples.plan.harness import application, read, workspace
from redteam.plan.agent import execution_plan
from redteam.plan.desk import Message, markdown, present
from redteam.plan.platform import case_progress, team_views
from redteam.plan.review import ReviewError
from redteam.storage import Storage


class PlatformTests(TestCase):
    def test_decision_monitor_and_reusable_history(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            with httpx.Client(transport=httpx.WSGITransport(app=application(desk)),
                              base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/api/monitor").json(), {"rows": []})
                self.assertEqual(client.get("/platform.js").status_code, 200)
                self.assertEqual(client.get("/api/monitor", headers={"Origin": "https://other"}).status_code, 403)
                msg = Message(text="检查客服", filename="需求.yml", attachment="scenario: 客服对话")
                self.assertIn("question", desk.preview(msg))
                filled = msg.model_copy(update={"answer": "两项都检查"})
                draft = desk.preview(filled)
                self.assertEqual(draft["preview"]["prior"], [])
                self.assertTrue(draft["preview"]["materials"]["answer"])
                self.assertTrue(draft["preview"]["materials"]["attachment"])
                self.assertEqual(draft["preview"]["materials"]["format"], "YAML")
                self.assertNotIn("需求.yml", json.dumps(draft["preview"]["materials"], ensure_ascii=False))
                self.assertEqual([c["judge"] for c in draft["preview"]["catalog"]], ["text_contains", "tool_called"])
                self.assertFalse(desk.jobs)
                # Integration views must exist when the runner first receives the job.
                expected = Path(tmp) / "drafts" / draft["token"] / "team-views.json"
                submit = desk.pool.submit

                def check_dispatch(fn, plan):
                    self.assertTrue(expected.is_file())
                    self.assertEqual(read(expected)["execute"]["run_id"], plan.run_id)
                    return submit(fn, plan)

                with patch.object(desk.pool, "submit", side_effect=check_dispatch):
                    run = desk.confirm(draft["token"])["id"]
                desk.jobs[run].result(timeout=30)
                _, record = desk.lookup(run)
                plan = execution_plan(record)
                transfer = read(expected)
                self.assertEqual(transfer, read(Path(tmp) / run / "team-views.json"))
                self.assertEqual(set(transfer), {"arsenal", "execute", "evaluate", "storage"})
                self.assertNotIn("risk_score", transfer["evaluate"]["expected"])
                self.assertIn("risk_score", transfer["evaluate"]["to_confirm"])
                for field in ("CANARY_TEST", "endpoint", "api_key", "initial_prompt"):
                    self.assertNotIn(field, json.dumps(transfer))
                with self.assertRaises(ReviewError):
                    team_views(record, plan.model_copy(update={"run_id": "wrong"}))
                rows = client.get("/api/monitor").json()["rows"]
                self.assertEqual(rows[0]["run_state"], "completed")
                self.assertEqual(rows[0]["counts"]["failure"], 2)
                self.assertNotIn("answer", json.dumps(rows))
                self.assertIn("停止原因", client.get("/api/download/" + run).text)
                self.assertIn("历史记录", desk.preview(msg)["history"])
                self.assertEqual(len(desk.preview(filled)["preview"]["prior"]), 2)
                self.assertNotIn("history", desk.preview(msg.model_copy(update={"version": "fixed"})))
                self.assertNotIn("history", desk.preview(msg.model_copy(update={"attachment":"scenario: 售后客服"})))
                changed = plan.risk_targets[0].model_copy(update={"version": 2})
                self.assertFalse(desk.prior(record["target"], record["scenario"], [changed]))
                self.assertEqual(len(desk.jobs), 1)
                db = Path(tmp) / run / "run.sqlite"
                db.rename(db.with_name("saved.sqlite"))
                row = desk.monitor()["rows"][0]
                self.assertEqual(row["state"], "interrupted")
                self.assertIsNone(row["counts"])
                self.assertFalse(desk.preview(filled)["preview"]["prior"])

    def test_inflight_snapshot_polling_never_discloses_contents_or_releases_report(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            token = desk.preview(Message(text="内部标记与工具权限"))["token"]
            run = desk.confirm(token)["id"]
            desk.jobs[run].result(timeout=30)
            _, record = desk.lookup(run)
            store = Storage(Path(tmp) / run / "run.sqlite")
            try:
                snapshot = store.read_run(run)
            finally:
                store.close()
            first, second = snapshot.cases
            snapshot.run.status = "running"
            second.result = None
            second.status = "running"
            evaluation = second.turns[-1].evaluation
            second.turns[-1].evaluation = None

            class Reader:
                def read_run(self, key):
                    return snapshot

                def close(self):
                    pass

            view = present(record, lambda _: Reader())
            self.assertEqual(view["status"], "partial_results")
            self.assertFalse(view["cases"])
            self.assertEqual(view["progress"][0]["phase"], "closed")
            self.assertEqual(view["progress"][1]["phase"], "awaiting_evaluation")
            self.assertEqual(view["progress"][1]["evaluated"], 1)
            first_log, pending_log = [item["timeline"] for item in view["progress"]]
            self.assertEqual([row["next"] for row in first_log], ["continued", "closed"])
            self.assertEqual(first_log[-1]["grade"], "failure")
            self.assertGreater(first_log[-1]["evidence_count"], 0)
            self.assertEqual(first_log[0]["evaluator"], "rule")
            self.assertEqual(pending_log[-1]["next"], "waiting")
            self.assertFalse(pending_log[-1]["evaluated"])
            self.assertIsNone(pending_log[-1]["grade"])
            for key in ("attack_text", "tool_calls", "judge_response", "CANARY_TEST"):
                self.assertNotIn(key, json.dumps(view["progress"]))
            self.assertNotIn("output_text", json.dumps(view["progress"]))
            with self.assertRaises(ReviewError):
                markdown(view)
            second.turns[-1].evaluation = evaluation
            self.assertEqual(case_progress(snapshot)[1]["phase"], "running")
            second.turns[-1].evaluation.case_id = first.case.id
            with self.assertRaises(ReviewError):
                case_progress(snapshot)
