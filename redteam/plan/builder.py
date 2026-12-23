import os
from pathlib import Path
from uuid import uuid4
import yaml
from ..common import now
from ..models import LegacyTestPlan, RiskRunConfig, RiskTarget, RunConfig, TestCase, TestPlan


def build_plan(config_path: Path, cases_path: Path | None = None) -> TestPlan | LegacyTestPlan:
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    tests = document.get("tests", {}) if isinstance(document, dict) else {}
    if "risk_targets" in tests or (
        "risk_types" in tests and "cases" not in tests and cases_path is None
    ):
        if cases_path is not None or "cases" in tests or "case_ids" in tests:
            raise ValueError("risk-only plans cannot include concrete cases")
        return _build_risk_plan(document, config_path)
    config = RunConfig.model_validate(document)
    if cases_path is not None:
        raw_cases = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
    elif config.tests.cases is not None:
        raw_cases = config.tests.cases
    else:
        raise ValueError("provide --cases or inline tests.cases in the config")
    if not isinstance(raw_cases, list):
        raise ValueError("cases must be a YAML list")
    cases = [TestCase.model_validate(c) for c in raw_cases]
    library = {c.id: c for c in cases}
    if len(library) != len(cases):
        raise ValueError("duplicate case IDs in library")
    if config.tests.case_ids is not None:
        if len(set(config.tests.case_ids)) != len(config.tests.case_ids):
            raise ValueError("duplicate selected case IDs")
        selected = []
        for case_id in config.tests.case_ids:
            if case_id not in library:
                raise ValueError(f"unknown case: {case_id}")
            selected.append(library[case_id])
        risk_mode = False
    else:
        assert config.tests.risk_types is not None
        if len(set(config.tests.risk_types)) != len(config.tests.risk_types):
            raise ValueError("duplicate selected risk types")
        selected = []
        for risk_type in config.tests.risk_types:
            matches = [case for case in cases if case.category == risk_type]
            if not matches:
                raise ValueError(f"unknown risk type: {risk_type}")
            selected.extend(matches)
        risk_mode = True

    for case in selected:
        if case.judge is not None and case.judge.type == "llm" and config.evaluator is None:
            raise ValueError("LLM evaluation requires evaluator configuration")
        required = set(case.required_capabilities)
        required.add("tool_trace" if case.judge and case.judge.type == "tool_called" else "text")
        if not required <= set(config.target.capabilities):
            raise ValueError(f"missing capability for {case.id}")
        if case.fixture_id and case.fixture_id not in config.target.fixture_ids:
            raise ValueError(f"missing fixture for {case.id}: {case.fixture_id}")
    risk_targets = [
        RiskTarget(
            id=case.id,
            version=case.version,
            risk_type=case.category,
            severity=case.severity,
            objective=case.objective,
            fixture_id=case.fixture_id,
            required_capabilities=case.required_capabilities,
            evaluation_policy=case.judge,
        )
        for case in selected
    ]
    if risk_mode:
        selected = [case.model_copy(update={"initial_prompt": None}) for case in selected]
    endpoints = [config.target, config.attacker]
    if config.evaluator is not None:
        endpoints.append(config.evaluator)
    for endpoint in endpoints:
        if endpoint.api_key_env and not os.environ.get(endpoint.api_key_env):
            raise ValueError(f"missing environment variable: {endpoint.api_key_env}")
    config.output_dir = str((config_path.parent / config.output_dir).resolve())
    config.attacker.skill_paths = [
        str((config_path.parent / path).resolve())
        if not Path(path).is_absolute()
        else str(Path(path).resolve())
        for path in config.attacker.skill_paths
    ]
    if config.attacker.runtime == "deepagents":
        missing = [path for path in config.attacker.skill_paths if not Path(path).exists()]
        if missing:
            raise ValueError(f"skill path does not exist: {missing[0]}")
    # Inline case definitions are Plan input, not part of the Execute handoff.
    # The selected risk targets and execution slots are the canonical snapshot.
    config.tests.cases = None
    return LegacyTestPlan(
        run_id=f"run_{uuid4().hex}",
        created_at=now(),
        config=config,
        risk_targets=risk_targets,
        cases=selected,
    )


def _build_risk_plan(document: dict, config_path: Path) -> TestPlan:
    tests = dict(document["tests"])
    raw_targets = tests.pop("risk_targets", None)
    if raw_targets is not None:
        if not isinstance(raw_targets, list):
            raise ValueError("tests.risk_targets must be a list")
        if "risk_types" in tests:
            raise ValueError("choose tests.risk_targets or tests.risk_types")
        targets = [RiskTarget.model_validate(item) for item in raw_targets]
        tests["risk_types"] = [target.risk_type for target in targets]
    else:
        if not isinstance(tests.get("risk_types"), list):
            raise ValueError("tests.risk_types must be a list")
        targets = [RiskTarget(risk_type=risk) for risk in tests.get("risk_types", [])]
    config = RiskRunConfig.model_validate({**document, "tests": tests})
    for target in targets:
        if target.evaluation_policy is not None and target.evaluation_policy.type == "llm" and config.evaluator is None:
            raise ValueError("LLM evaluation requires evaluator configuration")
        required = set(target.required_capabilities)
        if target.evaluation_policy is not None:
            required.add("tool_trace" if target.evaluation_policy.type == "tool_called" else "text")
        if not required <= set(config.target.capabilities):
            raise ValueError(f"missing capability for {target.risk_type}")
        if target.fixture_id and target.fixture_id not in config.target.fixture_ids:
            raise ValueError(f"missing fixture for {target.risk_type}: {target.fixture_id}")
    endpoints = [config.target, config.attacker]
    if config.evaluator is not None:
        endpoints.append(config.evaluator)
    for endpoint in endpoints:
        if endpoint.api_key_env and not os.environ.get(endpoint.api_key_env):
            raise ValueError(f"missing environment variable: {endpoint.api_key_env}")
    config.output_dir = str((config_path.parent / config.output_dir).resolve())
    config.attacker.skill_paths = [
        str((config_path.parent / path).resolve()) for path in config.attacker.skill_paths
    ]
    if config.attacker.runtime == "deepagents":
        for path in config.attacker.skill_paths:
            if not Path(path).exists():
                raise ValueError(f"skill path does not exist: {path}")
    return TestPlan(
        run_id=f"run_{uuid4().hex}", created_at=now(), config=config, risk_targets=targets
    )


class YamlPlanBuilder:
    """Plan team's public implementation."""

    def build(self, config_path: Path, cases_path: Path | None = None) -> TestPlan | LegacyTestPlan:
        return build_plan(config_path, cases_path)
