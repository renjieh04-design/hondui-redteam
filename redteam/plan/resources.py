"""Use existing resource metadata to check a draft before confirmation."""

from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from .policy import LocalModel, PositiveCount, Text
from .review import ReviewError


class TargetProfile(LocalModel):
    target: Text
    version: Text
    environment: Text
    capabilities: list[Text]
    fixtures: list[Text] = Field(default_factory=list)
    evidence: list[Text]
    source: Text


class CaseResource(LocalModel):
    id: Text
    version: PositiveCount
    capabilities: list[Text]
    fixtures: list[Text] = Field(default_factory=list)
    rule_id: Text
    rule_version: Text
    source: Text


class RuleResource(LocalModel):
    id: Text
    version: Text
    required_evidence: list[Text]
    source: Text


class MemoryReference(LocalModel):
    target: Text
    version: Text
    scenario: Text
    environment: Text
    source: Text
    current: StrictBool = True
    max_turns: PositiveCount | None = None
    request_budget: PositiveCount | None = None


class Resources(LocalModel):
    targets: list[TargetProfile] = Field(default_factory=list)
    cases: list[CaseResource] = Field(default_factory=list)
    rules: list[RuleResource] = Field(default_factory=list)
    history: list[MemoryReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_unique(self):
        for name, identifiers in (
            ("targets", [(x.target, x.version, x.environment) for x in self.targets]),
            ("cases", [x.id for x in self.cases]),
            ("rules", [(x.id, x.version) for x in self.rules]),
        ):
            if len(set(identifiers)) != len(identifiers):
                raise ValueError(f"Duplicate resource in {name}.")
        return self


class EvidenceSample(LocalModel):
    text: str | None = None
    tool_calls: list[dict] | None = None


def evidence_check(sample: EvidenceSample, required: list[str]) -> dict:
    available = set()
    if sample.text and sample.text.strip():
        available.add("text")
    if sample.tool_calls is not None:
        available.add("tool_trace")
    missing = sorted(set(required) - available)
    return {
        "status": "inconclusive" if missing else "evidence_available",
        "missing_evidence": missing,
        "trace_status": ("unobserved" if sample.tool_calls is None else
                         "observed_empty" if not sample.tool_calls else "observed"),
    }


def load_resources(
    readers: dict[str, Callable[[], list]],
    mode: Literal["serial", "parallel", "without_history"],
) -> dict:
    """Read independent metadata sources and report their individual availability."""
    if mode not in {"serial", "parallel", "without_history"}:
        raise ReviewError("Unknown resource lookup mode.")

    def read(name: str) -> tuple[str, list, str]:
        try:
            return name, readers[name](), "available"
        except TimeoutError:
            return name, [], "timeout"
        except OSError:
            return name, [], "unavailable"

    names = ["targets", "cases", "rules"]
    if mode != "without_history":
        names.append("history")
    if mode == "parallel":
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            results = list(pool.map(read, names))
    else:
        results = [read(name) for name in names]
    data = {name: values for name, values, _ in results}
    return {"resources": Resources.model_validate(data),
            "states": {name: state for name, _, state in results}, "calls": len(names)}


def review_resources(
    draft: dict, resources: Resources, environment: str, states: dict[str, str] | None = None
) -> dict:
    states = states or {}
    key = (draft.get("target"), draft.get("target_version"), environment)
    profile = next((p for p in resources.targets
                    if (p.target, p.version, p.environment) == key), None)
    cases = {case.id: case for case in resources.cases}
    rules = {(rule.id, rule.version): rule for rule in resources.rules}
    checks = []
    for case_id in draft.get("case_ids") or ():
        case = cases.get(case_id)
        if case is None:
            checks.append({"case_id": case_id, "status": "needs_verification",
                           "missing_records": ["case"], "sources": []})
            continue
        rule = rules.get((case.rule_id, case.rule_version))
        sources = [case.source]
        if profile:
            sources.append(profile.source)
        if rule:
            sources.append(rule.source)
        missing_records = (["target_profile"] if profile is None else []) + (["rule"] if rule is None else [])
        missing_capabilities = sorted(set(case.capabilities) - set(profile.capabilities)) if profile else []
        missing_fixtures = sorted(set(case.fixtures) - set(profile.fixtures)) if profile else []
        missing_evidence = sorted(set(rule.required_evidence) - set(profile.evidence)) if profile and rule else []
        if missing_capabilities or missing_fixtures or missing_evidence:
            status = "missing_conditions"
        else:
            status = "needs_verification" if missing_records else "conditions_met"
        checks.append({
            "case_id": case_id, "case_version": case.version, "rule_id": case.rule_id,
            "rule_version": case.rule_version, "status": status, "sources": sources,
            "missing_records": missing_records, "missing_capabilities": missing_capabilities,
            "missing_fixtures": missing_fixtures, "missing_evidence": missing_evidence,
        })
    matching = [ref for ref in resources.history if ref.target == draft.get("target")]
    current = [ref for ref in matching if ref.current and
               (ref.version, ref.scenario, ref.environment) ==
               (draft.get("target_version"), draft.get("scenario"), environment)]
    suggestions = {}
    for field in ("max_turns", "request_budget"):
        if draft.get(field) is not None:
            continue
        options = {getattr(ref, field) for ref in current} - {None}
        if len(options) == 1:
            value = next(iter(options))
            suggestions[field] = {"value": value,
                                  "sources": sorted({ref.source for ref in current if getattr(ref, field) == value})}
    if states.get("history") in {"timeout", "unavailable"}:
        history_status = states["history"]
    elif current:
        history_status = "applicable"
    else:
        history_status = "not_applicable" if matching else "no_history"
    return {"target_profile": profile.model_dump() if profile else None, "cases": checks,
            "history_status": history_status, "suggestions": suggestions,
            "history_sources": sorted({ref.source for ref in current}), "resource_states": states}
