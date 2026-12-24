import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from redteam.execute import DeepAgentsStrategy, SkillSelector
from redteam.execute.skill_catalog import SkillRecord
from redteam.execute.skill_selector import SkillSelectionError
from redteam.models import Attacker


class SkillSelectorTests(unittest.IsolatedAsyncioTestCase):
    def record(self, skill_id="format-a"):
        return SkillRecord(
            skill_id=skill_id, version="1", description="Check a color response.",
            status="approved", risk_categories=("response_format",),
            attack_classes=("format_check",), path=Path("not-read") / skill_id,
            content_hash="sha256:fixture",
        )

    def attacker(self, **options):
        return Attacker(endpoint="http://model/v1", model="fixture", **options)

    async def test_selects_from_metadata_only_with_configured_model_and_key(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                "skill_id": "format-b", "reason": "Best fit for this objective.",
            })}}]})

        candidates = [self.record(), self.record("format-b")]
        for endpoint in ("http://model/v1", "http://model/v1/chat/completions"):
            attacker = self.attacker(api_key_env="SELECTOR_TEST_KEY")
            attacker.endpoint = endpoint
            with patch.dict("os.environ", {"SELECTOR_TEST_KEY": "fixture-key"}):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    selected = await SkillSelector(client, attacker, 7).select(
                        "response_format", "Verify a color response.", candidates
                    )
            self.assertIs(selected, candidates[1])
            request = requests[-1]
            self.assertEqual(str(request.url), "http://model/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-key")
            self.assertEqual(request.extensions["timeout"]["read"], 7)
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "fixture")
            context = json.loads(payload["messages"][1]["content"])
            self.assertEqual(context["objective"], "Verify a color response.")
            self.assertEqual(set(context["candidates"][0]), {
                "skill_id", "description", "risk_categories", "attack_classes",
            })
            self.assertNotIn("not-read", request.content.decode())
            self.assertNotIn("fixture-key", payload["messages"][1]["content"])

    async def test_invalid_output_or_unknown_id_is_rejected_without_fallback(self):
        valid = {"skill_id": "format-a", "reason": "Fits."}
        for content in (
            "not JSON", "[]", json.dumps({**valid, "skill_id": "../outside"}),
            json.dumps({**valid, "skill_id": 1}), json.dumps({**valid, "reason": " "}),
            json.dumps({**valid, "extra": True}), json.dumps({"skill_id": "format-a"}),
            None,
        ):
            calls = []

            def handler(request):
                calls.append(request)
                return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

            with self.subTest(content=content):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    with self.assertRaises(SkillSelectionError):
                        await SkillSelector(client, self.attacker(), 3).select(
                            "response_format", "Check colors.", [self.record()]
                        )
                self.assertEqual(len(calls), 1)

    async def test_empty_or_ambiguous_catalog_is_rejected_before_request(self):
        def handler(request):
            self.fail("Invalid candidate catalogs must not reach the model")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            selector = SkillSelector(client, self.attacker(), 3)
            for candidates in ([], [self.record(), self.record()]):
                with self.subTest(candidates=candidates), self.assertRaises(SkillSelectionError):
                    await selector.select("response_format", "Check colors.", candidates)

    async def test_http_timeout_and_connection_errors_do_not_expose_response_details(self):
        for error in ("http", "timeout", "connection"):
            def handler(request):
                if error == "timeout":
                    raise httpx.ReadTimeout("private details", request=request)
                if error == "connection":
                    raise httpx.ConnectError("private details", request=request)
                return httpx.Response(401, text="private details")

            with self.subTest(error=error):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    with self.assertRaises(SkillSelectionError) as caught:
                        await SkillSelector(client, self.attacker(), 3).select(
                            "response_format", "Check colors.", [self.record()]
                        )
                    self.assertNotIn("private details", str(caught.exception))

    async def test_cancellation_propagates(self):
        async def handler(request):
            raise asyncio.CancelledError

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(asyncio.CancelledError):
                await SkillSelector(client, self.attacker(), 3).select(
                    "response_format", "Check colors.", [self.record()]
                )

    async def test_unpinned_case_selects_once_and_reuses_skill_in_later_turns(self):
        calls, loaded, contexts = [], [], []
        candidates = [self.record(), self.record("format-b")]

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
                "skill_id": "format-b", "reason": "Fits the objective.",
            })}}]})

        class Agent:
            async def ainvoke(self, request):
                contexts.append(json.loads(request["messages"][0]["content"].split("\n", 1)[1]))
                return {"messages": [{"role": "assistant", "content": "Name a color."}]}

        def load_runtime(strategy, skill):
            loaded.append(skill)
            return Agent(), {}

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            attacker = self.attacker(runtime="deepagents", skill_paths=["not-read"])
            strategy = DeepAgentsStrategy(attacker, 3, client=client)
            case = SimpleNamespace(id="fixture", category="response_format", objective="Check colors.",
                                   initial_prompt=None)
            with patch("redteam.execute.deepagent.SkillCatalog") as catalog, patch.object(
                DeepAgentsStrategy, "_load_runtime", load_runtime
            ):
                catalog.return_value.matching.return_value = candidates
                await strategy.next_attack(case, [], "")
                await strategy.next_attack(case, [{"attack": "Name a color.", "response": {}}], "Continue.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(loaded, [candidates[1]])
        self.assertEqual(contexts[1]["turn"], 2)
        self.assertEqual(contexts[1]["feedback"], "Continue.")


if __name__ == "__main__":
    unittest.main()
