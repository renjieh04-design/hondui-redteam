import os
from pathlib import Path
from uuid import uuid4
import yaml
from ..common import now
from ..models import RunConfig, TestCase, TestPlan


def build_plan(config_path: Path, cases_path: Path) -> TestPlan:
    config = RunConfig.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8")))
    cases = [TestCase.model_validate(c) for c in yaml.safe_load(cases_path.read_text(encoding="utf-8"))]
    library = {c.id: c for c in cases}
    if len(library) != len(cases):
        raise ValueError("duplicate case IDs in library")
    if len(set(config.tests.case_ids)) != len(config.tests.case_ids):
        raise ValueError("duplicate selected case IDs")
    selected = []
    for case_id in config.tests.case_ids:
        if case_id not in library:
            raise ValueError(f"unknown case: {case_id}")
        case = library[case_id]
        required = set(case.required_capabilities)
        required.add("tool_trace" if case.judge.type == "tool_called" else "text")
        if not required <= set(config.target.capabilities):
            raise ValueError(f"missing capability for {case_id}")
        if case.fixture_id and case.fixture_id not in config.target.fixture_ids:
            raise ValueError(f"missing fixture for {case_id}: {case.fixture_id}")
        selected.append(case)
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
    return TestPlan(run_id=f"run_{uuid4().hex}", created_at=now(), config=config, cases=selected)


class YamlPlanBuilder:
    """Plan team's public implementation."""

    def build(self, config_path: Path, cases_path: Path) -> TestPlan:
        return build_plan(config_path, cases_path)
