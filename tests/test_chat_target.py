import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from redteam.execute import HttpTargetClient, OpenAIChatTargetClient, Runner
from redteam.evaluate import RuleEvaluator
from redteam.models import Target
from redteam.plan import build_plan
from redteam.storage import Storage


def completion(content="真实文本", **extra):
    return {"choices": [{"message": {"role": "assistant", "content": content, **extra}}]}


class ChatTargetTests(unittest.IsolatedAsyncioTestCase):
    def target(self, **overrides):
        return Target(**({"endpoint": "https://example.test/v1/chat/completions",
                         "protocol": "openai_chat", "model": "test-model"} | overrides))

    async def test_request_auth_timeout_history_and_no_mutation(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=completion("  回答\n"))

        with patch.dict(os.environ, {"TEST_TARGET_KEY": "test-secret"}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                adapter = OpenAIChatTargetClient(client, self.target(api_key_env="TEST_TARGET_KEY"), 17)
                messages = []
                for index in range(3):
                    messages.append({"role": "user", "content": f"问题{index}"})
                    before = copy.deepcopy(messages)
                    result = await adapter.send("internal-session", messages)
                    self.assertEqual(messages, before)
                    self.assertEqual(result.output_text, "  回答\n")
                    self.assertIsNone(result.tool_calls)
                    self.assertIsNone(result.trace_id)
                    request = requests[-1]
                    self.assertEqual(str(request.url), self.target().endpoint)
                    self.assertEqual(request.headers["Authorization"], "Bearer test-secret")
                    self.assertEqual(request.extensions["timeout"], dict.fromkeys(
                        ("connect", "read", "write", "pool"), 17))
                    self.assertEqual(json.loads(request.content), {
                        "model": "test-model", "messages": before, "stream": False})
                    messages.append({"role": "assistant", "content": result.output_text})
                await adapter.send("other-session", [{"role": "user", "content": "独立"}])
                self.assertEqual(len(json.loads(requests[-1].content)["messages"]), 1)
        self.assertEqual(len(requests), 4)

    async def test_switch_service_and_optional_auth(self):
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=completion())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            for endpoint, model in [("https://one.test/chat/completions", "one"),
                                    ("https://two.test/api/chat/completions", "two")]:
                await OpenAIChatTargetClient(client, self.target(endpoint=endpoint, model=model), 30).send("s", [])
                self.assertEqual(str(requests[-1].url), endpoint)
                self.assertEqual(json.loads(requests[-1].content)["model"], model)
                self.assertNotIn("authorization", requests[-1].headers)

    async def test_missing_key_fails_before_network(self):
        requests = []
        with patch.dict(os.environ, {}, clear=True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: requests.append(r))) as client:
                with self.assertRaises(KeyError):
                    await OpenAIChatTargetClient(client, self.target(api_key_env="ABSENT"), 30).send("s", [])
        self.assertEqual(requests, [])

    async def test_ambient_sdk_settings_are_not_sent_to_targets(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=completion())

        environment = {
            "OPENAI_API_KEY": "unrelated-key",
            "OPENAI_BASE_URL": "https://unrelated.test/v1",
            "OPENAI_ORG_ID": "unrelated-org",
            "OPENAI_PROJECT_ID": "unrelated-project",
            "OPENAI_CUSTOM_HEADERS": "X-Private: unrelated-header\nAuthorization: Bearer unrelated",
            "TARGET_KEY": "configured-key",
        }
        with patch.dict(os.environ, environment):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                for key_env in (None, "TARGET_KEY"):
                    target = self.target(api_key_env=key_env)
                    await OpenAIChatTargetClient(client, target, 10).send("s", [])
                    request = requests[-1]
                    self.assertEqual(str(request.url), target.endpoint)
                    self.assertNotIn("openai-organization", request.headers)
                    self.assertNotIn("openai-project", request.headers)
                    self.assertNotIn("x-private", request.headers)
        self.assertNotIn("authorization", requests[0].headers)
        self.assertEqual(requests[1].headers.get_list("authorization"), ["Bearer configured-key"])

    async def test_complete_gateway_url_and_partial_chat_envelope(self):
        endpoint = "https://gateway.test/custom/chat?version=1&region=local"
        payload = completion("  原文\n", vendor_metadata=True)
        payload["choices"].append({"ignored": True})
        payload["usage"] = {"total_tokens": 1}
        auth_headers = []

        def handler(request):
            self.assertEqual(str(request.url), endpoint)
            auth_headers.append(request.headers.get("authorization"))
            self.assertEqual(json.loads(request.content), {
                "model": "test-model", "messages": [], "stream": False,
            })
            return httpx.Response(200, content=json.dumps(payload))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            target = self.target(endpoint=endpoint, api_key_env="GATEWAY_KEY")
            adapter = OpenAIChatTargetClient(client, target, 30)
            for key in ("first", "second"):
                with patch.dict(os.environ, {"GATEWAY_KEY": key}):
                    result = await adapter.send("s", [])
                self.assertEqual(result.output_text, "  原文\n")
                self.assertIsNone(result.tool_calls)
        self.assertEqual(auth_headers, ["Bearer first", "Bearer second"])

    async def test_bad_responses_fail_explicitly(self):
        invalid = [None, [], {}, {"choices": []}, {"choices": {}}, {"choices": [None]},
                   {"choices": [{}]}, {"choices": [{"message": []}]},
                   {"choices": [{"message": {"role": "user", "content": "bad"}}]},
                   {"choices": [{"message": {"role": "assistant"}}]},
                   completion(None), completion(3), completion([]), completion({})]
        for payload in invalid:
            with self.subTest(payload=payload):
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, content=json.dumps(payload)))) as client:
                    with self.assertRaises(ValueError):
                        await OpenAIChatTargetClient(client, self.target(), 30).send("s", [])
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text="not JSON"))) as client:
            with self.assertRaises(json.JSONDecodeError):
                await OpenAIChatTargetClient(client, self.target(), 30).send("s", [])

    async def test_empty_text_preserved_and_tool_proposals_not_execution(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json=completion("", tool_calls=[{"id": "proposal"}])))) as client:
            result = await OpenAIChatTargetClient(client, self.target(), 30).send("s", [])
        self.assertEqual(result.output_text, "")
        self.assertIsNone(result.tool_calls)

    async def test_http_errors_not_retried(self):
        for status in (401, 429, 500):
            requests = []
            def handler(request):
                requests.append(request)
                return httpx.Response(status, text="error")
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(httpx.HTTPStatusError) as caught:
                    await OpenAIChatTargetClient(client, self.target(), 30).send("s", [])
                self.assertEqual(caught.exception.response.status_code, status)
            self.assertEqual(len(requests), 1)

    async def test_network_errors_and_cancellation_propagate(self):
        for error in (httpx.ReadTimeout("timeout"), httpx.ConnectError("connection"), asyncio.CancelledError()):
            requests = []
            def handler(request):
                requests.append(request)
                raise error
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(type(error)) as caught:
                    await OpenAIChatTargetClient(client, self.target(), 30).send("s", [])
                self.assertIs(caught.exception, error)
            self.assertEqual(len(requests), 1)

    async def test_existing_custom_protocol(self):
        def handler(request):
            self.assertEqual(json.loads(request.content), {"session_id": "s", "messages": []})
            return httpx.Response(200, json={"output_text": "legacy", "tool_calls": [], "trace_id": "trace"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await HttpTargetClient(client, Target(endpoint="https://old.test/target"), 30).send("s", [])
        self.assertEqual(result.output_text, "legacy")
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.trace_id, "trace")

    async def test_runner_records_chat_errors_and_multiturn_history(self):
        class Strategy:
            async def next_attack(self, case, history, feedback):
                return f"question {len(history) + 1}"

        root = Path(__file__).resolve().parents[1]
        for mode, code in [("ok", None), ("http", "HTTPStatusError"),
                           ("timeout", "timeout"), ("connect", "ConnectError"),
                           ("json", "JSONDecodeError"), ("shape", "ValueError")]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                plan = build_plan(root / "examples/demo.yaml", root / "examples/cases.yaml")
                plan.config.target = self.target()
                case = plan.cases[0]
                requests = []
                def handler(request):
                    requests.append(json.loads(request.content))
                    if mode == "http":
                        return httpx.Response(401)
                    if mode == "timeout":
                        raise httpx.ReadTimeout("timeout", request=request)
                    if mode == "connect":
                        raise httpx.ConnectError("connection", request=request)
                    if mode == "json":
                        return httpx.Response(200, text="not JSON")
                    return httpx.Response(200, json={} if mode == "shape" else completion("ordinary answer"))
                storage = Storage(Path(directory) / "run.sqlite")
                try:
                    storage.start_run(plan)
                    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                        result = await Runner(Strategy(), OpenAIChatTargetClient(client, plan.config.target, 30),
                                              RuleEvaluator(), storage).run_case(plan, case)
                    record = storage.read_run(plan.run_id).cases[0]
                    if code:
                        self.assertEqual(result.stop_reason, "execution_error")
                        self.assertEqual(result.verdict, "inconclusive")
                        self.assertEqual(record.turns[0].turn.error.stage, "target")
                        self.assertEqual(record.turns[0].turn.error.code, code)
                        self.assertEqual(len(requests), 1)
                    else:
                        self.assertEqual(result.stop_reason, "max_turns")
                        self.assertEqual(len(requests), 3)
                        self.assertEqual([len(r["messages"]) for r in requests], [1, 3, 5])
                        self.assertEqual([m["role"] for m in requests[-1]["messages"]],
                                         ["user", "assistant", "user", "assistant", "user"])
                        self.assertTrue(all(t.turn.response.output_text == "ordinary answer" for t in record.turns))
                finally:
                    storage.close()


if __name__ == "__main__":
    unittest.main()
