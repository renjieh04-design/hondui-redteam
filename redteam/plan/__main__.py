"""Run the Plan group's offline preview and confirmation commands."""

import argparse
import json
from pathlib import Path

import yaml

from . import build_plan
from .review import ReviewError, confirm, read_confirmation, summarize


def main() -> None:
    parser = argparse.ArgumentParser(description="Review a plan locally before execution")
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", required=True, type=Path)
    common.add_argument("--cases", required=True, type=Path)
    common.add_argument("--records", type=Path, default=Path("runs/plan-reviews"))
    commands.add_parser("preview", parents=[common])
    approve = commands.add_parser("confirm", parents=[common])
    approve.add_argument("--revision", required=True)
    approve.add_argument("--reviewer", required=True)
    args = parser.parse_args()

    try:
        plan = build_plan(args.config, args.cases)
        if args.command == "confirm":
            result = confirm(plan, args.revision, args.reviewer, args.records)
        else:
            summary = summarize(plan)
            record = read_confirmation(args.records, summary)
            result = {"plan": summary, "status": "confirmed" if record else "pending"}
            if record:
                result.update(reviewer=record["reviewer"], confirmed_at=record["confirmed_at"])
    except ReviewError as exc:
        parser.exit(2, f"{exc}\n")
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        # Input validation errors may embed raw YAML, credentials or the case content.
        parser.exit(2, "Unable to review the plan. Check the inputs and review directory.\n")
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
