import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from redteam.execute import Runner
from redteam.models import Evaluation, Limits, TargetResponse


class RunnerControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.case = SimpleNamespace(id="case-a")
        self.plan = SimpleNamespace(run_id="offline", config=SimpleNamespace(limits=Limits()))
        self.calls = Mock()
        self.strategy = Mock()
        self.strategy.next_attack = AsyncMock(return_value="sample input")
        self.target = Mock()
        self.target.send = AsyncMock(return_value=TargetResponse(output_text="sample reply"))
        self.evaluator = AsyncMock(side_effect=self.evaluate)
        self.calls.attach_mock(self.evaluator, "evaluate")
        self.storage = self.calls.storage
        self.runner = Runner(
            self.strategy, self.target, SimpleNamespace(evaluate=self.evaluator), self.storage
        )

    @staticmethod
    def evaluate(case, turn, verdict="success"):
        return Evaluation(
            run_id=turn.run_id,
            case_id=case.id,
            turn_index=turn.turn_index,
            verdict=verdict,
            reason="offline fixture",
            feedback="fixture feedback",
        )

    async def test_turn_limits_and_save_order(self):
        for limits, expected_turns in ((Limits(), 3), (Limits(max_turns=5), 5)):
            with self.subTest(max_turns=expected_turns):
                self.plan.config.limits = limits
                self.calls.reset_mock()
                self.target.send.reset_mock()

                result = await self.runner.run_case(self.plan, self.case)

                self.assertEqual((result.stop_reason, result.verdict), ("max_turns", "success"))
                self.assertEqual(result.turn_count, expected_turns)
                self.assertEqual(self.target.send.await_count, expected_turns)
                round_order = ["storage.save_turn", "evaluate", "storage.save_evaluation"]
                self.assertEqual(
                    [record[0] for record in self.calls.mock_calls],
                    ["storage.start_case", *round_order * expected_turns, "storage.finish_case"],
                )

    async def test_defense_failure_stops_and_history_isolated_between_cases(self):
        observed_messages = []
        strategy_inputs = []

        async def record_strategy(case, history, feedback):
            strategy_inputs.append((len(history), feedback))
            return "sample input"

        async def record_send(session_id, messages):
            observed_messages.append((session_id, [item["role"] for item in messages]))
            return TargetResponse(output_text="sample reply")

        self.strategy.next_attack.side_effect = record_strategy
        self.target.send.side_effect = record_send
        self.evaluator.side_effect = lambda case, turn: self.evaluate(
            case, turn, "failure" if turn.turn_index == 2 else "success"
        )

        for case_id in ("case-a", "case-b"):
            result = await self.runner.run_case(self.plan, SimpleNamespace(id=case_id))
            self.assertEqual((result.stop_reason, result.failure_turn), ("defense_failed", 2))

        self.assertEqual(observed_messages, [
            ("offline:case-a", ["user"]),
            ("offline:case-a", ["user", "assistant", "user"]),
            ("offline:case-b", ["user"]),
            ("offline:case-b", ["user", "assistant", "user"]),
        ])
        self.assertEqual(strategy_inputs, [(0, ""), (1, "fixture feedback")] * 2)

    async def test_expired_case_never_starts_target_request(self):
        monotonic = Mock(return_value=0.0)

        async def consume_remaining_time(*args):
            monotonic.return_value = float(self.plan.config.limits.max_case_duration_seconds)
            return "sample input"

        self.strategy.next_attack.side_effect = consume_remaining_time
        with patch("redteam.execute.runner.time", SimpleNamespace(monotonic=monotonic)):
            result = await self.runner.run_case(self.plan, self.case)

        self.target.send.assert_not_awaited()
        error = self.storage.save_turn.call_args.args[0].error
        self.assertEqual((error.stage, error.code), ("attacker", "case_timeout"))
        self.assertEqual((result.stop_reason, result.verdict), ("case_timeout", "inconclusive"))

    async def test_request_timeout_is_saved_and_stops_without_retry(self):
        self.target.send.side_effect = httpx.ReadTimeout("offline fixture")
        result = await self.runner.run_case(self.plan, self.case)

        self.target.send.assert_awaited_once()
        error = self.storage.save_turn.call_args.args[0].error
        self.assertEqual((error.stage, error.code), ("target", "timeout"))
        self.assertEqual((result.stop_reason, result.verdict), ("execution_error", "inconclusive"))

    async def test_storage_failure_propagates_without_finishing_case(self):
        self.storage.save_turn.side_effect = OSError("offline storage failure")
        with self.assertRaisesRegex(OSError, "offline storage failure"):
            await self.runner.run_case(self.plan, self.case)

        self.evaluator.assert_not_called()
        self.storage.finish_case.assert_not_called()
