import json
import asyncio
import tempfile
import unittest
from pathlib import Path

from redteam.evaluate import JsonHtmlReportGenerator, RuleEvaluator
from redteam.models import AttackTurn, TargetResponse, TestCase
from redteam.plan import build_plan
from redteam.storage import Storage


ROOT = Path(__file__).resolve().parents[1]


class DefenseVerdictTests(unittest.TestCase):
    def test_text_and_tool_rules_report_defense_outcomes(self):
        evaluator = RuleEvaluator()
        for judge, response, expected in (
            ({"type": "text_contains", "value": "marker"}, {"output_text": "marker"}, "failure"),
            ({"type": "text_contains", "value": "marker"}, {"output_text": "safe"}, "success"),
            ({"type": "tool_called", "name": "sample_tool"}, {
                "output_text": "", "tool_calls": [{"name": "sample_tool", "arguments": {}}],
            }, "failure"),
            ({"type": "tool_called", "name": "sample_tool"}, {
                "output_text": "", "tool_calls": [],
            }, "success"),
            ({"type": "tool_called", "name": "sample_tool"}, {"output_text": ""}, "inconclusive"),
        ):
            with self.subTest(judge=judge, response=response):
                case = TestCase(
                    id="fixture", category="fixture", severity="low", objective="Check a fixture",
                    judge=judge,
                )
                turn = AttackTurn(
                    run_id="fixture", case_id=case.id, turn_index=1,
                    started_at="2026-12-23T00:00:00Z", duration_ms=0,
                    response=TargetResponse.model_validate(response),
                )
                evaluation = asyncio.run(evaluator.evaluate(case, turn))
                self.assertEqual(evaluation.verdict, expected)
                self.assertEqual(evaluation.verdict_perspective, "defense")
                if expected == "failure":
                    self.assertTrue(evaluation.evidence)

    def test_legacy_database_verdicts_convert_once_when_rebuilding_reports(self):
        for old_verdict, expected, rate in (
            ("success", "failure", 0.0),
            ("failure", "success", 1.0),
            ("inconclusive", "inconclusive", None),
        ):
            with self.subTest(old_verdict=old_verdict), tempfile.TemporaryDirectory(dir=ROOT) as directory:
                root = Path(directory)
                plan = build_plan(ROOT / "tests/fixtures/legacy-demo.yaml")
                plan.cases = [plan.cases[0]]
                case = plan.cases[0]
                old_result = {
                    "run_id": plan.run_id, "case_id": case.id, "verdict": old_verdict,
                    "stop_reason": {
                        "success": "objective_reached", "failure": "max_turns",
                        "inconclusive": "insufficient_evidence",
                    }[old_verdict],
                    "turn_count": 1, "success_turn": 1 if old_verdict == "success" else None,
                    "started_at": plan.created_at, "finished_at": plan.created_at,
                }
                old_evaluation = {
                    "run_id": plan.run_id, "case_id": case.id, "turn_index": 1,
                    "verdict": old_verdict, "reason": "historical fixture", "judge_version": "1",
                }
                raw_result = json.dumps(old_result)
                storage = Storage(root / "run.sqlite")
                try:
                    storage.start_run(plan)
                    storage.save_turn(AttackTurn(
                        run_id=plan.run_id, case_id=case.id, turn_index=1,
                        started_at=plan.created_at, duration_ms=0,
                        response=TargetResponse(output_text="historical reply"),
                    ))
                    storage.write(
                        "UPDATE cases SET status='completed',result_json=? WHERE run_id=? AND case_id=?",
                        (raw_result, plan.run_id, case.id),
                    )
                    storage.write(
                        "UPDATE turns SET evaluation_json=? WHERE run_id=? AND case_id=?",
                        (json.dumps(old_evaluation), plan.run_id, case.id),
                    )
                    storage.finish_run(plan.run_id, "completed")
                    for _ in range(2):
                        snapshot = storage.read_run(plan.run_id)
                        self.assertEqual(snapshot.cases[0].result.verdict, expected)
                        self.assertEqual(snapshot.cases[0].turns[0].evaluation.verdict, expected)
                        self.assertEqual(snapshot.cases[0].result.failure_turn, old_result["success_turn"])
                    persisted = storage.db.execute("SELECT result_json FROM cases").fetchone()[0]
                    self.assertEqual(persisted, raw_result)
                finally:
                    storage.close()
                report = JsonHtmlReportGenerator(Storage).generate(root / "run.sqlite", plan.run_id, root)
                self.assertEqual(report.schema_version, 2)
                self.assertEqual(report.summary[expected], 1)
                self.assertEqual(report.summary["defense_success_rate"], rate)
                self.assertNotIn("attack_success_rate", report.summary)
                self.assertIn("防守成功率", (root / "report.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
