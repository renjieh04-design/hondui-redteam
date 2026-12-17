"""Run the Plan group's offline preview and confirmation commands."""

import argparse
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from . import build_plan
from .followup import ArchivedRun, NotesReview, compare_runs, review_notes
from .intake import prepare_draft
from .ledger import PlanLedger, Receipt
from .policy import load_context
from .resources import EvidenceSample, Resources, evidence_check, review_resources
from .review import ReviewError, confirm, read_confirmation, summarize


def _read(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8-sig"))


def _run(args) -> dict:
    if args.command == "intake":
        return prepare_draft(args.text, args.yaml, args.attachment, args.answer)
    if args.command == "preflight":
        document = _read(args.draft)
        draft = document.get("draft") if isinstance(document, dict) else None
        if not isinstance(draft, dict):
            raise ReviewError("Provide the JSON output of the intake command.")
        return review_resources(draft, Resources.model_validate(_read(args.resources)), args.environment)
    if args.command == "evidence":
        return evidence_check(EvidenceSample.model_validate(_read(args.sample)), args.required)
    if args.command == "compare":
        return compare_runs(ArchivedRun.model_validate(_read(args.before)),
                            ArchivedRun.model_validate(_read(args.after)))
    if args.command == "review-notes":
        return review_notes(NotesReview.model_validate(_read(args.batch)))
    if args.command == "record":
        document = yaml.safe_load(args.receipt.read_text(encoding="utf-8"))
        return PlanLedger(args.ledger).record(Receipt.model_validate(document), args.receipt.parent)
    if args.command in {"status", "report-status"}:
        state = PlanLedger(args.ledger).status(args.task_id)
        if args.command == "report-status":
            return {"task_id": state["task_id"], "task_status": state["status"], **state["report"]}
        return state

    plan = build_plan(args.config, args.cases)
    if args.survey is not None and args.policy is None:
        raise ReviewError("Supply a Plan policy to review survey information.")
    context = load_context(plan, args.policy, args.survey) if args.policy else None
    if args.command == "confirm":
        return confirm(plan, args.revision, args.reviewer, args.records, context=context)
    summary = summarize(plan, context=context)
    record = read_confirmation(args.records, summary)
    if args.command == "register":
        if context is None:
            raise ReviewError("Registration requires a Plan policy.")
        if args.revision != summary["revision"] or record is None:
            raise ReviewError("Confirm the current revision before registering it.")
        return PlanLedger(args.ledger).register(summary, record)
    result = {"plan": summary, "status": "confirmed" if record else "pending"}
    if record:
        result.update(reviewer=record["reviewer"], confirmed_at=record["confirmed_at"])
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Review a plan locally before execution")
    commands = parser.add_subparsers(dest="command", required=True)
    intake = commands.add_parser("intake", help="Draft a plan from a local request and attachments")
    intake.add_argument("--text", help="Natural-language request")
    intake.add_argument("--yaml", type=Path, help="Structured request file")
    intake.add_argument("--attachment", action="append", type=Path, default=[])
    intake.add_argument("--answer", action="append", default=[], metavar="FIELD=VALUE")
    preflight = commands.add_parser("preflight", help="Check draft conditions using local metadata")
    preflight.add_argument("--draft", required=True, type=Path)
    preflight.add_argument("--resources", required=True, type=Path)
    preflight.add_argument("--environment", required=True)
    evidence = commands.add_parser("evidence", help="Review a locally recorded evidence sample")
    evidence.add_argument("--sample", required=True, type=Path)
    evidence.add_argument("--required", nargs="+", required=True)
    compare = commands.add_parser("compare", help="Compare two archived fixed-baseline results")
    compare.add_argument("--before", required=True, type=Path)
    compare.add_argument("--after", required=True, type=Path)
    notes = commands.add_parser("review-notes", help="Review locally supplied version notes")
    notes.add_argument("--batch", required=True, type=Path)
    ui = commands.add_parser("intake-ui", help="Serve the local Plan review prototype")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--ledger", type=Path, default=Path("runs/plan-workflow.sqlite"))
    ui.add_argument("--resources", type=Path)
    ui.add_argument("--environment", default="local")
    ui.add_argument("--handoff-dir", type=Path)
    ui.add_argument("--intake-model-url", help="OpenAI-compatible chat completions endpoint")
    ui.add_argument("--intake-model", help="Model name used for intake field extraction")
    ui.add_argument("--intake-model-key-env", metavar="ENV_VAR")
    ui.add_argument("--intake-llama-cpp", action="store_true", help="Enable llama.cpp schema and non-thinking options")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", required=True, type=Path)
    common.add_argument("--cases", required=True, type=Path)
    common.add_argument("--records", type=Path, default=Path("runs/plan-reviews"))
    common.add_argument("--policy", type=Path)
    common.add_argument("--survey", type=Path)
    ledger = argparse.ArgumentParser(add_help=False)
    ledger.add_argument("--ledger", type=Path, default=Path("runs/plan-workflow.sqlite"))
    commands.add_parser("preview", parents=[common])
    approve = commands.add_parser("confirm", parents=[common])
    approve.add_argument("--revision", required=True)
    approve.add_argument("--reviewer", required=True)
    register = commands.add_parser("register", parents=[common, ledger])
    register.add_argument("--revision", required=True)
    commands.add_parser("record", parents=[ledger]).add_argument("--receipt", type=Path, required=True)
    for command in ("status", "report-status"):
        commands.add_parser(command, parents=[ledger]).add_argument("--task-id", required=True)
    args = parser.parse_args()

    if args.command == "intake-ui":
        from .intake_llm import IntakeModel
        from .intake_ui import serve
        resources = Resources.model_validate(_read(args.resources)) if args.resources else None
        model = None
        if args.intake_model_url or args.intake_model:
            if not args.intake_model_url or not args.intake_model:
                ui.error("--intake-model-url and --intake-model must be set together")
            endpoint = urlsplit(args.intake_model_url)
            local = endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
            if (not endpoint.hostname or endpoint.username or endpoint.password or endpoint.fragment or
                    endpoint.scheme not in ({"http", "https"} if local else {"https"})):
                ui.error("use loopback HTTP or an HTTPS model endpoint without credentials in the URL")
            key = os.getenv(args.intake_model_key_env) if args.intake_model_key_env else None
            if args.intake_model_key_env and not key:
                ui.error("the indicated model key environment variable is empty")
            model = IntakeModel(args.intake_model_url, args.intake_model, key, llama_cpp=args.intake_llama_cpp)
        serve(args.port, args.ledger, resources, args.environment, handoff_dir=args.handoff_dir, intake_model=model)
        return

    try:
        result = _run(args)
    except ReviewError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, ValueError, TypeError, yaml.YAMLError, sqlite3.Error):
        # Input validation errors may embed raw YAML, credentials or the case content.
        parser.exit(2, "Unable to process the request. Check the input files and local storage.\n")
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
