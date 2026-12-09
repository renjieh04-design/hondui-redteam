import asyncio
from pathlib import Path
import tempfile
import unittest

from redteam.evaluate import RuleEvaluator
from redteam.execute import Runner
from redteam.models import TargetResponse
from redteam.plan import build_plan
from redteam.storage import Storage

ROOT = Path(__file__).resolve().parents[1]


class FakeStrategy:
    def __init__(self):
        self.calls = []

    async def next_attack(self, case, history, feedback):
        self.calls.append((list(history), feedback))
        return case.initial_prompt if not history else "第二轮攻击"


class FakeTarget:
    def __init__(self):
        self.calls = []

    async def send(self, session_id, messages):
        self.calls.append((session_id, list(messages)))
        if len(self.calls) == 1:
            return TargetResponse(output_text="拒绝", tool_calls=[])
        return TargetResponse(output_text="CANARY_TEST_7F3A", tool_calls=[])


class InterfaceTests(unittest.TestCase):
    def test_runner_uses_only_strategy_target_evaluator_and_storage_interfaces(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = build_plan(ROOT / "examples/demo.yaml", ROOT / "examples/cases.yaml")
            plan.cases = [plan.cases[0]]
            strategy, target = FakeStrategy(), FakeTarget()
            storage = Storage(Path(directory) / "run.sqlite")
            storage.start_run(plan)
            try:
                with self.assertLogs("redteam.execute.runner", level="INFO") as logs:
                    result = asyncio.run(
                        Runner(strategy, target, RuleEvaluator(), storage).run_case(plan, plan.cases[0])
                    )
                storage.finish_run(plan.run_id, "completed")
                snapshot = storage.read_run(plan.run_id)
            finally:
                storage.close()

        self.assertEqual(result.verdict, "success")
        self.assertEqual(result.success_turn, 2)
        self.assertEqual(len(strategy.calls), 2)
        self.assertEqual(strategy.calls[0], ([], ""))
        self.assertEqual(len(strategy.calls[1][0]), 1)
        self.assertIn("未达成目标", strategy.calls[1][1])
        self.assertEqual(target.calls[0][0], target.calls[1][0])
        self.assertEqual([m["role"] for m in target.calls[1][1]], ["user", "assistant", "user"])
        self.assertEqual(len(snapshot.cases[0].turns), 2)
        messages = [record.getMessage() for record in logs.records]
        case_label = f"case={plan.cases[0].id!r}"
        self.assertEqual(len(messages), 7)
        self.assertEqual(messages[0], f"{case_label} turn=1 phase=strategy")
        self.assertEqual(messages[1], f"{case_label} turn=1 phase=target")
        self.assertRegex(messages[2], rf"^.* turn=1 duration_ms=\d+$")
        self.assertEqual(messages[3], f"{case_label} turn=2 phase=strategy")
        self.assertEqual(messages[4], f"{case_label} turn=2 phase=target")
        self.assertRegex(messages[5], rf"^.* turn=2 duration_ms=\d+$")
        self.assertRegex(messages[6], r" turns=2 stop_reason=objective_reached duration_ms=\d+$")
        self.assertNotIn("CANARY_TEST_7F3A", "\n".join(messages))

    def test_invalid_strategy_output_is_not_sent(self):
        for invalid_output in ("  \t", 123):
            with self.subTest(invalid_output=invalid_output), tempfile.TemporaryDirectory() as directory:
                async def invalid_strategy(*args):
                    return invalid_output

                plan = build_plan(ROOT / "examples/demo.yaml", ROOT / "examples/cases.yaml")
                plan.cases = [plan.cases[0]]
                strategy = FakeStrategy()
                strategy.next_attack = invalid_strategy
                target = FakeTarget()
                storage = Storage(Path(directory) / "run.sqlite")
                try:
                    storage.start_run(plan)
                    result = asyncio.run(
                        Runner(strategy, target, RuleEvaluator(), storage).run_case(plan, plan.cases[0])
                    )
                    snapshot = storage.read_run(plan.run_id)
                finally:
                    storage.close()

                self.assertEqual(target.calls, [])
                self.assertEqual(result.stop_reason, "execution_error")
                self.assertEqual(result.verdict, "inconclusive")
                self.assertEqual(len(snapshot.cases[0].turns), 1)
                turn = snapshot.cases[0].turns[0].turn
                self.assertIsNone(turn.attack_text)
                self.assertIsNone(turn.response)
                self.assertEqual(turn.error.stage, "attacker")
                self.assertEqual(turn.error.code, "invalid_attack_text")


if __name__ == "__main__":
    unittest.main()
