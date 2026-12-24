"""Local, pre-run review of a validated TestPlan."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ..common import now
from ..models import LegacyTestPlan, TestPlan


class ReviewError(ValueError):
    """A review cannot be recorded or read."""


def summarize(plan: TestPlan | LegacyTestPlan, *, context: dict | None = None) -> dict:
    # The builder creates these two fields anew on every read of the same inputs.
    content = plan.model_dump(mode="json", exclude={"run_id", "created_at"})
    if context is not None:
        content["review_context"] = context
    canonical = json.dumps(content, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    target = urlsplit(plan.config.target.endpoint)
    if isinstance(plan, TestPlan):
        return {
            "revision": hashlib.sha256(canonical.encode("ascii")).hexdigest(),
            "name": plan.config.name,
            "target_host": target.hostname,
            "target_port": target.port,
            "risk_count": len(plan.risk_targets),
            "risk_types": [risk.risk_type for risk in plan.risk_targets],
            "risk_targets": [risk.model_dump(mode="json") for risk in plan.risk_targets],
            "selection_mode": "risk_targets",
            "skill_selection": plan.config.attacker.skill_selection,
            "limits": plan.config.limits.model_dump(),
            **({"review_context": context} if context is not None else {}),
        }
    return {
        "revision": hashlib.sha256(canonical.encode("ascii")).hexdigest(),
        "name": plan.config.name,
        "target_host": target.hostname,
        "target_port": target.port,
        "case_count": len(plan.cases),
        "cases": [
            {"id": case.id, "version": case.version, "category": case.category,
             "severity": case.severity, "fixture_id": case.fixture_id,
             "judge_type": case.judge.type if case.judge else None}
            for case in plan.cases
        ],
        "risk_types": list(dict.fromkeys(target.risk_type for target in plan.risk_targets)),
        "risk_targets": [
            {"id": target.id, "risk_type": target.risk_type,
             "severity": target.severity, "objective": target.objective,
             "required_capabilities": target.required_capabilities,
             "evaluation_policy": target.evaluation_policy.type if target.evaluation_policy else None}
            for target in plan.risk_targets
        ],
        "selection_mode": "risk_types" if plan.config.tests.risk_types is not None else "case_ids",
        "strategy_id": plan.config.tests.strategy_id,
        "limits": plan.config.limits.model_dump(),
        **({"review_context": context} if context is not None else {}),
    }


def read_confirmation(directory: Path, summary: dict) -> dict | None:
    path = directory / (summary["revision"] + ".json")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, UnicodeError):
        raise ReviewError("Cannot read the saved confirmation.") from None
    if (not isinstance(record, dict) or record.get("plan") != summary
            or not isinstance(record.get("reviewer"), str) or not record["reviewer"].strip()
            or not isinstance(record.get("confirmed_at"), str) or not record["confirmed_at"]):
        raise ReviewError("Saved confirmation does not match this plan.")
    return record


def confirm(
    plan: TestPlan, revision: str, reviewer: str, directory: Path, *, context: dict | None = None
) -> dict:
    summary = summarize(plan, context=context)
    if revision != summary["revision"]:
        raise ReviewError("The plan changed or the revision is incorrect. Preview it again.")
    reviewer = reviewer.strip()
    if not reviewer:
        raise ReviewError("A reviewer name is required.")

    record = {"plan": summary, "reviewer": reviewer, "confirmed_at": now()}
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (revision + ".json")
    # Publish only a complete file. Two concurrent confirmations cannot overwrite one another.
    with TemporaryDirectory(dir=directory) as staging:
        temporary_path = Path(staging) / "confirmation.json"
        temporary_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            if os.name == "nt":
                # Windows rename fails when the destination already exists.
                temporary_path.rename(destination)
            else:
                os.link(temporary_path, destination)
        except FileExistsError:
            existing = read_confirmation(directory, summary)
            if existing is None or existing["reviewer"] != reviewer:
                raise ReviewError("This revision already has a confirmation.") from None
            return existing
        return record
