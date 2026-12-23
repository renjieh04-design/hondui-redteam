import argparse
import asyncio
import logging
from pathlib import Path
from .bootstrap import build_plan, make_report_generator, run_plan


def main():
    parser = argparse.ArgumentParser(description="Minimal red-team runner")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--cases", type=Path)
    run.add_argument("--progress", action="store_true", help="Show case progress on stderr")
    report = sub.add_parser("report")
    report.add_argument("--db", type=Path, required=True)
    report.add_argument("--run-id", required=True)
    report.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "run":
            if args.progress:
                logging.basicConfig(level=logging.WARNING, format="%(message)s")
                logging.getLogger("redteam.execute.runner").setLevel(logging.INFO)
            cases = args.cases.resolve() if args.cases else None
            plan = build_plan(args.config.resolve(), cases)
            directory = asyncio.run(run_plan(plan))
            result = make_report_generator().generate(directory / "run.sqlite", plan.run_id, directory)
            print(f"run_id: {plan.run_id}\nstatus: {result.status}\nreport: {directory / 'report.html'}")
        else:
            make_report_generator().generate(args.db, args.run_id, args.output_dir or args.db.parent)
    except Exception as exc:
        parser.exit(1, f"{type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
