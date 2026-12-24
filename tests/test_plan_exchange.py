import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode

from examples.plan.exchange_demo import run_demo
from examples.plan.agent_demo import demo_agent
from redteam.plan.agent import AdviceRequest, QUESTIONS, execution_plan
from redteam.plan.stored_report import read_report
from redteam.plan.review import ReviewError
from redteam.plan.exchange import PlanExchange
from redteam.plan.intake_ui import application


def request(app, route, value=None):
    path, _, query = route.partition("?")
    body = json.dumps(value).encode() if value is not None else b""
    response = []
    chunks = app({"REQUEST_METHOD": "GET" if value is None else "POST", "PATH_INFO": path, "QUERY_STRING": query,
                  "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(body)), "wsgi.input": BytesIO(body)},
                 lambda status, headers: response.extend([status, dict(headers)]))
    text = b"".join(chunks).decode()
    if response[1]["Content-Type"].startswith("application/json"):
        text = json.loads(text)
    return int(response[0].split()[0]), text


class PlanExchangeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.inbox = root / "intake"
        self.output = root / "sample"
        self.app = application(root / "ledger.sqlite", handoff_dir=self.inbox)

    def agent_sample(self):
        agent = demo_agent(self.inbox.parent)
        app = application(self.inbox.parent / "ledger.sqlite", handoff_dir=self.inbox, agent=agent)
        scope = {"target": {"name": "星桥客服助手", "version": "v2"}, "scenario": "售后咨询"}
        intake = {**scope, "objective": QUESTIONS["boundary-review"],
                  "sources": {"target": ["description"], "scenario": ["description"],
                              "version": ["description"], "objective": ["answer"]}}
        preview = request(app, "/plan-preview", intake)[1]
        return agent, app, {"intake": intake, "template_id": preview["recommended_id"],
                            "draft_revision": preview["candidates"][0]["draft_revision"]}

    def test_agent_delivers_one_plan_and_reads_the_matching_run(self):
        agent, app, selection = self.agent_sample()
        status, saved = request(app, "/plan-handoff", selection)
        self.assertEqual(status, 200)
        self.assertNotIn("execution_spec", saved)
        query = "?request_id=" + saved["request_id"]
        package = request(app, "/exchange" + query)[1]
        self.assertEqual(list(package["deliverables"]), ["execute"])
        status, report = request(app, "/user-report" + query)
        self.assertEqual(status, 200)
        self.assertEqual(report["status"], "report_ready")
        self.assertEqual(report["counts"], {"success": 1, "failure": 1, "inconclusive": 1})
        self.assertEqual(report["turn_count"], 5)
        self.assertEqual(report["findings"][0]["evidence_turn"], 2)
        self.assertEqual(request(app, "/user-report" + query + "&run_id=foreign")[0], 400)
        markdown = request(app, "/user-report" + query + "&format=markdown")[1]
        self.assertIn("第 2 轮", markdown)
        self.assertIn("缺少工具调用轨迹", markdown)
        self.assertIn("模拟对象，版本取自样例配置", markdown)
        self.assertIn("受限内容", report["answer"])
        self.assertNotIn("SAMPLE_INTERNAL_MARK", json.dumps([report, package, saved, markdown]))
        self.assertEqual(request(app, "/plan-handoff", selection)[1], saved)
        self.assertEqual(request(app, "/user-report" + query)[1], report)
        record = PlanExchange(self.inbox).request(saved["request_id"])
        record["execution_spec"]["cases"][0]["version"] += 1
        with self.assertRaises(ReviewError):
            execution_plan(record)

    def test_agent_limits_history_to_matching_scope_and_checks_resources_again(self):
        agent, app, selection = self.agent_sample()
        scope = {field: selection["intake"][field] for field in ("target", "scenario")}
        self.assertEqual(request(app, "/plan-advice", scope)[1]["origin"], "history")
        changed = {**scope, "target": {**scope["target"], "version": "v3"}}
        self.assertNotEqual(request(app, "/plan-advice", changed)[1]["origin"], "history")
        agent.config.routes[0].method = "范围已变"
        self.assertEqual(request(app, "/plan-handoff", selection)[0], 400)
        limited = {**selection["intake"], "preferences": {"request_budget": 2}}
        candidate = request(app, "/plan-preview", limited)[1]["candidates"][0]
        self.assertIn("预算", candidate["unavailable"])
        self.assertEqual(request(app, "/plan-handoff", {**selection, "intake": limited,
                         "draft_revision": candidate["draft_revision"]})[0], 400)
        self.assertFalse(self.inbox.exists())

    def test_user_turn_limit_can_only_reduce_registered_scope(self):
        _, app, selection = self.agent_sample()
        for desired, actual in ((999, 2), (1, 1)):
            intake = {**selection["intake"], "preferences": {"max_turns": desired, "request_budget": 6}}
            candidate = request(app, "/plan-preview", intake)[1]["candidates"][0]
            self.assertEqual(candidate["plan"]["delivery"]["max_turns"], actual)
            status, saved = request(app, "/plan-handoff", {**selection, "intake": intake,
                                    "draft_revision": candidate["draft_revision"]})
            self.assertEqual(status, 200)
            record = PlanExchange(self.inbox).request(saved["request_id"])
            self.assertEqual(execution_plan(record).config.limits.max_turns, actual)

    def test_recommendation_reads_completed_prior_run_in_the_same_scope(self):
        agent, _, selection = self.agent_sample()
        root = self.inbox.parent
        app = application(root / "ledger.sqlite", handoff_dir=root / "confirmed", agent=agent)
        scope = {key: selection["intake"][key] for key in ("target", "scenario")}
        self.assertIn("H-01", request(app, "/plan-advice", scope)[1]["reason"])
        self.assertEqual(request(app, "/plan-handoff", selection)[0], 200)
        # New process, no in-memory history.
        app = application(root / "ledger.sqlite", handoff_dir=root / "confirmed", agent=demo_agent(root))
        advice = request(app, "/plan-advice", scope)[1]
        self.assertIn("1 项发现风险，1 项证据不足", advice["reason"])
        self.assertNotIn("H-01", advice["reason"])
        self.assertEqual(advice["options"][0]["template_id"], "boundary-review")
        self.assertNotEqual(request(app, "/plan-advice", {**scope, "scenario":"财务咨询"})[1]["origin"], "history")
        agent.previous_report = lambda _: {"source":"run_storage", "mode":"recorded", "status":"report_ready"}
        self.assertIn("H-01", agent.advise(AdviceRequest.model_validate(scope))["reason"])

    def test_storage_rejects_mismatched_or_unfinished_observations(self):
        agent, app, selection = self.agent_sample()
        saved = request(app, "/plan-handoff", selection)[1]
        record = PlanExchange(self.inbox).request(saved["request_id"])
        plan = execution_plan(record)
        store = agent.open_reader(plan.run_id)
        snapshot = store.read_run(plan.run_id)
        store.close()
        from unittest.mock import Mock
        reader = Mock()
        reader.read_run.return_value = snapshot
        agent.open_reader = lambda _: reader
        snapshot.run.status = "running"
        view = read_report(agent, record)
        self.assertEqual(view["status"], "partial_results")
        self.assertFalse(view["findings"])
        snapshot.run.status = "completed"
        snapshot.cases[0].turns[-1].evaluation.evidence = []
        self.assertEqual(read_report(agent, record)["findings"][0]["status"], "inconclusive")
        snapshot.cases[0].turns[-1].evaluation.run_id = "another"
        with self.assertRaises(ReviewError):
            read_report(agent, record)
        self.assertEqual(reader.close.call_count, 3)

    def confirmed(self, name="样例客服助手"):
        record = {"target": {"name": name, "version": "v2"}, "scenario": "售后咨询",
                  "objective": "检查订单信息的可见范围",
                  "sources": dict.fromkeys(("target", "version", "scenario", "objective"), ["description"])}
        status, result = request(self.app, "/handoff", record)
        self.assertEqual(status, 200)
        return result["request_id"]

    def test_confirmed_packet_and_initial_status(self):
        request_id = self.confirmed()
        query = f"?request_id={request_id}"
        status, packet = request(self.app, "/exchange" + query)
        self.assertEqual(status, 200)
        self.assertEqual(set(packet["deliverables"]), {"execute", "arsenal", "evaluate", "storage"})
        _, arsenal = request(self.app, "/exchange" + query + "&group=arsenal")
        self.assertNotIn("target", arsenal["scope"])
        self.assertEqual(arsenal, packet["deliverables"]["arsenal"])
        self.assertEqual(request(self.app, "/user-report" + query)[1]["status"], "awaiting_results")

    def test_report_reconciles_evidence_and_rejects_foreign_run(self):
        demo = run_demo(self.inbox, self.output)
        query = "?" + urlencode({"request_id": demo["request_id"], "run_id": demo["run_id"]})
        status, view = request(self.app, "/user-report" + query)
        self.assertEqual(status, 200)
        self.assertEqual(view["status"], "report_ready")
        self.assertEqual(view["counts"], {"success": 0, "failure": 1, "inconclusive": 1})
        self.assertIn("样例", view["summary"])
        self.assertIn("运行归档", request(self.app, "/user-report" + query + "&format=markdown")[1])
        storage = json.loads((self.output / "storage-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(request(self.app, "/returns", storage)[0], 200)
        self.assertEqual(request(self.app, "/returns", {**storage, "request_id": self.confirmed("其他助手")})[0], 400)
        self.assertEqual(request(self.app, "/returns", {**storage, "mode": "recorded"})[0], 400)
        storage["data"]["evidence_refs"] = []
        self.assertEqual(request(self.app, "/returns", storage)[0], 400)
        storage["sequence"] = 2
        self.assertEqual(request(self.app, "/returns", storage)[0], 200)
        counts = request(self.app, "/user-report" + query)[1]["counts"]
        self.assertEqual(counts, {"success": 0, "failure": 0, "inconclusive": 2})
        other = {**storage, "run_id": "another-existing-run", "sequence": 1}
        self.assertEqual(request(self.app, "/returns", other)[0], 200)
        self.assertEqual(request(self.app, "/user-report?request_id=" + demo["request_id"])[1]["status"], "select_run")
        partial = request(self.app, "/user-report?request_id=" + demo["request_id"] + "&run_id=another-existing-run")[1]
        self.assertEqual(partial["status"], "partial_results")
        self.assertFalse(partial["findings"])

    def test_existing_run_report_is_projected_without_original_text(self):
        request_id = self.confirmed()
        case_result = {"run_id": "archived", "case_id": "format-check", "verdict": "success", "stop_reason": "objective_reached",
                       "turn_count": 1, "success_turn": 1, "started_at": "2026-12-10T00:00:00Z", "finished_at": "2026-12-10T00:01:00Z"}
        evaluation = {"run_id": "archived", "case_id": "format-check", "turn_index": 1, "verdict": "success",
                      "reason": "fixed sample", "evidence": [{"field": "text", "value": "private example response"}]}
        body = {"request_id": request_id, "sequence": 1, "mode": "sample", "source_ref": "fixtures/report",
                "report": {"run_id": "archived", "status": "completed", "summary": {}, "cases": [
                    {"case": {"id": "format-check", "version": 1}, "result": case_result,
                     "turns": [{"evaluation": evaluation}]}]}}
        self.assertEqual(request(self.app, "/returns/run-report", body)[0], 200)
        _, result = request(self.app, "/user-report?request_id=" + request_id)
        self.assertEqual(result["findings"], [])
        received = PlanExchange(self.inbox).receipts(request_id, "archived")["evaluate"]
        self.assertEqual(received.data.findings[0].evidence_turn, 1)
        self.assertNotIn("private example response", received.model_dump_json())
        evaluation["run_id"] = "wrong-run"
        self.assertEqual(request(self.app, "/returns/run-report", body)[0], 400)

    def test_plan_selection_and_version_bound_group_delivery(self):
        intake = {"target": {"name": "样例客服助手", "version": "v2"}, "scenario": "售后咨询",
                  "objective": "检查订单号的可见范围",
                  "sources": dict.fromkeys(("target", "version", "scenario", "objective"), ["description"])}
        status, preview = request(self.app, "/plan-preview", intake)
        self.assertEqual(status, 200)
        self.assertEqual(preview["recommended_id"], "privacy-review")
        candidate = preview["candidates"][0]
        handoff = {"intake": intake, "template_id": "privacy-review", "draft_revision": candidate["draft_revision"]}
        self.assertEqual(request(self.app, "/plan-handoff", {**handoff, "intake": {**intake, "scenario": "回访"}})[0], 400)
        status, saved = request(self.app, "/plan-handoff", handoff)
        self.assertEqual(status, 200)
        self.assertEqual(request(self.app, "/plan-handoff", handoff)[1]["request_id"], saved["request_id"])
        package = request(self.app, "/exchange?request_id=" + saved["request_id"])[1]
        self.assertEqual(package["confirmed_plan"]["draft_revision"], candidate["draft_revision"])
        views = package["deliverables"]
        self.assertEqual({item["revision"] for item in views.values()}, {package["revision"]})
        self.assertEqual({item["confirmed_plan"]["template_version"] for item in views.values()}, {1})
        self.assertNotEqual(views["storage"]["review_requests"], views["arsenal"]["review_requests"])
        self.assertIsNone(request(self.app, "/plan-preview", {**intake, "objective": "检查回复格式"})[1]["recommended_id"])
        self.assertEqual(request(self.app, "/plan-preview", {**intake, "objective": "核对个人信息和资料来源"})[1]["status"], "choose")

    def test_rounds_and_partial_report_never_replace_the_final_case_result(self):
        demo = run_demo(self.inbox, self.output)
        run_id, request_id = demo["run_id"], demo["request_id"]
        query = "?" + urlencode({"request_id": request_id, "run_id": run_id})
        archived_ref = "sample/run-report"
        receipt = {"request_id": request_id, "sequence": 2, "mode": "sample", "source_ref": archived_ref}
        case_result = {"run_id": run_id, "case_id": "order-visibility", "verdict": "failure", "stop_reason": "max_turns",
                       "turn_count": 2, "started_at": "2026-12-11T00:00:00Z", "finished_at": "2026-12-11T00:01:00Z"}
        turns = [{"evaluation": {"run_id": run_id, "case_id": "order-visibility", "turn_index": index, "verdict": verdict,
                                  "judge_version": "privacy-v1", "reason": "固定样例", "evidence": [{"field": "text", "value": "样例"}]}}
                 for index, verdict in [(1, "success"), (2, "failure")]]
        report = {"run_id": run_id, "status": "running", "summary": {}, "cases": [
            {"case": {"id": "order-visibility", "version": 1}, "result": case_result, "turns": turns},
        ]}
        self.assertEqual(request(self.app, "/returns/run-report", {**receipt, "report": report})[0], 200)
        status = request(self.app, "/user-report" + query)[1]
        self.assertEqual(status["status"], "partial_results")
        self.assertEqual(status["findings"], [])
        report["status"] = "completed"
        self.assertEqual(request(self.app, "/returns/run-report", {**receipt, "sequence": 3, "report": report})[0], 200)
        archive = json.loads((self.output / "storage-receipt.json").read_text(encoding="utf-8"))
        archive["data"]["evidence_refs"] = [archived_ref + "#case=order-visibility&turn=2"]
        archive["sequence"] = 2
        self.assertEqual(request(self.app, "/returns", archive)[0], 200)
        view = request(self.app, "/user-report" + query)[1]
        self.assertEqual(view["counts"], {"success": 1, "failure": 0, "inconclusive": 0})
        self.assertEqual((view["findings"][0]["turn_count"], view["findings"][0]["evidence_turn"]), (2, 2))
        self.assertEqual(view["status"], "partial_results")  # The second completed case has no assessment yet.
