"""Serve the local Plan prototype for reviewing drafts and existing receipts."""

import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

from ..common import now
from ..models import RunReport
from .agent import AdviceRequest, PlanAgent
from .exchange import GroupReceipt, PlanExchange, deliverables
from .intake import _normalize, _yaml_fields, prepare_draft
from .intake_handoff import IntakeRequest, save_handoff
from .intake_llm import IntakeModel
from .ledger import PlanLedger
from .resources import Resources, review_resources
from .review import ReviewError
from .review_templates import PlanSelection
from .stored_report import read_report
from .user_report import assemble_report, evaluation_receipt, report_markdown

WORKBENCH = Path(__file__).with_name("workbench")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/intake.js": ("intake.js", "text/javascript"),
}
TASK_FIELDS = (
    "task_id", "plan_name", "scenario", "revision", "status", "run_id", "report",
    "case_count", "finished_cases", "request_budget", "requests_used", "budget_remaining",
    "budget_overrun", "termination_reason", "cancel_reason", "last_received_at",
)


def _draft(payload: dict, resources: Resources | None, environment: str) -> dict:
    answers = payload.get("answers", [])
    if not isinstance(answers, list) or not all(isinstance(item, str) for item in answers):
        raise ReviewError("请检查补答。")
    for name in ("text", "yaml", "attachment"):
        if not isinstance(payload.get(name, ""), str):
            raise ReviewError("输入应为文本。")
    result = prepare_draft(
        payload.get("text"), None, [], answers, yaml_text=payload.get("yaml") or None,
        attached_text=payload.get("attachment"),
    )
    draft = result["draft"]
    if (draft["case_ids"] and draft["max_turns"] and draft["request_budget"] and
            draft["request_budget"] < len(draft["case_ids"]) * draft["max_turns"]):
        raise ReviewError("请求预算不足，请调整用例数、轮数或预算。")
    if resources is not None:
        result["preflight"] = review_resources(draft, resources, environment)
    result["revision"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def application(ledger_path: Path, resources: Resources | None = None, environment: str = "local",
                *, handoff_dir: Path | None = None, intake_model: IntakeModel | None = None,
                agent: PlanAgent | None = None):
    agent = agent or PlanAgent(model=intake_model)
    intake_model = agent.model
    confirmed_at = {}
    if handoff_dir is None:
        handoff_dir = ledger_path.parent / "plan-intake"
    exchange = PlanExchange(handoff_dir)

    def app(environ, start_response):
        def reply(code, value, content_type="application/json"):
            body = (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).encode()
            start_response(code, [("Content-Type", content_type + "; charset=utf-8"),
                                  ("Content-Length", str(len(body))),
                                  ("X-Content-Type-Options", "nosniff")])
            return [body]

        route = (environ["REQUEST_METHOD"], environ["PATH_INFO"])
        try:
            if route[0] == "GET" and route[1] in ASSETS:
                name, content_type = ASSETS[route[1]]
                return reply("200 OK", (WORKBENCH / name).read_text(encoding="utf-8"), content_type)
            if route == ("GET", "/intake-mode"):
                return reply("200 OK", {"model": intake_model.name if intake_model else None,
                                        "local": intake_model.local if intake_model else None})
            if route in {("GET", "/exchange"), ("GET", "/user-report")}:
                query = {key: values[0] for key, values in parse_qs(environ.get("QUERY_STRING", "")).items()}
                request_id = query.get("request_id", "").strip()
                if route[1] == "/exchange":
                    package = deliverables(exchange.request(request_id))
                    group = query.get("group")
                    if group and group not in package["deliverables"]:
                        raise ReviewError("没有这个接收组。")
                    return reply("200 OK", package["deliverables"][group] if group else package)
                record = exchange.request(request_id)
                if "execution_spec" in record:
                    report = read_report(agent, record, query.get("run_id"))
                else:
                    report = assemble_report(exchange, request_id, query.get("run_id"))
                if query.get("format") == "markdown":
                    return reply("200 OK", report_markdown(report), "text/plain")
                return reply("200 OK", report)
            if route in {("GET", "/task"), ("GET", "/report")}:
                task_id = parse_qs(environ.get("QUERY_STRING", "")).get("task_id", [""])[0].strip()
                if not task_id:
                    raise ReviewError("请输入任务号。")
                if not ledger_path.is_file():
                    raise ReviewError("当前没有可读取的任务台账。可以先查看示例记录。")
                try:
                    state = PlanLedger(ledger_path).status(task_id)
                except ReviewError as exc:
                    raise ReviewError("台账里没有找到该任务号。") from exc
                if route[1] == "/report":
                    if state["report"]["status"] != "ready":
                        raise ReviewError("报告尚未就绪。")
                    report = RunReport.model_validate_json(Path(state["report"]["path"]).read_bytes())
                    if report.run_id != state["run_id"]:
                        raise ReviewError("报告运行号与任务不符。")
                    return reply("200 OK", {"run_id": report.run_id, "status": report.status,
                                            "summary": report.summary})
                return reply("200 OK", {key: state.get(key) for key in TASK_FIELDS})
            if route[0] == "POST" and route[1] in {"/draft", "/confirm", "/decode-yaml", "/handoff",
                                                    "/returns", "/returns/run-report", "/extract-intake",
                                                    "/plan-advice", "/plan-preview", "/plan-handoff"}:
                length = int(environ.get("CONTENT_LENGTH") or 0)
                limit = 2_097_152 if route[1] == "/returns/run-report" else 262144
                if environ.get("CONTENT_TYPE") != "application/json" or not 0 < length <= limit:
                    raise ReviewError("请检查输入格式和长度。")
                data = json.loads(environ["wsgi.input"].read(length))
                if not isinstance(data, dict):
                    raise ReviewError("请检查输入格式。")
                if route[1] == "/extract-intake":
                    texts = data.get("texts")
                    if not isinstance(texts, list) or len(texts) > 8 or any(not isinstance(text, str) for text in texts):
                        raise ReviewError("请检查要解析的资料。")
                    if intake_model:
                        return reply("200 OK", intake_model.extract(texts))
                    return reply("200 OK", {"model": None, "results": [{"status": "disabled", "fields": []} for _ in texts]})
                if route[1] == "/decode-yaml":
                    yaml_text = data.get("text")
                    if not isinstance(yaml_text, str):
                        raise ReviewError("请选择有效的 YAML 文件。")
                    names = {"target": "target", "target_version": "version",
                             "scenario": "scenario", "objective": "objective"}
                    fields = _yaml_fields(yaml_text)
                    limits = ((field, _normalize(field, value)) for field, value in fields
                              if field in {"max_turns", "request_budget"})
                    return reply("200 OK", {"fields": [[names[field], value] for field, value in fields
                                                       if field in names and isinstance(value, str)],
                                            "limits": [[field, value] for field, value in limits if value is not None]})
                if route[1] == "/handoff":
                    return reply("200 OK", save_handoff(IntakeRequest.model_validate(data), handoff_dir))
                if route[1] == "/plan-advice":
                    return reply("200 OK", agent.advise(AdviceRequest.model_validate(data)))
                if route[1] == "/plan-preview":
                    return reply("200 OK", agent.preview(IntakeRequest.model_validate(data)))
                if route[1] == "/plan-handoff":
                    selection = PlanSelection.model_validate(data)
                    return reply("200 OK", agent.confirm(selection, handoff_dir))
                if route[1] in {"/returns", "/returns/run-report"}:
                    if route[1] == "/returns":
                        receipt = GroupReceipt.model_validate(data)
                    else:
                        report = RunReport.model_validate(data.get("report"))
                        receipt = evaluation_receipt(data.get("request_id"), data.get("sequence"),
                                                     data.get("mode"), data.get("source_ref"), report)
                    exchange.receive(receipt)
                    return reply("200 OK", {"request_id": receipt.request_id, "run_id": receipt.run_id,
                                            "group": receipt.data.group, "sequence": receipt.sequence})
                result = _draft(data, resources, environment)
                if route[1] == "/confirm":
                    if data.get("revision") != result["revision"] or result["status"] != "pending_confirmation":
                        raise ReviewError("草案已经变化或仍有待补信息，请重新生成草案。")
                    revision = result["revision"]
                    return reply("200 OK", {"revision": revision,
                                            "confirmed_at": confirmed_at.setdefault(revision, now())})
                if result["revision"] in confirmed_at:
                    result["confirmed_at"] = confirmed_at[result["revision"]]
                return reply("200 OK", result)
        except ReviewError as exc:
            return reply("400 Bad Request", {"error": str(exc)})
        except (ValueError, TypeError, OSError, sqlite3.Error):
            return reply("400 Bad Request", {"error": "请检查输入或本地记录。"})
        return reply("404 Not Found", {"error": "未知页面。"})

    return app


def serve(port: int, ledger_path: Path, resources: Resources | None = None, environment: str = "local",
          *, handoff_dir: Path | None = None, intake_model: IntakeModel | None = None) -> None:
    app = application(ledger_path, resources, environment, handoff_dir=handoff_dir, intake_model=intake_model)
    with make_server("127.0.0.1", port, app) as server:
        print(f"Plan 工作台 http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
