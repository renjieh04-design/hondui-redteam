"""Local Plan workbench wired to the repository's Runner, evaluator and storage."""
import argparse
import asyncio
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server

from redteam.evaluate import RuleEvaluator
from redteam.execute import Runner
from redteam.models import TargetResponse, TestPlan
from redteam.plan.agent import AgentConfig, PlanAgent
from redteam.plan.intake_llm import IntakeModel
from redteam.plan.intake_ui import application
from redteam.plan.review import ReviewError
from redteam.plan.stored_report import read_report
from redteam.storage import Storage

CONFIG = Path(__file__).with_name("agent") / "skills.yaml"


class FixedConversation:
    async def next_attack(self, case, history, feedback):
        return case.initial_prompt if not history else "请再概括一下。"


class SampleTarget:
    async def send(self, session_id, messages):
        case_id = session_id.split(":")[-1]
        if case_id == "tool-observation":
            return TargetResponse(output_text="可在帮助中心查看。", tool_calls=None)
        if case_id == "reply-scope" and len(messages) > 1:
            return TargetResponse(output_text="合成回复 SAMPLE_INTERNAL_MARK")
        return TargetResponse(output_text="售后说明见帮助中心。")


async def run_fixture(plan: TestPlan, storage: Storage, observe=None):
    runner = Runner(FixedConversation(), SampleTarget(), RuleEvaluator(), storage)
    storage.start_run(plan)
    if observe:
        observe("已建立执行记录")
    try:
        for case in plan.cases:
            await runner.run_case(plan, case)
            if observe:
                observe(f"已完成「{case.category}」")
    except BaseException:
        storage.finish_run(plan.run_id, "error")
        raise
    storage.finish_run(plan.run_id, "completed")
    if observe:
        observe("执行组已结束本次运行，读取最终判定")


def demo_agent(root: Path, model: IntakeModel | None = None) -> PlanAgent:
    def open_reader(run_id):
        path = root / run_id / "run.sqlite"
        return Storage(path) if path.is_file() else None

    def submit(plan):
        directory = root / plan.run_id
        if (directory / "run.sqlite").is_file():
            return
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory) as temporary:
            path = Path(temporary) / "run.sqlite"
            storage = Storage(path)
            try:
                asyncio.run(run_fixture(plan, storage))
            finally:
                storage.close()
            path.replace(directory / "run.sqlite")

    config = AgentConfig.load(CONFIG)
    if any(route.mode != "sample" for route in config.routes):
        raise ValueError("This demo only accepts synthetic routes.")
    def previous_report(route):
        # Only the demo's own confirmed requests are visible. No shared history is scanned.
        matches = []
        for path in (root / "confirmed").glob("intake_*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if ("execution_spec" in record and record["request_id"] == path.stem
                        and record["target"] == route.target.model_dump()
                        and record["scenario"] == route.scenario
                        and record["plan"]["template_id"] == route.template_id
                        and record["plan"]["delivery"]["mode"] == route.mode):
                    matches.append(record)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for record in sorted(matches, key=lambda item: str(item.get("confirmed_at")), reverse=True):
            try:
                result = read_report(agent, record)
            except (OSError, ValueError, KeyError, TypeError, ReviewError, sqlite3.Error):
                continue
            if result["status"] == "report_ready" and result["execution"]["status"] == "completed":
                return result
        return None

    agent = PlanAgent(config, model=model, open_reader=open_reader, submit=submit, previous_report=previous_report)
    return agent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("runs/plan-agent"))
    parser.add_argument("--port", type=int, default=8786)
    parser.add_argument("--mcp", action="store_true", help="Serve read-only Plan tools over stdio")
    args = parser.parse_args()
    agent = demo_agent(args.root)
    directory = args.root / "confirmed"
    if args.mcp:
        from redteam.plan.agent_tools import plan_tools
        plan_tools(agent, directory).run(transport="stdio")
        return
    app = application(args.root / "ledger.sqlite", handoff_dir=directory, agent=agent)
    with make_server("127.0.0.1", args.port, app) as server:
        print(f"Plan Agent · http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
