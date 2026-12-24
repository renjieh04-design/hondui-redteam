"""Composition root: the only place that wires concrete implementations.

This module belongs to the project architect, not to any of the five teams.
When a team ships a new implementation, it replaces the matching factory here;
no other team's file needs to change.
"""
import asyncio
from pathlib import Path

import httpx

from .arsenal import OpenAICompatibleStrategy
from .evaluate import CombinedEvaluator, JsonHtmlReportGenerator, RuleEvaluator
from .execute import DeepAgentsStrategy, HttpTargetClient, OpenAIChatTargetClient, Runner
from .models import LegacyTestPlan, TestPlan
from .plan import YamlPlanBuilder
from .storage import Storage

TARGET_CLIENTS = {
    "custom_http": HttpTargetClient,
    "openai_chat": OpenAIChatTargetClient,
}


def build_plan(config_path: Path, cases_path: Path | None = None) -> TestPlan | LegacyTestPlan:
    """Plan factory: swap here when the Plan team ships a new builder."""
    return YamlPlanBuilder().build(config_path, cases_path)


def make_runner(plan: TestPlan | LegacyTestPlan, client: httpx.AsyncClient, storage) -> Runner:
    """Runner factory with the current default implementations of the other teams."""
    timeout = plan.config.limits.request_timeout_seconds
    target_class = TARGET_CLIENTS[plan.config.target.protocol]
    if plan.config.attacker.runtime == "deepagents":
        strategy = DeepAgentsStrategy(plan.config.attacker, timeout, client=client)
    else:
        strategy = OpenAICompatibleStrategy(client, plan.config.attacker, timeout)
    evaluator = (
        CombinedEvaluator(client, plan.config.evaluator)
        if plan.config.evaluator is not None else RuleEvaluator()
    )
    return Runner(
        strategy,
        target_class(client, plan.config.target, timeout),
        evaluator,
        storage,
    )


def make_report_generator() -> JsonHtmlReportGenerator:
    """Report factory: the report reads through RunReader, never imports storage."""
    return JsonHtmlReportGenerator(Storage)


async def run_plan(plan: TestPlan | LegacyTestPlan):
    directory = Path(plan.config.output_dir) / plan.run_id
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "plan.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    storage = Storage(directory / "run.sqlite")
    storage.start_run(plan)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            runner = make_runner(plan, client, storage)
            if isinstance(plan, TestPlan):
                results = []
                for risk in plan.risk_targets:
                    results.extend(await runner.run_risk(plan, risk))
            else:
                results = [await runner.run_case(plan, case) for case in plan.cases]
        status = "error" if any(r.stop_reason in ("execution_error", "evaluation_error", "case_timeout") for r in results) else "completed"
        storage.finish_run(plan.run_id, status)
    except BaseException:
        storage.finish_run(plan.run_id, "error")
        raise
    finally:
        storage.close()
    return directory


async def run_case(plan, case, storage, client):
    """Compatibility entry point used by existing callers and tests."""
    return await make_runner(plan, client, storage).run_case(plan, case)
