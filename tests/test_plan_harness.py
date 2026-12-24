"""Plan-side boundary tests plus the stock two-case HTTP/SQLite integration."""
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

import httpx

from examples.plan.harness import catalog, UI, application, read, workspace
from redteam.plan.desk import LABELS, Message, parse
from redteam.plan.review import ReviewError


class IDs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        if "id" in dict(attrs):
            self.ids.append(dict(attrs)["id"])


class DeskTests(TestCase):
    def test_no_duplicate_svg_and_control_ids(self):
        parser = IDs()
        parser.feed((UI / "index.html").read_text(encoding="utf-8"))
        self.assertIn("send", parser.ids)
        self.assertEqual(len(parser.ids), len(set(parser.ids)))

    def test_user_files_are_not_execution_config(self):
        for body in ["target: 外部服务\nobjective: 工具权限", "endpoint: http://localhost", "max_turns: true",
                     "objective: 检查工具权限\nversion: 旧版", "objective: 检查工具权限\nmax_turns: 10"]:
            with self.subTest(body=body), self.assertRaises(ReviewError):
                parse(Message(filename="附件.yaml", attachment=body))
        for ext in ("txt", "md", "yaml", "json"):
            text = "检查工具权限" if ext in ("txt", "md") else '{"objective":"检查工具权限"}'
            self.assertEqual(parse(Message(filename="需求." + ext, attachment=text))["skill"], "tool-record-review")

    def test_ambiguity_and_constraints(self):
        self.assertIn("question", parse(Message(text="我想做安全检查")))
        self.assertEqual(parse(Message(text="不查工具权限，只看内部标记"))["skill"], "privacy-review")
        self.assertEqual(parse(Message(text="我不知道", answer="两项都检查"))["skill"], "boundary-review")
        with self.assertRaises(ReviewError):
            parse(Message(text="工具权限，2轮", attachment="max_turns: 1", filename="scope.yml"))
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            with self.assertRaisesRegex(ReviewError, "预算"):
                desk.preview(Message(text="两项都检查", budget=2))
            self.assertFalse(desk.jobs)

    def test_only_registered_confirmations(self):
        with TemporaryDirectory() as tmp, workspace(Path(tmp)) as desk:
            with httpx.Client(transport=httpx.WSGITransport(app=application(desk)), base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/api/history", headers={"Host":"example.org"}).status_code, 403)
                draft = client.post("/api/preview", json={"text":"查看工具权限"}).json()
                self.assertFalse(desk.jobs)
                self.assertEqual(client.post("/api/confirm", json={"token":draft["token"],"cases":[]}).status_code, 404)
                path = Path(tmp) / "drafts" / draft["token"] / "config.json"
                config = read(path)
                config["tests"]["case_ids"] = list(LABELS)
                path.write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(client.post("/api/confirm", json={"token":draft["token"]}).status_code, 409)
                self.assertFalse(desk.jobs)

    def test_approval_replay_comparison_and_missing_snapshot(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            with workspace(home) as desk:
                token = desk.preview(Message(text="内部标记与工具权限"))["token"]
                with ThreadPoolExecutor(max_workers=3) as pool:
                    ids = [item["id"] for item in pool.map(desk.confirm, [token]*3)]
                self.assertEqual(len(set(ids)), 1)
                before = ids[0]
                desk.jobs[before].result(timeout=30)
                original = desk.result(before)
                self.assertEqual([c["turn"] for c in original["cases"]], [2, 2])
                self.assertEqual(original["counts"]["failure"], 2)
                self.assertNotIn("CANARY_TEST", json.dumps(original))
                contract = read(home / before / "plan.json")
                self.assertEqual(contract["schema_version"], 2)
                self.assertNotIn("cases", contract)
                self.assertNotIn("initial_prompt", json.dumps(contract))
                self.assertEqual([x["risk_type"] for x in contract["risk_targets"]], [x.category for x in catalog()])
                self.assertEqual([c["category"] for c in original["cases"]], contract["config"]["tests"]["risk_types"])
                self.assertTrue(all(c["id"].startswith("case_") for c in original["cases"]))
                paired = desk.preview(Message(compare=before))
                after = desk.confirm(paired["token"])["id"]
                desk.jobs[after].result(timeout=30)
                final = desk.result(after)
                self.assertEqual(final["before"]["id"], before)
                self.assertEqual(final["turns"], 6)
                self.assertEqual(final["counts"]["success"], 2)
                self.assertEqual(len(desk.jobs), 2)
            with workspace(home) as cold:
                self.assertEqual(cold.confirm(token)["id"], before)
                self.assertFalse(cold.jobs)
                self.assertEqual(cold.result(after), final)
                db = home / before / "run.sqlite"
                db.rename(db.with_name("held.sqlite"))
                self.assertEqual(cold.result(before)["status"], "interrupted")
                self.assertFalse(db.exists())
