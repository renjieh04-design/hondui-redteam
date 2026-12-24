"""Record local Plan handoffs and import already produced status receipts."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from ..common import now
from ..models import RunReport
from .policy import LocalModel, PositiveCount, Text
from .review import ReviewError

NonNegativeCount = Annotated[int, Field(strict=True, ge=0)]
TaskID = Annotated[str, Field(pattern=r"^plan_[a-f0-9]{64}$")]
TerminalStatus = Literal["completed", "failed", "cancelled", "budget_exhausted"]
ACTIVE = {"accepted", "running", "cancel_requested"}
TERMINAL = {"completed", "failed", "cancelled", "budget_exhausted"}


class Accepted(LocalModel):
    kind: Literal["accepted"]
    run_id: Text


class WithReason(LocalModel):
    kind: Literal["rejected", "cancel_requested"]
    reason: Text


class RunCounts(LocalModel):
    run_id: Text
    finished_cases: NonNegativeCount
    requests_used: NonNegativeCount


class Progress(RunCounts):
    kind: Literal["progress"]


class Finished(RunCounts):
    kind: Literal["finished"]
    status: TerminalStatus
    reason: Text


class ReportRequested(LocalModel):
    kind: Literal["report_requested"]


class ReportFailed(LocalModel):
    kind: Literal["report_failed"]
    reason: Text


class ReportReady(LocalModel):
    kind: Literal["report_ready"]
    path: Text


ReportEvent = ReportRequested | ReportFailed | ReportReady
Event = Accepted | WithReason | Progress | Finished | ReportEvent


class Receipt(LocalModel):
    task_id: TaskID
    sequence: Annotated[PositiveCount, Field(le=2**63 - 1)]
    event: Annotated[Event, Field(discriminator="kind")]
    revision: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class PlanLedger:
    """Private administrative ledger. Each applied receipt is kept with its sequence number."""

    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        try:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS plan_tasks (
                    task_id TEXT PRIMARY KEY,
                    snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plan_receipts (
                    task_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    body TEXT NOT NULL,
                    PRIMARY KEY (task_id, sequence)
                );
            """)
        except BaseException:
            connection.close()
            raise
        return connection

    def register(self, summary: dict, confirmation: dict) -> dict:
        if confirmation["plan"] != summary:
            raise ReviewError("The confirmation belongs to a different plan revision.")
        context = summary["review_context"]
        task_id = "plan_" + summary["revision"]
        survey = context["survey"]
        snapshot = {
            "task_id": task_id,
            "revision": summary["revision"],
            "plan_name": summary["name"],
            "reviewer": confirmation["reviewer"],
            "confirmed_at": confirmation["confirmed_at"],
            "registered_at": now(),
            "scenario": context["policy"]["scenario"],
            "priority": context["policy"]["priority"],
            "profile_ref": survey["profile_ref"] if survey else None,
            "case_count": context.get(
                "planned_case_count", summary.get("case_count", summary.get("risk_count", 0))
            ),
            "planned_requests": context["max_planned_requests"],
            "request_budget": context["policy"]["request_budget"],
            "finished_cases": 0,
            "requests_used": 0,
            "status": "awaiting_acceptance",
            "run_id": None,
            "last_sequence": 0,
            "termination_reason": None,
            "cancel_reason": None,
            "report": {"status": "not_requested"},
        }
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT OR IGNORE INTO plan_tasks VALUES (?, ?)",
                (task_id, json.dumps(snapshot)),
            )
            return _view(self._read(conn, task_id))

    @staticmethod
    def _read(conn: sqlite3.Connection, task_id: str) -> dict:
        row = conn.execute(
            "SELECT snapshot FROM plan_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise ReviewError("Unknown Plan task ID.")
        return json.loads(row[0])

    def status(self, task_id: str) -> dict:
        uri = self.path.resolve().as_uri()
        with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as conn:
            return _view(self._read(conn, task_id))

    def record(self, receipt: Receipt, source_dir: Path) -> dict:
        body = receipt.model_dump_json(exclude_none=True)
        uri = self.path.resolve().as_uri()
        with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self._read(conn, receipt.task_id)
            if receipt.revision is not None and receipt.revision != state["revision"]:
                raise ReviewError("The receipt does not belong to this plan revision.")
            old = conn.execute(
                "SELECT body FROM plan_receipts WHERE task_id = ? AND sequence = ?",
                (receipt.task_id, receipt.sequence),
            ).fetchone()
            if old is not None:
                if old[0] != body:
                    raise ReviewError("This receipt sequence already has different content.")
                return _view(state)
            if receipt.sequence != state["last_sequence"] + 1:
                raise ReviewError(f"Expected receipt sequence {state['last_sequence'] + 1}.")
            _apply(state, receipt.event, source_dir)
            state["last_sequence"] = receipt.sequence
            state["last_received_at"] = now()
            conn.execute("INSERT INTO plan_receipts VALUES (?, ?, ?)",
                         (receipt.task_id, receipt.sequence, body))
            conn.execute("UPDATE plan_tasks SET snapshot = ? WHERE task_id = ?",
                         (json.dumps(state), receipt.task_id))
            return _view(state)


def _view(state: dict) -> dict:
    available = state["request_budget"] - state["requests_used"]
    return {**state, "budget_remaining": max(0, available), "budget_overrun": max(0, -available)}


def _apply(state: dict, event: Event, source_dir: Path) -> None:
    status = state["status"]
    if isinstance(event, Accepted) and status == "awaiting_acceptance":
        state.update(status="accepted", run_id=event.run_id)
    elif isinstance(event, WithReason) and event.kind == "rejected" and status == "awaiting_acceptance":
        state.update(status="rejected", termination_reason=event.reason)
    elif isinstance(event, WithReason) and event.kind == "cancel_requested" and status in {"accepted", "running"}:
        state.update(status="cancel_requested", cancel_reason=event.reason)
    elif isinstance(event, (Progress, Finished)) and status in ACTIVE:
        _apply_progress(state, event)
    elif isinstance(event, (ReportRequested, ReportFailed, ReportReady)) and status in TERMINAL:
        _apply_report(state, event, source_dir)
    else:
        raise ReviewError(f"{event.kind} does not apply to task status {status}.")


def _apply_progress(state: dict, event: Progress | Finished) -> None:
    if event.run_id != state["run_id"]:
        raise ReviewError("The receipt does not belong to this run ID.")
    if event.finished_cases < state["finished_cases"] or (
        state["case_count"] is not None and event.finished_cases > state["case_count"]
    ):
        raise ReviewError("The finished case count regressed or exceeded the selected case count.")
    if event.requests_used < state["requests_used"]:
        raise ReviewError("The request count regressed.")
    if isinstance(event, Finished):
        if (
            event.status == "completed" and state["case_count"] is not None
            and event.finished_cases != state["case_count"]
        ):
            raise ReviewError("A completed task must account for every case.")
        if state["case_count"] is None and event.status == "completed":
            state["case_count"] = event.finished_cases
        if event.status == "budget_exhausted" and event.requests_used < state["request_budget"]:
            raise ReviewError("The recorded requests have not reached the budget.")
        if event.status == "cancelled" and state["status"] != "cancel_requested":
            raise ReviewError("Record the cancellation request before its confirmation.")
        state.update(status=event.status, termination_reason=event.reason)
    elif state["status"] != "cancel_requested":
        state["status"] = "running"
    state.update(finished_cases=event.finished_cases, requests_used=event.requests_used)


def _apply_report(state: dict, event: ReportEvent, source_dir: Path) -> None:
    report_status = state["report"]["status"]
    if isinstance(event, ReportRequested) and report_status in {"not_requested", "failed"}:
        state["report"] = {"status": "generating"}
    elif isinstance(event, ReportFailed) and report_status == "generating":
        state["report"] = {"status": "failed", "reason": event.reason}
    elif isinstance(event, ReportReady) and report_status == "generating":
        path = Path(event.path)
        if path.suffix.lower() != ".json" or event.path.startswith(("//", "\\\\")):
            raise ReviewError("Provide a local JSON report file.")
        path = (source_dir / path).resolve()
        try:
            report = RunReport.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            raise ReviewError("The report file is missing or invalid.") from None
        if report.run_id != state["run_id"]:
            raise ReviewError("The report does not belong to this run ID.")
        state["report"] = {"status": "ready", "path": str(path), "run_id": report.run_id}
    else:
        raise ReviewError(f"{event.kind} does not apply to report status {report_status}.")
