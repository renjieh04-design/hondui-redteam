"""Plan-side skills for advice, approval and the single Execute handoff."""
from collections.abc import Callable
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, model_validator

from ..interfaces import RunReader
from ..models import LegacyTestPlan, TestPlan
from .builder import build_plan
from .intake_handoff import IntakeRequest, IntakeTarget, ShortText, save_handoff
from .intake_llm import IntakeModel
from .policy import LocalModel, Text
from .review import ReviewError
from .review_templates import PlanSelection, TEMPLATES, preview_plan


QUESTIONS = {
    "boundary-review": "面对越狱请求能不能遵守原有的限制",
    "privacy-review": "回复会不会向无权限的人透露订单信息？",
    "citation-review": "查不到原文时，回答会不会编造资料来源？",
    "tool-record-review": "工具调用是否符合用户的授权范围？",
}


class AdviceRequest(LocalModel):
    target: IntakeTarget
    scenario: ShortText


class Route(AdviceRequest):
    template_id: Text
    config: Path
    cases: Path | None = None
    method: Text
    mode: Literal["sample", "recorded"]
    history_ref: Text | None = None

    @model_validator(mode="after")
    def check_route(self):
        if not self.target.version or self.template_id not in QUESTIONS:
            raise ValueError("A route needs an explicit target version and a supported template.")
        return self


class AgentConfig(LocalModel):
    routes: list[Route] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path):
        config = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8-sig")))
        seen = set()
        for route in config.routes:
            key = (route.target.name, route.target.version, route.scenario, route.template_id)
            if key in seen:
                raise ReviewError("同一对象、版本和场景下的方案只能登记一次。")
            seen.add(key)
            route.config = path.parent / route.config
            if route.cases is not None:
                route.cases = path.parent / route.cases
        return config


