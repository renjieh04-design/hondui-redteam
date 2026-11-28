"""Append-only storage for externally supplied run registration events."""

import hashlib
import json

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import (
    JSON, Column, DateTime, Index, MetaData, String, Table, UniqueConstraint,
    func, select,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Connection, Engine

from redteam.core.interfaces.errors import PersistenceError

metadata = MetaData()

project_grants = Table(
    "audit_project_grants",
    metadata,
    Column("project_id", String, primary_key=True),
    Column("principal_id", String, primary_key=True),
)

run_events = Table(
    "audit_run_registrations",
    metadata,
    Column("project_id", String, primary_key=True),
    Column("producer_id", String, primary_key=True),
    Column("event_id", String, primary_key=True),
    Column("run_id", String, nullable=False),
    Column("task_id", String, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("received_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("payload", JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    UniqueConstraint("project_id", "run_id", name="uq_audit_project_run"),
)
Index("ix_audit_project_task_runs", run_events.c.project_id, run_events.c.task_id)


class RunRegistration(BaseModel):
    """Versioned snapshot submitted by the authenticated record producer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    project_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    configuration_version: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    occurred_at: AwareDatetime


class AuditAccessDenied(PersistenceError):
    """The authenticated principal has no grant for the project."""


class AuditConflict(PersistenceError):
    """An immutable event or run identity was reused."""


class PostgresRunAuditRepository:
    """Store and query passive run registrations for one authenticated principal."""

    def __init__(self, engine: Engine, *, principal_id: str) -> None:
        self._engine = engine
        self._principal_id = principal_id

    def _require_project(self, connection: Connection, project_id: str) -> None:
        grant = select(project_grants.c.project_id).where(
            project_grants.c.project_id == project_id,
            project_grants.c.principal_id == self._principal_id,
        ).with_for_update(read=True)
        if connection.scalar(grant) is None:
            raise AuditAccessDenied("No audit grant for the requested project")

    def register_run(self, event: RunRegistration) -> RunRegistration:
        payload = event.model_dump(mode="json")
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        statement = insert(run_events).values(
            project_id=event.project_id,
            producer_id=self._principal_id,
            event_id=event.event_id,
            run_id=event.run_id,
            task_id=event.task_id,
            occurred_at=event.occurred_at,
            payload_hash=digest,
            payload=payload,
        ).on_conflict_do_nothing().returning(run_events.c.payload)

        with self._engine.begin() as connection:
            self._require_project(connection, event.project_id)
            inserted = connection.scalar(statement)
            if inserted is not None:
                return RunRegistration.model_validate(inserted)
            prior = connection.execute(
                select(run_events.c.payload_hash, run_events.c.payload).where(
                    run_events.c.project_id == event.project_id,
                    run_events.c.producer_id == self._principal_id,
                    run_events.c.event_id == event.event_id,
                )
            ).one_or_none()
            if prior is None or prior.payload_hash != digest or prior.payload != payload:
                raise AuditConflict("Event or run identity already has a different registration")
            return RunRegistration.model_validate(prior.payload)

    def load_run(self, project_id: str, run_id: str) -> RunRegistration:
        with self._engine.begin() as connection:
            self._require_project(connection, project_id)
            payload = connection.scalar(
                select(run_events.c.payload).where(
                    run_events.c.project_id == project_id, run_events.c.run_id == run_id
                )
            )
            if payload is None:
                raise PersistenceError("Run registration not found")
            return RunRegistration.model_validate(payload)

    def list_task_runs(self, project_id: str, task_id: str) -> list[RunRegistration]:
        with self._engine.begin() as connection:
            self._require_project(connection, project_id)
            payloads = connection.scalars(
                select(run_events.c.payload).where(
                    run_events.c.project_id == project_id, run_events.c.task_id == task_id
                ).order_by(run_events.c.occurred_at, run_events.c.run_id)
            )
            return [RunRegistration.model_validate(payload) for payload in payloads]
