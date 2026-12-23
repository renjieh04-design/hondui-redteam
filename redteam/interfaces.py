"""Stable module boundaries for the five demo teams.

Protocols describe the supported calls. They contain no plugin registry or runtime
framework; ordinary Python classes satisfy them by implementing these methods.
"""
from pathlib import Path
from typing import Any, Protocol

from .models import AttackTurn, CaseResult, Evaluation, RunReport, RunSnapshot, TargetResponse, TestCase, TestPlan


class PlanBuilder(Protocol):
    def build(self, config_path: Path, cases_path: Path | None = None) -> TestPlan: ...


class AttackStrategy(Protocol):
    async def next_attack(
        self, case: TestCase, history: list[dict[str, Any]], feedback: str
    ) -> str: ...


class TargetClient(Protocol):
    async def send(
        self, session_id: str, messages: list[dict[str, str]]
    ) -> TargetResponse: ...


class Evaluator(Protocol):
    def evaluate(self, case: TestCase, turn: AttackTurn) -> Evaluation: ...


class RunStorage(Protocol):
    def start_run(self, plan: TestPlan) -> None: ...
    def start_case(self, run_id: str, case_id: str) -> None: ...
    def save_turn(self, turn: AttackTurn) -> None: ...
    def save_evaluation(self, evaluation: Evaluation) -> None: ...
    def finish_case(self, result: CaseResult) -> None: ...
    def finish_run(self, run_id: str, status: str) -> None: ...
    def read_run(self, run_id: str) -> RunSnapshot: ...
    def close(self) -> None: ...


class RunReader(Protocol):
    """Read-side view the report generator depends on; satisfied by RunStorage."""

    def read_run(self, run_id: str) -> RunSnapshot: ...
    def close(self) -> None: ...


class ReportGenerator(Protocol):
    def generate(self, db_path: Path, run_id: str, output_dir: Path) -> RunReport: ...
