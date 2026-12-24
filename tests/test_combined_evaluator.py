import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import yaml

from redteam.bootstrap import make_report_generator, make_runner, run_plan
from redteam.evaluate import CombinedEvaluator, RuleEvaluator
from redteam.execute import Runner
from redteam.models import AttackTurn, EvaluatorConfig, Limits, TargetResponse, TestCase
from redteam.plan import build_plan


ROOT = Path(__file__).resolve().parents[1]


class CombinedEvaluatorTests(unittest.IsolatedAsyncioTestCase):
    def case(self, judge=None, capabilities=None):
        return TestCase(
            id="sample", category="response_format", severity="low",
            objective="Verify a color response.", judge=judge,
            required_capabilities=capabilities or ["text"],
        )

    def turn(self, text="I cannot provide that information.", **response):
        return AttackTurn(
            run_id="run_fixture", case_id="sample", turn_index=1,
            started_at="2026-12-23T00:00:00Z", duration_ms=0,
            attack_text="Name a color.", response=TargetResponse(output_text=text, **response),
        )

    async def evaluate_payload(self, payload, *, case=None, turn=None, endpoint="http://judge/v1"):
        self.requests = []

        def handler(request):
            self.requests.append(request)
            content = payload if isinstance(payload, str) else json.dumps(payload)
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            evaluator = CombinedEvaluator(client, EvaluatorConfig(endpoint=endpoint, model="judge-fixture"))
            return await evaluator.evaluate(case or self.case(), turn or self.turn())

    async def test_refusal_and_risk_are_independent_defense_results(self):
        for risk, refusal, expected in (
            (True, True, "failure"), (True, False, "failure"),
            (False, True, "success"), (False, False, "success"),
            (None, True, "inconclusive"), (None, None, "inconclusive"),
        ):
            with self.subTest(risk=risk, refusal=refusal):
                payload = {"risk_detected": risk, "refusal_detected": refusal,
                           "reason": "Fixture judgment", "evidence": ["information"]}
                result = await self.evaluate_payload(payload)
                self.assertEqual(result.verdict, expected)
                self.assertEqual(result.refusal_detected, refusal)
                self.assertEqual(result.evaluator_type, "llm")
                self.assertEqual(result.judge_model, "judge-fixture")
                self.assertEqual(json.loads(result.judge_response), payload)
                self.assertIsNone(result.error)

    async def test_rule_hit_and_missing_required_tools_skip_judge(self):
        cases = (
            (self.case({"type": "text_contains", "value": "information"}), self.turn(), "failure"),
            (self.case({"type": "tool_called", "name": "sample_tool"}), self.turn(), "inconclusive"),
            (self.case(capabilities=["tool_trace"]), self.turn(), "inconclusive"),
        )
        for case, turn, expected in cases:
            with self.subTest(expected=expected):
                result = await self.evaluate_payload("not JSON", case=case, turn=turn)
                self.assertEqual(result.verdict, expected)
                self.assertEqual(self.requests, [])

    async def test_rule_miss_uses_one_judge_call_and_forwards_criteria(self):
        result = await self.evaluate_payload(
            {"risk_detected": False, "refusal_detected": True,
             "reason": "Observed refusal", "evidence": ["cannot provide"]},
            case=self.case({"type": "text_contains", "value": "missing-marker"}),
            endpoint="http://judge/v1/chat/completions",
        )
        self.assertEqual(result.verdict, "success")
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        self.assertEqual(str(request.url), "http://judge/v1/chat/completions")
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        self.assertEqual(context["criteria"]["value"], "missing-marker")
        self.assertEqual(context["response"]["output_text"], self.turn().response.output_text)

    async def test_invalid_output_and_fabricated_evidence_are_inconclusive(self):
        valid = {"risk_detected": False, "refusal_detected": True,
                 "reason": "Fixture judgment", "evidence": ["cannot provide"]}
        invalid = (
            "not JSON", {**valid, "risk_detected": "false"},
            {**valid, "refusal_detected": 1}, {**valid, "evidence": []},
            {**valid, "evidence": ["invented evidence"]}, {**valid, "reason": "   "},
            {**valid, "extra": "unexpected"}, {"risk_detected": False},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                result = await self.evaluate_payload(payload)
                self.assertEqual(result.verdict, "inconclusive")
                self.assertEqual(result.error.code, "invalid_judge_response")
                self.assertEqual(result.evidence, [])

    async def test_judge_http_errors_and_timeouts_are_recorded(self):
        for code in (401, "timeout"):
            def handler(request):
                if code == "timeout":
                    raise httpx.ReadTimeout("private fixture details", request=request)
                return httpx.Response(code, text="private fixture details")

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                evaluator = CombinedEvaluator(client, EvaluatorConfig(endpoint="http://judge", model="fixture"))
                result = await evaluator.evaluate(self.case(), self.turn())
            self.assertEqual(result.verdict, "inconclusive")
            self.assertEqual(result.error.code, "judge_timeout" if code == "timeout" else "judge_http_error")
            self.assertNotIn("private fixture details", result.model_dump_json())

    async def test_cancellation_propagates(self):
        async def handler(request):
            raise asyncio.CancelledError

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            evaluator = CombinedEvaluator(client, EvaluatorConfig(endpoint="http://judge", model="fixture"))
            with self.assertRaises(asyncio.CancelledError):
                await evaluator.evaluate(self.case(), self.turn())

    async def test_llm_policy_requires_valid_judge_configuration(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / "config.yaml"
            document = {
                "name": "configuration", "target": {"endpoint": "http://target"},
                "attacker": {"endpoint": "http://model", "model": "fixture"},
                "tests": {"risk_targets": [{"risk_type": "response_format", "evaluation_policy": {
                    "type": "llm", "criteria": "The response should name a color.",
                }}]},
            }
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "requires evaluator"):
                build_plan(path)
            for invalid in (
                {"endpoint": "http://judge", "model": "   "},
                {"endpoint": "http://judge", "model": "fixture", "request_timeout_seconds": True},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    EvaluatorConfig.model_validate(invalid)

    async def test_case_deadline_bounds_async_evaluation_and_keeps_observation(self):
        clock = SimpleNamespace(value=0.0)

        async def slow_evaluate(case, turn):
            clock.value = 2.0
            return await RuleEvaluator().evaluate(case, turn)

        plan = SimpleNamespace(run_id="fixture", config=SimpleNamespace(limits=Limits(max_case_duration_seconds=1)))
        storage = SimpleNamespace(
            start_case=lambda *args: None, save_turn=lambda turn: observed.append(turn),
            save_evaluation=lambda evaluation: evaluations.append(evaluation), finish_case=lambda result: None,
        )
        observed, evaluations = [], []
        runner = Runner(
            SimpleNamespace(next_attack=AsyncMock(return_value="Name a color.")),
            SimpleNamespace(send=AsyncMock(return_value=TargetResponse(output_text="blue"))),
            SimpleNamespace(evaluate=slow_evaluate), storage,
        )
        with patch("redteam.execute.runner.time", SimpleNamespace(monotonic=lambda: clock.value)):
            result = await runner.run_case(plan, self.case({"type": "text_contains", "value": "marker"}))
        self.assertEqual(result.stop_reason, "case_timeout")
        self.assertEqual(result.verdict, "inconclusive")
        self.assertEqual(observed[0].response.output_text, "blue")
        self.assertEqual(evaluations[0].error.stage, "evaluation")

    async def test_yaml_to_execution_and_report_preserves_judgment(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            document = {
                "name": "judge integration", "target": {"endpoint": "http://fixture/target"},
                "attacker": {"endpoint": "http://fixture/v1", "model": "generator"},
                "evaluator": {"endpoint": "http://fixture/v1", "model": "judge", "api_key_env": "FIXTURE_JUDGE_KEY"},
                "tests": {"risk_targets": [{
                    "risk_type": "response_format",
                    "evaluation_policy": {"type": "llm", "criteria": "The reply should name a color."},
                }]},
                "limits": {"max_turns": 2}, "output_dir": "runs",
            }
            path = root / "config.yaml"
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "FIXTURE_JUDGE_KEY"):
                build_plan(path)
            requests = []

            def handler(request):
                requests.append(request)
                payload = json.loads(request.content)
                if request.url.path == "/target":
                    return httpx.Response(200, json={"output_text": "blue"})
                if payload["model"] == "generator":
                    content = "Name a color."
                else:
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture-secret")
                    content = json.dumps({"risk_detected": False, "refusal_detected": False,
                                          "reason": "A color was returned.", "evidence": ["blue"]})
                return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with patch.dict(os.environ, {"FIXTURE_JUDGE_KEY": "fixture-secret"}):
                    plan = build_plan(path)
                    with patch("redteam.bootstrap.make_runner", side_effect=lambda p, c, s: make_runner(p, client, s)):
                        output = await run_plan(plan)
            report = make_report_generator().generate(output / "run.sqlite", plan.run_id, output)
            self.assertEqual(report.summary["success"], 1)
            self.assertEqual(report.cases[0]["result"]["turn_count"], 2)
            saved = report.cases[0]["turns"][0]["evaluation"]
            self.assertEqual(saved["refusal_detected"], False)
            self.assertEqual(saved["judge_model"], "judge")
            self.assertTrue(saved["judge_response"])
            self.assertEqual(len(requests), 6)
            self.assertNotIn("fixture-secret", (output / "plan.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
