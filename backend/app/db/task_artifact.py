"""Immutable artifact storage bound to producing step and commit event."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Table,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, INTEGER, MEDIUMTEXT, VARCHAR
from sqlalchemy.orm import relationship

from app.db.schema import CODE, ID, OPTIONS, UTC, Base
from app.db.task_schema import TaskEvent
from app.db.task_workflow import metadata

_SCOPE = ("tenant_id", "task_id", "run_id", "generation")
_ASCII = VARCHAR(64, charset="ascii", collation="ascii_bin")


def register_task_artifacts(metadata):
    return Table(
        "task_artifacts",
        metadata,
        Column("id", ID, primary_key=True),
        Column("tenant_id", ID, nullable=False),
        Column("task_id", ID, nullable=False),
        Column("run_id", ID, nullable=False),
        Column("generation", INTEGER(unsigned=True), nullable=False),
        Column("step_execution_id", ID, nullable=False),
        Column("event_seq", BIGINT(unsigned=True), nullable=False),
        Column("artifact_key", _ASCII, nullable=False),
        Column("format", CODE, nullable=False),
        Column("visibility", CODE, nullable=False),
        Column("schema_version", INTEGER(unsigned=True), nullable=False),
        Column("size_bytes", INTEGER(unsigned=True), nullable=False),
        Column("digest", _ASCII, nullable=False),
        Column("content_ciphertext", MEDIUMTEXT, nullable=False),
        Column("created_at", UTC, nullable=False),
        ForeignKeyConstraint(
            (*_SCOPE, "step_execution_id"),
            tuple(f"task_workflow_steps.{column}" for column in (*_SCOPE, "id")),
            name="fk_task_artifacts_producer",
        ),
        ForeignKeyConstraint(
            (*_SCOPE, "event_seq"),
            tuple(f"task_events.{column}" for column in (*_SCOPE, "seq")),
            name="fk_task_artifacts_event",
        ),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "step_execution_id",
            "artifact_key",
            name="uq_task_artifacts_key",
        ),
        CheckConstraint(
            "format IN ('json', 'markdown') AND "
            "visibility IN ('internal', 'evidence', 'deliverable')",
            name="ck_task_artifacts_type",
        ),
        CheckConstraint(
            "schema_version = 1 AND size_bytes BETWEEN 1 AND 65536",
            name="ck_task_artifacts_size",
        ),
        **OPTIONS,
    )


class TaskArtifact(Base):
    __table__ = register_task_artifacts(metadata)
    # Order the event before its dependent row during the same flush.
    _commit_event = relationship(TaskEvent, lazy="raise")
