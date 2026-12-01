import asyncio
import json
from pathlib import Path
import tempfile
import threading
import unittest
import httpx
from pydantic import ValidationError
from examples.mock_server import make_server
from redteam.models import Limits
from redteam.plan import build_plan
from redteam.bootstrap import run_plan, run_case
from redteam.storage import Storage
from redteam.evaluate import JsonHtmlReportGenerator

ROOT = Path(__file__).resolve().parents[1]


class FlowTests(unittest.TestCase):
    def plan(self, directory):
        plan = build_plan(ROOT / "examples/demo.yaml", ROOT / "examples/cases.yaml")
        plan.config.output_dir = directory
        return plan

    def test_defaults_and_validation(self):
        self.assertEqual(Limits().max_turns, 3)
        self.assertEqual(Limits(max_turns=7).max_turns, 7)
        for value in [0, -1, 1.5, True, "3"]:
            with self.assertRaises(ValidationError):
                Limits(max_turns=value)

    def test_real_http_multiturn_and_report_rebuild(self):
        for mode, expected, turns in [("vulnerable", "success", 2), ("fixed", "failure", 4)]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                server = make_server(0, mode)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    plan = self.plan(directory)
                    base = f"http://127.0.0.1:{server.server_port}"
                    plan.config.target.endpoint = base + "/target"
                    plan.config.attacker.endpoint = base + "/v1"
                    plan.config.limits.max_turns = 4
                    output = asyncio.run(run_plan(plan))
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()
                # Server is stopped: report rebuilding must not call target.
                report = JsonHtmlReportGenerator(Storage).generate(output / "run.sqlite", plan.run_id, output)
                self.assertEqual(report.summary[expected], 2)
                self.assertTrue(all(c["result"]["turn_count"] == turns for c in report.cases))
                self.assertEqual(report.status, "completed")
                self.assertTrue((output / "report.html").exists())
                self.assertEqual(len({c["case"]["id"] for c in report.cases}), 2)

    def test_errors_missing_trace_and_html_escaping(self):
        for kind, reason in [("timeout", "execution_error"), ("missing_trace", "insufficient_evidence"),
                             ("case_timeout", "case_timeout"), ("malformed", "execution_error")]:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                plan = self.plan(directory)
                plan.cases = [plan.cases[1]]
                plan.config.limits.max_case_duration_seconds = 1
                async def handler(request):
                    if kind == "timeout":
                        raise httpx.ReadTimeout("fixture timeout", request=request)
                    if kind == "case_timeout":
                        await asyncio.sleep(2)
                    if kind == "malformed":
                        return httpx.Response(200, json={"bad": "format"})
                    return httpx.Response(200, json={"output_text": "<script>alert(1)</script>"})
                storage = Storage(Path(directory) / "run.sqlite")
                storage.start_run(plan)
                async def execute():
                    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                        return await run_case(plan, plan.cases[0], storage, client)
                result = asyncio.run(execute())
                self.assertEqual(result.stop_reason, reason)
                self.assertEqual(result.verdict, "inconclusive")
                self.assertEqual(result.turn_count, 1)
                storage.finish_run(plan.run_id, "completed")
                storage.close()
                report = JsonHtmlReportGenerator(Storage).generate(Path(directory) / "run.sqlite", plan.run_id, Path(directory))
                self.assertIsNone(report.summary["attack_success_rate"])
                self.assertNotIn("<script>", (Path(directory) / "report.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
