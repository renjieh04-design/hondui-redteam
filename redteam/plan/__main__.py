"""Run the Plan group's offline preview and confirmation commands."""

import argparse
import json
import sqlite3
from pathlib import Path

import yaml

from . import build_plan
from .intake import prepare_draft
from .ledger import PlanLedger, Receipt
from .policy import load_context
from .review import ReviewError, confirm, read_confirmation, summarize


def _run(args) -> dict:
    if args.command == "intake":
        return prepare_draft(args.text, args.yaml, args.attachment, args.answer)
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
