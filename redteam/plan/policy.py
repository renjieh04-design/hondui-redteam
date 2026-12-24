"""Plan configuration and already collected survey evidence for local review."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from ..models import TestPlan
from .review import ReviewError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
PositiveCount = Annotated[int, Field(strict=True, gt=0)]
Priority = Literal["high", "normal", "low"]


class LocalModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanPolicy(LocalModel):
    scenario: Text = "general_chat"
    request_budget: PositiveCount
    expected_cases: PositiveCount | None = None
    priority: Priority = "normal"
    use_survey: StrictBool = False


class Suggestion(LocalModel):
    id: Text
    title: Text
    priority: Priority = "normal"
    evidence_refs: list[Text] = Field(default_factory=list)


class Survey(LocalModel):
    profile_ref: Text | None = None
    status: Literal["available", "unavailable"] = "available"
    limitations: list[Text] = Field(default_factory=list)
    suggestions: list[Suggestion] = Field(default_factory=list)


def load_context(plan: TestPlan, policy_path: Path, survey_path: Path | None) -> dict:
    policy = PlanPolicy.model_validate(yaml.safe_load(policy_path.read_text(encoding="utf-8")))
    case_count = len(plan.risk_targets) if isinstance(plan, TestPlan) else len(plan.cases)
    exhaustive = isinstance(plan, TestPlan) and plan.config.attacker.skill_selection == "all"
    if exhaustive:
        case_count = policy.expected_cases
    if policy.expected_cases is not None and not exhaustive and policy.expected_cases != case_count:
        raise ReviewError(f"expected_cases differs from the {case_count} selected cases.")
    planned_requests = case_count * plan.config.limits.max_turns if case_count is not None else None
    if planned_requests is not None and policy.request_budget < planned_requests:
        raise ReviewError(
            f"request_budget is {policy.request_budget}. The plan needs up to {planned_requests}."
        )
    if survey_path is not None and not policy.use_survey:
        raise ReviewError("The survey input requires use_survey: true.")
    survey = None
    if policy.use_survey:
        survey = (Survey.model_validate(yaml.safe_load(survey_path.read_text(encoding="utf-8")))
                  if survey_path is not None else Survey(status="unavailable"))
    return {
        "policy": policy.model_dump(mode="json"),
        "max_planned_requests": planned_requests,
        "survey": _survey_summary(survey),
        **({"planned_case_count": case_count} if exhaustive else {}),
    }


def _survey_summary(survey: Survey | None) -> dict | None:
    if survey is None:
        return None
    priority_order = {"high": 0, "normal": 1, "low": 2}
    by_id: dict[str, Suggestion] = {}
    for suggestion in survey.suggestions:
        previous = by_id.get(suggestion.id)
        if previous is not None:
            if suggestion.title != previous.title:
                raise ReviewError("Two survey suggestions use the same ID with different titles.")
            suggestion.priority = min(
                suggestion.priority, previous.priority, key=priority_order.__getitem__
            )
            suggestion.evidence_refs += previous.evidence_refs
        suggestion.evidence_refs = sorted(set(suggestion.evidence_refs))
        by_id[suggestion.id] = suggestion
    ordered = sorted(by_id.values(), key=lambda item: (priority_order[item.priority], item.id))
    gaps = set(survey.limitations)
    if survey.status == "unavailable":
        gaps.add("Survey information is unavailable.")
    elif survey.profile_ref is None:
        gaps.add("Survey profile reference is missing.")
    return {
        "status": survey.status,
        "profile_ref": survey.profile_ref,
        "limitations": sorted(gaps),
        "suggestions": [
            {**item.model_dump(mode="json"), "missing_evidence": not item.evidence_refs}
            for item in ordered
        ],
    }
