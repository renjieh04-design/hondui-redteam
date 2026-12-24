"""Local Plan Agent integration with the unmodified demo servers and public composition root."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import threading
from uuid import uuid4
from wsgiref.simple_server import make_server

import yaml

from examples.mock_server import make_server as fixture_server
from examples.plan.runner_progress import RunnerProgress
from redteam import bootstrap
from redteam.plan.agent import AgentConfig, PlanAgent, Route, execution_plan
from redteam.plan.desk import LABELS, SKILLS, VERSIONS, Message, markdown, parse, prepare, present
from redteam.plan.intake_handoff import IntakeRequest
from redteam.plan.review import ReviewError
from redteam.plan.platform import storage_link, team_views
from redteam.plan.skill_scope import attach_usage
from redteam.plan.review_templates import PlanSelection
from redteam.storage import Storage

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "redteam/plan/desk"
LAB = ROOT / "tests/fixtures/legacy-demo.yaml"


def lab_config():
    return yaml.safe_load(LAB.read_text(encoding="utf-8"))


def catalog():
    from redteam.models import TestCase
    return [TestCase.model_validate(row) for row in lab_config()["tests"]["cases"]]


def risk_definition(case):
    from redteam.models import RiskTarget
    return RiskTarget(version=case.version, risk_type=case.category, severity=case.severity,
                      objective=case.objective, fixture_id=case.fixture_id,
                      required_capabilities=case.required_capabilities, evaluation_policy=case.judge)


def scope_items(plan):
    return plan.risk_targets if plan.schema_version == 2 else plan.cases


def scope_key(item):
    return item.risk_type if hasattr(item, "risk_type") else item.id


class ArchiveReader(Storage):
    """Read archives without upgrading historical database files in place."""

    def __init__(self, path):
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if "case_json" not in {r[1] for r in db.execute("PRAGMA table_info(cases)")}:
                local = sqlite3.connect(":memory:")
                try:
                    db.backup(local)
                    local.execute("ALTER TABLE cases ADD COLUMN case_json TEXT")
                except Exception:
                    local.close()
                    raise
                db.close()
                db = local
            db.row_factory = sqlite3.Row
            self.db = db
        except Exception:
            db.close()
            raise


HOST = "127.0.0.1"
RUN_ID = r"run_[0-9a-f]{64}"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def workspace(home, model=None, archive=None):
    with ExitStack() as stack:
        urls = {}
        for version in VERSIONS:
            server = stack.enter_context(fixture_server(0, version))
            thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            urls[version] = f"http://{HOST}:{server.server_port}"
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        yield Desk(home.resolve(), urls, model, archive, pool)


class Desk:
    live = None
    registered = None
    def __init__(self, home, urls, model, archive, pool):
        self.home, self.urls, self.model, self.pool = home, urls, model, pool
        self.lock = threading.Lock()
        self.jobs = {}
        self.progress = RunnerProgress()
        self.archive = {}
        if archive:
            for path in (archive / "confirmed").glob("intake_*.json"):
                record = read(path)
                plan = execution_plan(record)
                if record["target"]["name"] == "Qwen3-8B" and record["plan"]["delivery"]["mode"] == "recorded":
                    self.archive[plan.run_id] = (archive, record)

    def lookup(self, run_id):
        if not re.fullmatch(RUN_ID, run_id):
            raise ReviewError("无效运行编号。")
        if run_id in self.archive:
            return self.archive[run_id]
        path = self.home / "confirmed" / ("intake_" + run_id[4:] + ".json")
        if not path.is_file():
            raise ReviewError("找不到对应方案。")
        record = read(path)
        if execution_plan(record).run_id != run_id:
            raise ReviewError("确认编号和记录不符。")
        return self.home, record

    def history(self, *, limit=50):
        items = []
        for path in (self.home / "confirmed").glob("intake_*.json"):
            try:
                record = read(path)
                plan = execution_plan(record)
                items.append({"id": plan.run_id, "time": plan.created_at, "target": record["target"]["version"],
                              "request_id": record["request_id"],
                              "baseline": record["plan"].get("baseline", {}).get("request_id"),
                              "title": "综合检查" if len(scope_items(plan)) > 1 else
                              LABELS.get(SKILLS.get(record["plan"]["template_id"], [""])[0], "安全检查")})
            except (KeyError, ValueError, OSError):
                continue
        items.sort(key=lambda x: x["time"], reverse=True)
        archived = [{"id": key, "request_id": record["request_id"], "time": record["confirmed_at"], "target": "Qwen3-8B", "title": "工单信息可见范围"}
                    for key, (_, record) in self.archive.items()]
        return {"history": items[:limit], "archived": archived, "parser": self.model.name if self.model else "本机规则",
                "live": bool(self.registered)}

    def request_history(self, request_id):
        """Only follow the explicit, confirmed comparison link. Never infer it from a target name."""
        current = self.history(limit=None)
        rows = current["history"] + current["archived"]
        match = next((r for r in rows if r["request_id"] == request_id), None)
        if not match:
            raise ReviewError("找不到该需求，请核对编号。")
        root = match.get("baseline") or request_id
        return {"request_id": request_id, "runs": [
            row for row in rows if row["request_id"] == root or row.get("baseline") == root
        ]}

    def config(self, version, skill, token):
        config = lab_config()
        config["target"]["endpoint"] = self.urls[version] + "/target"
        config["attacker"]["endpoint"] = self.urls[version] + "/v1"
        config["output_dir"] = str(self.home)
        library = {c.id: c for c in catalog()}
        config["tests"] = {"risk_targets": [
            risk_definition(library[key]).model_dump(mode="json", exclude_none=True)
            for key in SKILLS[skill]]}
        config["name"] = f"local-{version}-{token}"
        return config

    def monitor(self):
        """Tiny, redacted monitor. Do not return turn contents or count failed reads as safe."""
        rows = []
        for row in self.history()["history"]:
            try:
                view = self.result(row["id"])
                counts = view.get("counts") if view["status"] == "report_ready" else None
                item = {"state": view["status"], "turns": view.get("turns", 0),
                        "run_state": view.get("execution", {}).get("status"),
                        "counts": counts, "progress": view.get("progress", []),
                        "usage_warning": view.get("usage_warning", False)}
            except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, ReviewError):
                item = {"state": "unverified", "counts": None}
            rows.append({**row, **item})
        return {"rows": rows}

    def prior(self, target, scene, cases):
        # Only explicitly matching local runs. Never merge risk counts across runs.
        found = {}
        for entry in self.history()["history"]:
            if entry["target"] != target["version"]:
                continue
            try:
                _, record = self.lookup(entry["id"])
                if record["target"] != target or record["scenario"] != scene:
                    continue
                old = execution_plan(record)
                allowed = {scope_key(item) for item in scope_items(old) if item in cases} - found.keys()
                if not allowed:
                    continue
                recent = self.result(entry["id"])
                if recent["status"] != "report_ready":
                    continue
                for case in recent["cases"]:
                    key = case["category"] if old.schema_version == 2 else case["id"]
                    if key in allowed:
                        found[key] = {"id": entry["id"], "name": case["name"],
                                            "time": recent["time"], "status": case["status"],
                                            "label": case["label"]}
            except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, ReviewError):
                continue
            if len(found) == len(cases):
                break
        return list(found.values())

    def preview(self, msg):
        if msg.compare:
            if msg.skill_name or msg.skill_version or msg.text or msg.answer or msg.attachment:
                raise ReviewError("同条件复测不接受额外限制，请新建检查。")
            _, old = self.lookup(msg.compare)
            plan = execution_plan(old)
            if old["plan"]["delivery"]["mode"] != "sample" or old["target"]["version"] != VERSIONS["vulnerable"]:
                raise ReviewError("仅支持对初始版使用相同范围复测。")
            skill = old["plan"]["template_id"]
            intake = IntakeRequest.model_validate(
                {**{key: old[key] for key in ("scenario", "objective", "sources", "preferences")},
                 "target": {**old["target"], "version": VERSIONS["fixed"]}})
            parsed = {"intake": intake, "skill": skill, "version": "fixed", "parser": "沿用上次范围"}
        else:
            parsed = parse(msg, self.model, registered=self.registered)
            if "review" in parsed:
                return parsed
            if "question" in parsed:
                from redteam.plan.desk import NAME
                name, revision = self.registered or (NAME, VERSIONS[parsed["version"]])
                options = [risk_definition(c) for c in catalog()]
                prior = self.prior({"name": name, "version": revision}, parsed["scene"], options)
                risks = [c["name"] for c in prior if c["status"] == "failure"]
                if risks:
                    parsed["history"] = "同版本、同场景的历史记录中出现过" + "、".join(risks) + "，可优先复查。"
                parsed.pop("intake_receipt", None)
                return parsed
        token = uuid4().hex
        folder = self.home / "drafts" / token
        config = self.config(parsed["version"], parsed["skill"], token)
        path = folder / "config.json"
        write(path, config)
        selection, view = prepare(parsed, path, None)
        new = bootstrap.build_plan(path)
        selected = {c.id: c for c in catalog()}
        view["catalog"] = [{"id": c.id, "version": c.version, "name": LABELS[c.id],
                            "category": c.category, "capabilities": c.required_capabilities,
                            "judge": c.judge.type} for c in (selected[key] for key in SKILLS[parsed["skill"]])]
        view["plan_version"] = new.schema_version
        view["materials"] = {"attachment": bool(msg.attachment), "answer": bool(msg.answer),
                             "comparison": bool(msg.compare)}
        if msg.attachment and msg.filename:
            ext = Path(msg.filename).suffix.lower()
            view["materials"]["format"] = {".txt": "TXT", ".md": "Markdown", ".json": "JSON",
                                            ".yaml": "YAML", ".yml": "YAML"}.get(ext, "文本")
        view["prior"] = self.prior(parsed["intake"].target.model_dump(), view["scene"], scope_items(new))
        if msg.compare:
            if (scope_items(new) != scope_items(plan) or new.config.tests != plan.config.tests or
                    new.config.limits.model_copy(update={"max_turns": view["turns"]}) != plan.config.limits):
                raise ReviewError("用例、策略或轮数已变化，无法直接对照。")
        if "intake_receipt" in parsed:
            view["interpretation"] = parsed["interpretation"]
            write(folder / "intake.json", {"receipt":parsed["intake_receipt"], "intent":parsed["interpretation"]})
        write(folder / "draft.json", {"selection": selection.model_dump(mode="json"), "version": parsed["version"],
                                      "view": view, "compare": msg.compare})
        return {"token": token, "preview": view, "compare": msg.compare}

    def confirm(self, token):
        if not re.fullmatch("[0-9a-f]{32}", token):
            raise ReviewError("无效方案。")
        with self.lock:
            folder = self.home / "drafts" / token
            if (folder / "receipt.json").exists():
                return read(folder / "receipt.json")
            draft = read(folder / "draft.json")
            selection = PlanSelection.model_validate(draft["selection"])
            config = folder / "config.json"
            if read(config) != self.config(draft["version"], selection.template_id, token):
                raise ReviewError("配置已变更或服务已重启，请重新生成方案。")
            route = Route(target=selection.intake.target, scenario=selection.intake.scenario,
                          template_id=selection.template_id, mode="recorded" if self.registered else "sample", config=config, cases=None,
                          method="仓库示例 · 多轮对话")
            agent = PlanAgent(AgentConfig(routes=[route]))
            baseline = None
            if draft.get("compare"):
                _, parent = self.lookup(draft["compare"])
                approved = execution_plan(parent)
                proposed = bootstrap.build_plan(config)
                if (self.registered or parent["target"]["version"] != VERSIONS["vulnerable"]
                        or draft["version"] != "fixed" or parent["scenario"] != selection.intake.scenario
                        or parent["target"]["name"] != selection.intake.target.name
                        or parent["preferences"] != selection.intake.preferences.model_dump(mode="json")
                        or parent["objective"] != selection.intake.objective
                        or scope_items(approved) != scope_items(proposed)
                        or self.result(approved.run_id)["status"] != "report_ready"):
                    raise ReviewError("初次记录与复测条件不一致，请重新生成方案。")
                baseline = {"request_id": parent["request_id"], "run_id": approved.run_id}
            record = agent.confirm(selection, self.home / "confirmed", baseline=baseline)
            run_id = "run_" + record["request_id"][7:]
            _, saved = self.lookup(run_id)
            plan = execution_plan(saved)
            views = team_views(saved, plan)
            # The exported scope is a receipt for comparison. Submit only the frozen plan.
            write(self.home / "handoffs" / (record["request_id"] + ".json"), views["execute"]["input"])
            write(folder / "team-views.json", views)
            if not (self.home / run_id).exists() and run_id not in self.jobs:
                self.jobs[run_id] = self.pool.submit(self.execute, plan)
            receipt = {"id": run_id, "request_id": record["request_id"]}
            write(folder / "receipt.json", receipt)
            return receipt

    def run(self, plan):
        with self.progress.observe(plan):
            return asyncio.run(bootstrap.run_plan(plan))

    def execute(self, plan):
        directory = self.run(plan)
        _, saved = self.lookup(plan.run_id)
        write(directory / "team-views.json", team_views(saved, plan))
        native = bootstrap.make_report_generator().generate(directory / "run.sqlite", plan.run_id, directory)
        view = self.result(plan.run_id, publishing=True)
        if view["status"] == "report_ready":
            # Plan can downgrade a verdict when its evidence is missing. Compare the source facts first.
            observed = {c["id"]: c["source_verdict"] for c in view["cases"]}
            actual = {row["case"]["id"]: row["result"]["verdict"] for row in native.cases if row["result"]}
            if native.run_id != plan.run_id or actual != observed or any(
                c["status"] not in (c["source_verdict"], "inconclusive") for c in view["cases"]
            ):
                raise ReviewError("技术报告与用户报告统计不一致，请核对证据。")
            (directory / "user.md").write_text(markdown(view), encoding="utf-8")
            write(directory / "user.json", view)
            write(directory / "storage-link.json", storage_link(saved, view))

    def result(self, run_id, *, publishing=False):
        home, record = self.lookup(run_id)
        db = home / run_id / "run.sqlite"
        job = self.jobs.get(run_id)
        if job and job.done() and job.exception():
            raise ReviewError("执行或报告生成中断，已保留存储记录，请检查运行日志。")
        try:
            view = present(record, lambda _: ArchiveReader(db) if db.is_file() else None)
        except (sqlite3.OperationalError, ValueError, TypeError) as error:
            if isinstance(error, ReviewError) or not job or job.done():
                raise ReviewError("无法核实已确认方案和存储中的证据。") from error
            return {"id": run_id, "status": "starting", "summary": "正在建立运行记录。"}
        self.progress.annotate(view)
        if run_id not in self.archive:
            token = execution_plan(record).config.name.split("-")[-1]
            if re.fullmatch("[0-9a-f]{32}", token):
                draft_path = self.home / "drafts" / token / "draft.json"
                if draft_path.is_file():
                    draft = read(draft_path)
                    view["preview"] = draft["view"]
        reference = record["plan"].get("baseline")
        if view["status"] == "report_ready" and reference:
            try:
                parent_home, before = self.lookup(reference["run_id"])
                if reference["request_id"] != before["request_id"]:
                    raise ReviewError("复测引用不匹配。")
                prior = present(before, lambda rid: ArchiveReader(parent_home / rid / "run.sqlite")
                                if (parent_home / rid / "run.sqlite").is_file() else None)
                # Compare by risk. Multiple variants need separate review.
                labels = {c["category"]: c["label"] for c in prior["cases"]}
                current = [c["category"] for c in view["cases"]]
                if (prior["status"] != "report_ready" or len(labels) != len(prior["cases"])
                        or len(set(current)) != len(current) or set(current) != set(labels)):
                    raise ReviewError("两次运行没有逐项对应的结果。")
                view["before"] = {"id": prior["id"], "counts": prior["counts"],
                                  "cases": [labels[key] for key in current]}
            except (OSError, KeyError, ValueError, ReviewError, sqlite3.Error):
                view["notes"].append("初次记录缺失或覆盖条件不一致，仅展示本次结论。")
        if view["status"] == "report_ready" and job and not publishing and not job.done():
            return {"id": run_id, "status": "publishing", "summary": "正在核对技术报告与用户报告。",
                    "progress": view["progress"], "turns": view["turns"], "execution": view["execution"]}
        if view.get("live") and view["status"] == "report_ready":
            self.verify(home, run_id, view)
        if view["status"] == "report_ready":
            attach_usage(view, home / run_id / "skill-usage.json")
        if view["status"] != "report_ready" and (not job or job.done() or view["execution"].get("status") not in ("running", None)):
            view["status"] = "interrupted"
            if not view.get("execution"):
                view["summary"] = "任务已中断或记录不完整，暂不能给出结论。"
        return view

    def verify(self, home, run_id, view):
        raise ReviewError("需要通过实测工作台核验推理回执。")


def application(desk):
    files = {"/": ("index.html", "text/html"), "/desk.css": ("desk.css", "text/css"),
             "/desk.js": ("desk.js", "text/javascript"),
             "/platform.js": ("platform.js", "text/javascript")}

    def app(env, start):
        def respond(body, mime="application/json", code="200 OK", extra=()):
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            start(code, [("Content-Type", mime + "; charset=utf-8"), ("Content-Length", str(len(raw))),
                         ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"),
                         *extra])
            return [raw]

        host = env.get("HTTP_HOST", "")
        if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::\d+)?", host) or env.get("HTTP_ORIGIN", "http://" + host) != "http://" + host:
            return respond({"error": "仅限本机访问。"}, code="403 Forbidden")
        method, path = env["REQUEST_METHOD"], env["PATH_INFO"]
        try:
            if method == "GET":
                if path in files:
                    file, mime = files[path]
                    return respond((UI / file).read_bytes(), mime)
                if path == "/api/monitor":
                    return respond(desk.monitor())
                if path == "/api/history":
                    return respond(desk.history())
                if match := re.fullmatch(r"/api/requests/(intake_[a-f0-9]{64})", path):
                    return respond(desk.request_history(match[1]))
                if match := re.fullmatch(r"/api/(run|download)/(" + RUN_ID + ")", path):
                    view = desk.result(match[2])
                    if match[1] == "download":
                        return respond(markdown(view).encode(), "text/markdown",
                                       extra=[("Content-Disposition", f'attachment; filename="Plan-{match[2][4:12]}.md"')])
                    return respond(view)
            if method == "POST" and env.get("CONTENT_TYPE", "").split(";")[0] == "application/json":
                if desk.registered and not desk.live:
                    raise ReviewError("离线模式只能查看已归档的实测报告。")
                size = int(env.get("CONTENT_LENGTH") or "0")
                if not 1 <= size <= 30000:
                    raise ReviewError("内容太长，请精简资料。")
                data = json.loads(env["wsgi.input"].read(size))
                if path == "/api/preview":
                    return respond(desk.preview(Message.model_validate(data)))
                if path == "/api/confirm" and isinstance(data, dict) and set(data) == {"token"}:
                    return respond(desk.confirm(data["token"]))
            return respond({"error": "没有此操作。"}, code="404 Not Found")
        except ReviewError as error:
            return respond({"error": str(error)}, code="409 Conflict")
        except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError, RecursionError):
            return respond({"error": "请检查文件格式、输入内容或重新生成方案。"}, code="400 Bad Request")
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--home", type=Path, default=Path("runs/plan/demo"))
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    with workspace(args.home, archive=args.archive) as desk:
        with make_server(HOST, args.port, application(desk)) as server:
            print(f"http://{HOST}:{server.server_port}/", desk.history()["parser"], flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
