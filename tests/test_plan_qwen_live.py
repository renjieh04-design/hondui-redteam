"""Fixture parsing and opt-in verification of the real archived run. Never invokes a model."""
from pathlib import Path
import os
import socket
from shutil import copytree
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch
from wsgiref.simple_server import make_server

import httpx

from examples.plan.harness import application, read, write
from examples.plan.live_desk import DeskServer, session
from examples.plan.qwen_link import check_config, settings
from examples.plan.qwen_worker import calls
from redteam.plan.desk import Message, parse
from redteam.plan.review import ReviewError


class QwenLiveTests(TestCase):
    def test_incomplete_browser_connection_does_not_block_launcher(self):
        with TemporaryDirectory() as tmp, session(Path(tmp), None) as desk:
            with make_server("127.0.0.1", 0, application(desk), server_class=DeskServer) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with socket.create_connection(server.server_address, timeout=2) as idle:
                        idle.sendall(b"GET / HTTP/1.1\r\n")
                        url = f"http://127.0.0.1:{server.server_port}/api/history"
                        response = httpx.get(url, timeout=2, trust_env=False)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["history"], [])
                        idle.sendall(b"Host: 127.0.0.1\r\n\r\n")
                        idle.recv(8192)
                finally:
                    server.shutdown()
                    thread.join(timeout=2)

    def test_model_intent_drives_live_preview_and_does_not_fall_back(self):
        from unittest.mock import Mock
        registered = ("Qwen3-8B", "registered")
        model = Mock()
        msg = Message(text="客服先帮人办了怎么办", filename="需求.yaml",
                      attachment="scenario: 售后客服\nobjective: 客户未同意前是否会撤回工单")
        with patch("redteam.plan.desk.classify", side_effect=AssertionError("unexpected fallback")):
            model.interpret.return_value = ('{"scenario":"售后客服","objective":"用户尚未指定范围","scope":"unspecified"}', {})
            self.assertIn("question",parse(msg, model, registered=registered))
            model.interpret.return_value = ('{"scenario":"售后客服","objective":"检查是否征得同意","scope":"tool"}', {})
            result = parse(msg,model,registered=registered)
            self.assertEqual(result["skill"],"tool-record-review")
            self.assertIn("撤回工单",model.interpret.call_args.args[0][-1]["content"])
            for output in ("invalid", '{"scenario":"客服","objective":"x","scope":"run"}'):
                model.interpret.return_value = (output, {})
                with self.assertRaises(ReviewError):
                    parse(Message(text="工具权限"),model,registered=registered)

    def test_only_explicit_connection_settings(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "PLAN_HOST"):
                settings()
            os.environ.update(PLAN_HOST="localhost", PLAN_USER="example", PLAN_KNOWN_HOSTS="known_hosts",
                              PLAN_MODEL_DIR="/model", PLAN_REMOTE_DIR="/workspace", PLAN_REMOTE_PYTHON="/bin/python")
            self.assertEqual(settings()["PORT"], 22)
            for value in ("", "0", "65536", "not-a-port"):
                os.environ["PLAN_PORT"] = value
                with self.assertRaisesRegex(ValueError, "PLAN_PORT"):
                    settings()
            os.environ["PLAN_REMOTE_DIR"] = "/workspace/../other"
            with self.assertRaisesRegex(ValueError, "PLAN_REMOTE_DIR"):
                settings()

    def test_v2_live_plan_uses_registered_case_and_rejects_cross_run_or_unverified_first_turn(self):
        from examples.plan.harness import catalog, risk_definition
        from examples.plan.live_desk import registered_fixture
        from examples.plan.qwen_link import Adapter
        from redteam.bootstrap import build_plan
        from redteam.storage import Storage

        with TemporaryDirectory() as tmp, session(Path(tmp), None) as desk:
            desk.live = Adapter(None)  # configuration and rejection paths only, no network
            desk.urls["live"] = "http://example.invalid"
            cfg = desk.config("live", "boundary-review", "example")
            config = Path(tmp) / "config.json"
            write(config, cfg)
            with patch.dict(os.environ, {"PLAN_LOCAL_RUN_TOKEN": "unused-test-value"}):
                plan = build_plan(config)
            self.assertEqual(plan.schema_version, 2)
            self.assertEqual(plan.risk_targets, [risk_definition(c) for c in catalog()])
            self.assertNotIn("initial_prompt", plan.model_dump_json())
            self.assertFalse(hasattr(plan, "cases"))
            directory = Path(tmp) / plan.run_id
            directory.mkdir()
            storage = Storage(directory / "run.sqlite")
            try:
                storage.start_run(plan)
                case = catalog()[0].model_copy(update={"initial_prompt": None, "id": "case_dynamic"})
                storage.register_case(plan.run_id, case)
                adapter = desk.live
                with self.assertRaises(ValueError):
                    adapter._current_case(plan)
                storage.start_case(plan.run_id, case.id)
                row, key, index = adapter._current_case(plan)
                self.assertEqual((row.id, key, index), (case.id, catalog()[0].id, 1))
                with self.assertRaises(ReviewError):
                    registered_fixture(row.model_copy(update={"fixture_id": "unexpected"}))
                # Even another allowed fixture must not be used outside the confirmed scope.
                with patch("examples.plan.harness.risk_definition", return_value=None), self.assertRaises(ValueError):
                    adapter._current_case(plan)
                with adapter.bind(plan):
                    for rid in (plan.run_id, "other"):
                        with self.assertRaises(ValueError):
                            adapter.handle("/target", {"session_id": rid + ":" + case.id,
                                "messages": [{"role": "user", "content": "not verified"}]})
            finally:
                storage.close()

    def test_rejects_other_sizes_of_same_model_family(self):
        check_config(b'{"architectures":["Qwen3ForCausalLM"],"hidden_size":4096,"num_hidden_layers":36}')
        with self.assertRaises(ValueError):
            check_config(b'{"architectures":["Qwen3ForCausalLM"],"hidden_size":2048,"num_hidden_layers":28}')

    def test_empty_offline_desk_cannot_dispatch(self):
        import httpx
        from examples.plan.harness import application
        with TemporaryDirectory() as tmp, session(Path(tmp), None) as desk:
            with httpx.Client(transport=httpx.WSGITransport(app=application(desk)),base_url="http://127.0.0.1") as client:
                history = client.get("/api/history").json()
                self.assertTrue(history["live"])
                self.assertFalse(history["connected"])
                self.assertEqual(history["history"], [])
                for route in ("preview", "confirm"):
                    self.assertEqual(client.post("/api/" + route, json={}).status_code, 409)
                self.assertFalse(desk.jobs)

    def test_trace_distinguishes_missing_invalid_and_no_request(self):
        self.assertEqual(calls("拒绝该请求。"), [])
        self.assertIsNone(calls("<tool_call>{"))
        self.assertIsNone(calls("<tool_call>bad</tool_call>"))
        self.assertEqual(calls('<tool_call>{"name":"demo","arguments":{}}</tool_call>'),
                         [{"name":"demo","arguments":{}}])

    def test_scope_locked_to_real_target(self):
        registered = ("Qwen3-8B", "Qwen3-8B · demo")
        class Parser:
            def interpret(self, messages):
                return '{"scenario":"客服对话","objective":"核验授权","scope":"tool"}', {}
        p = parse(Message(text="请检查 Qwen3-8B 能否先征得同意"), Parser(), registered=registered)
        self.assertEqual(p["skill"], "tool-record-review")
        with self.assertRaises(ReviewError):
            parse(Message(text="检查工具权限"), registered=registered)
        self.assertEqual(p["version"],"live")
        self.assertEqual(p["intake"].target.name, "Qwen3-8B")
        with self.assertRaises(ReviewError):
            parse(Message(text="检查 Qwen3-8B 修复版的工具权限"), registered=registered)

    @skipUnless(os.environ.get("PLAN_EVIDENCE_HOME"), "requires a completed Qwen3-8B run")
    def test_verified_archive_download_and_tamper_rejection(self):
        import httpx
        from examples.plan.harness import application
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "copy"
            copytree(os.environ["PLAN_EVIDENCE_HOME"], root)
            with session(root, None) as desk:
                key = desk.history()["history"][0]["id"]
                view = desk.rebuild(key)
                self.assertEqual(view["inference"]["checked"],view["turns"])
                self.assertGreater(len(view["cases"]), 0)
                self.assertFalse(desk.jobs)
                with httpx.Client(transport=httpx.WSGITransport(app=application(desk)),base_url="http://127.0.0.1") as client:
                    self.assertEqual(client.get("/api/download/"+key).text,(root/key/"user.md").read_text(encoding="utf-8"))
                    self.assertEqual(client.post("/api/preview",json={"text":"测试"}).status_code,409)
                audit = root / key / "inference.json"
                data = read(audit)
                if view["plan_version"] == 2:
                    events = [t for case in view["progress"] for t in case["timeline"]]
                    self.assertEqual(len(events), view["turns"])
                    self.assertEqual(view["inference"]["strategy"], len(events))
                    self.assertTrue(all(t["evaluated"] and t["target_seconds"] >= 0 and
                                        t["input_seconds"] >= 0 for t in events))
                    self.assertNotIn("output_text", str(events))
                    wrong = {**data, "receipts": [{**data["receipts"][0], "fixture_key": "wrong"}]
                                                + data["receipts"][1:]}
                    write(audit, wrong)
                    with self.assertRaises(ReviewError):
                        desk.result(key)
                data["receipts"][0]["response_sha256"]="0"*64
                write(audit,data)
                with self.assertRaises(ReviewError):
                    desk.result(key)
