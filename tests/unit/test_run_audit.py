"""Offline checks for run registration, scoping, and replay."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, insert

from redteam.persistence.run_audit import (
    AuditAccessDenied,
    AuditConflict,
    PostgresRunAuditRepository,
    RunRegistration,
    metadata,
    project_grants,
)


@pytest.fixture
def audit():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(project_grants), [
            {"project_id": "project-a", "principal_id": "alice"},
            {"project_id": "project-b", "principal_id": "bob"},
        ])
    try:
        yield (
            PostgresRunAuditRepository(engine, principal_id="alice"),
            PostgresRunAuditRepository(engine, principal_id="bob"),
        )
    finally:
        engine.dispose()


def registration(**changes):
    return RunRegistration.model_validate({
        "project_id": "project-a",
        "event_id": "event-1",
        "run_id": "run-1",
        "task_id": "task-1",
        "configuration_version": "v1",
        "model_id": "offline-fixture",
        "model_version": "v1",
        "occurred_at": datetime(2026, 1, 1, tzinfo=UTC),
        **changes,
    })


def test_multiple_runs_and_project_scoping(audit):
    alice, bob = audit
    first = registration()
    second = registration(event_id="event-2", run_id="run-2")
    other_project = registration(project_id="project-b", model_version="v2")
    alice.register_run(first)
    alice.register_run(second)
    bob.register_run(other_project)

    assert alice.load_run("project-a", "run-1") == first
    assert alice.load_run("project-a", "run-2") == second
    assert alice.list_task_runs("project-a", "task-1") == [first, second]
    assert bob.list_task_runs("project-b", "task-1") == [other_project]
    with pytest.raises(AuditAccessDenied):
        alice.load_run("project-b", "run-1")
    with pytest.raises(AuditAccessDenied):
        alice.list_task_runs("project-b", "task-1")
    with pytest.raises(AuditAccessDenied):
        alice.register_run(other_project)


def test_event_replay_and_conflicting_identities(audit):
    alice, _ = audit
    event = registration()
    assert alice.register_run(event) == event
    assert alice.register_run(registration()) == event

    with pytest.raises(AuditConflict):
        alice.register_run(registration(model_version="changed"))
    with pytest.raises(AuditConflict):
        alice.register_run(registration(event_id="different-event"))

    assert alice.list_task_runs("project-a", "task-1") == [event]