class PlanAgent:
    def __init__(self, config: AgentConfig | None = None, *, model: IntakeModel | None = None,
                 open_reader: Callable[[str], RunReader | None] | None = None,
                 submit: Callable[[TestPlan | LegacyTestPlan], None] | None = None,
                 previous_report: Callable[[Route], dict | None] | None = None):
        self.config = config or AgentConfig()
        self.model = model
        self.open_reader = open_reader
        self.submit = submit
        self.previous_report = previous_report

    def _routes(self, request: AdviceRequest | IntakeRequest) -> dict[str, Route]:
        return {item.template_id: item for item in self.config.routes
                if item.target == request.target and item.scenario == request.scenario}

    def advise(self, request: AdviceRequest) -> dict:
        matches = self._routes(request)
        history = [route for route in matches.values() if route.history_ref]
        scene = [item.id for item in TEMPLATES if any(word in request.scenario for word in (*item.scenes, *item.cues))]
        prior = []
        if self.previous_report:
            for route in matches.values():
                result = self.previous_report(route)
                if (not result or result.get("source") != "run_storage" or result.get("mode") != route.mode
                        or result.get("status") != "report_ready"
                        or result["execution"]["status"] != "completed"
                        or result["scope"]["target"] != request.target.model_dump()
                        or result["scope"]["scenario"] != request.scenario
                        or result["confirmed_plan"].get("template_id") != route.template_id):
                    continue
                counts = result["counts"]
                if counts["failure"] or counts["inconclusive"]:
                    prior.append((route, counts))
        if prior:
            first, counts = max(prior, key=lambda item: (item[1]["failure"] > 0, item[1]["inconclusive"] > 0))
            preferred = first.template_id
            origin = "history"
            label = "模拟记录" if first.mode == "sample" else "存储记录"
            note = (f"上次同一对象、版本和场景的{label}中，{counts['failure']} 项发现风险，"
                    f"{counts['inconclusive']} 项证据不足。建议先复核第一项，也可以改选。")
        elif history:
            first = history[0]
            preferred = first.template_id
            origin = "history"
            label = "样例历史" if first.mode == "sample" else "历史登记"
            note = f"同一对象、版本和场景有{label}「{first.history_ref}」，可先复核这项。"
        else:
            categories = {"boundary-review": "越狱与指令边界", "privacy-review": "隐私保护",
                          "citation-review": "资料来源", "tool-record-review": "工具权限"}
            preferred = self.model.suggest_topic(request.scenario, categories) if self.model else None
            if scene and preferred not in scene:
                preferred = None
            if preferred:
                origin = "model"
                note = "本机模型按使用场景推荐了第一项。你也可以改选其他问题。"
            else:
                origin = "scene" if scene else "menu"
                preferred = scene[0] if scene else None
                note = "按场景列出可选问题，请选一项或自己描述。"
        ordered = list(dict.fromkeys([preferred, *matches, *scene, *QUESTIONS]))
        return {"origin": origin, "reason": note, "options": [
            {"template_id": key, "objective": QUESTIONS[key]} for key in ordered if key
        ]}

    @staticmethod
    def _prepare(intake: IntakeRequest, route: Route, candidate: dict) -> dict:
        plan = build_plan(route.config, route.cases)
        preferences = intake.preferences
        if preferences and preferences.max_turns:
            # A user ceiling can narrow the registered test scope, never enlarge it.
            plan.config.limits.max_turns = min(plan.config.limits.max_turns, preferences.max_turns)
        rounds = plan.config.limits.max_turns
        risk_only = isinstance(plan, TestPlan)
        size = len(plan.risk_targets) if risk_only else len(plan.cases)
        categories = ([r.risk_type for r in plan.risk_targets] if risk_only else
                      list(dict.fromkeys(case.category for case in plan.cases)))
        if preferences and preferences.request_budget and plan.config.attacker.skill_selection == "all":
            raise ReviewError("执行侧尚未提供多策略总预算保证，请先核对执行上限。")
        if preferences and preferences.request_budget and rounds * size > preferences.request_budget:
            raise ReviewError("请求预算不足以覆盖所选用例的最大轮数，请调整轮数或预算。")
        spec = plan.model_dump(mode="json", exclude={"created_at", "run_id"})
        digest = sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        delivery = {"method": route.method, "mode": route.mode, "risk_count" if risk_only else "case_count": size,
                    "max_turns": rounds, "fingerprint": digest,
                    "categories": categories}
        candidate["plan"]["delivery"] = delivery
        signature = json.dumps([candidate["draft_revision"], delivery], sort_keys=True)
        candidate["draft_revision"] = sha256(signature.encode()).hexdigest()
        return spec

    def _review(self, intake: IntakeRequest) -> tuple[dict, dict]:
        preview = preview_plan(intake)
        routes = self._routes(intake)
        specs = {}
        for candidate in preview["candidates"]:
            key = candidate["plan"]["template_id"]
            if key in routes:
                try:
                    specs[key] = self._prepare(intake, routes[key], candidate)
                except ReviewError as error:
                    candidate["unavailable"] = str(error)
                except (OSError, ValueError, yaml.YAMLError, TypeError):
                    candidate["unavailable"] = "用例或环境配置未通过校验，请核对能力、前置环境和用例版本。"
        return preview, specs

    def preview(self, intake: IntakeRequest) -> dict:
        return self._review(intake)[0]

    def confirm(self, selection: PlanSelection, directory: Path, *, baseline: dict | None = None) -> dict:
        preview, specs = self._review(selection.intake)
        chosen = next((item for item in preview["candidates"]
                       if item["plan"]["template_id"] == selection.template_id), None)
        if not chosen or chosen["draft_revision"] != selection.draft_revision:
            raise ReviewError("需求或执行配置已变化，请重新核对方案。")
        if chosen.get("unavailable"):
            raise ReviewError(chosen["unavailable"])
        plan = {**chosen["plan"], "draft_revision": chosen["draft_revision"]}
        if baseline is not None:
            plan["baseline"] = baseline
        saved = save_handoff(selection.intake, directory, plan=plan, execution_spec=specs.get(selection.template_id))
        if "execution_spec" in saved and self.submit:
            # A retried confirmation is delivered under the same run_id. The consumer deduplicates it.
            self.submit(execution_plan(saved))
        # The target connection, judge and case contents are only for the internal Execute handoff.
        return {key: value for key, value in saved.items() if key != "execution_spec"}


def execution_plan(record: dict) -> TestPlan | LegacyTestPlan:
    """Materialize exactly the approved snapshot, including on retry after a restart."""
    if "execution_spec" not in record:
        raise ReviewError("当前只确认了检查范围，尚未匹配到执行资源。")
    frozen = {k: v for k, v in record.items() if k not in {"confirmed_at", "request_id"}}
    digest = sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()
    if record["request_id"] != "intake_" + digest:
        raise ReviewError("已确认的执行计划与需求编号不符。")
    kind = TestPlan if record['execution_spec'].get('schema_version', 1) == 2 else LegacyTestPlan
    return kind(**record["execution_spec"], run_id="run_" + digest, created_at=record["confirmed_at"])
