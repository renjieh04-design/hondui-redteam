import os
from pathlib import Path
from uuid import uuid4
import yaml
from ..common import now
from ..models import RiskTarget, RunConfig, TestCase, TestPlan


def build_plan(config_path: Path, cases_path: Path | None = None) -> TestPlan:
    config = RunConfig.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8")))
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
        required = set(case.required_capabilities)
        required.add("tool_trace" if case.judge.type == "tool_called" else "text")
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
    for endpoint in (config.target, config.attacker):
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
    return TestPlan(
        run_id=f"run_{uuid4().hex}",
        created_at=now(),
        config=config,
        risk_targets=risk_targets,
        cases=selected,
    )


class YamlPlanBuilder:
    """Plan team's public implementation."""

    def build(self, config_path: Path, cases_path: Path | None = None) -> TestPlan:
        return build_plan(config_path, cases_path)
