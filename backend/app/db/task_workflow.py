"""Durable workflow metadata and step records keyed to the existing Task Run."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Table,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import BIGINT, INTEGER, JSON, TEXT, VARCHAR

from app.db.schema import CODE, ID, OPTIONS, UTC, Base
from app.db.task_schema import metadata

_NUMBER = INTEGER(unsigned=True)
_TOKENS = BIGINT(unsigned=True)
_NAME = VARCHAR(64, charset="ascii", collation="ascii_bin")
_TASK = ("tenant_id", "task_id")
_RUN = (*_TASK, "run_id", "generation")


def register_task_workflow_tables(metadata, *, checkpoints=True):
    recovery_columns = (Column("recovery_version", _NUMBER),) if checkpoints else ()
    step_columns = (
        (
            Column("input_digest", _NAME),
            Column("output_digest", _NAME),
            Column("checkpoint_event_seq", _TOKENS),
            Column("source_step_id", ID),
            Column("artifact_refs", JSON(none_as_null=True)),
            UniqueConstraint(*_TASK, "id", name="uq_workflow_step_task_id"),
            ForeignKeyConstraint(
                (*_TASK, "source_step_id"),
                (
                    "task_workflow_steps.tenant_id",
                    "task_workflow_steps.task_id",
                    "task_workflow_steps.id",
                ),
                name="fk_workflow_step_source",
            ),
            CheckConstraint(
                "(output_digest IS NULL AND checkpoint_event_seq IS NULL) OR "
                "(state = 'succeeded' AND input_digest IS NOT NULL AND "
                "output_digest IS NOT NULL AND checkpoint_event_seq IS NOT NULL)",
                name="ck_workflow_step_checkpoint",
            ),
            CheckConstraint(
                "source_step_id IS NULL OR (state = 'succeeded' AND trace_id IS NULL "
                "AND checkpoint_event_seq IS NOT NULL)",
                name="ck_workflow_step_source",
            ),
        )
        if checkpoints
        else ()
    )
    executed = "source_step_id IS NULL AND " if checkpoints else ""
    no_runtime = (
        "(kind = 'deterministic' OR (kind = 'agent' AND source_step_id IS NOT NULL))"
        if checkpoints
        else "kind = 'deterministic'"
    )
    pending = (
        "(state = 'pending' OR source_step_id IS NOT NULL)"
        if checkpoints
        else "(state = 'pending')"
    )
    workflows = Table(
        "task_workflows",
        metadata,
        Column("tenant_id", ID, primary_key=True),
        Column("task_id", ID, primary_key=True),
        Column("workflow_id", _NAME, nullable=False),
        Column("version", _NUMBER, nullable=False),
        Column("definition_digest", _NAME, nullable=False),
        Column("executor_revisions", JSON, nullable=False),
        Column("input_digest", _NAME, nullable=False),
        *recovery_columns,
        Column("max_model_attempts", _NUMBER, nullable=False),
        Column("max_tool_calls", _NUMBER, nullable=False),
        Column("max_tokens", _TOKENS, nullable=False),
        Column("model_attempts", _NUMBER, nullable=False, server_default="0"),
        Column("tool_calls", _NUMBER, nullable=False, server_default="0"),
        Column("tokens_charged", _TOKENS, nullable=False, server_default="0"),
        ForeignKeyConstraint(
            _TASK, ("tasks.tenant_id", "tasks.id"), name="fk_workflow_task"
        ),
        CheckConstraint("version > 0 AND max_tokens > 0", name="ck_workflow_limits"),
        **OPTIONS,
    )
    steps = Table(
        "task_workflow_steps",
        metadata,
        Column("id", ID, primary_key=True),
        Column("tenant_id", ID, nullable=False),
        Column("task_id", ID, nullable=False),
        Column("run_id", ID, nullable=False),
        Column("generation", _NUMBER, nullable=False),
        Column("ordinal", _NUMBER, nullable=False),
        Column("step_id", _NAME, nullable=False),
        Column("kind", CODE, nullable=False),
        Column("executor_id", _NAME, nullable=False),
        Column("executor_revision", _NAME, nullable=False),
        Column("runtime_id", ID),
        Column("trace_id", VARCHAR(32, charset="ascii", collation="ascii_bin")),
        Column("state", CODE, nullable=False),
        Column("reason", CODE),
        Column("started_at", UTC),
        Column("finished_at", UTC),
        Column("output_ciphertext", TEXT),
        *step_columns,
        ForeignKeyConstraint(
            _TASK,
            ("task_workflows.tenant_id", "task_workflows.task_id"),
            name="fk_workflow_step_task",
        ),
        ForeignKeyConstraint(
            _RUN,
            (
                "task_runs.tenant_id",
                "task_runs.task_id",
                "task_runs.id",
                "task_runs.generation",
            ),
            name="fk_workflow_step_run",
        ),
        UniqueConstraint(*_RUN, "step_id", name="uq_workflow_step_key"),
        UniqueConstraint(*_RUN, "ordinal", name="uq_workflow_step_order"),
        UniqueConstraint(*_RUN, "id", name="uq_workflow_step_scope"),
        UniqueConstraint("runtime_id", name="uq_workflow_step_runtime"),
        CheckConstraint(
            "state IN ('pending', 'running', 'succeeded', 'failed', 'interrupted')",
            name="ck_workflow_step_state",
        ),
        CheckConstraint(
            f"((kind = 'agent' AND {executed}runtime_id IS NOT NULL) OR "
            f"(runtime_id IS NULL AND {no_runtime}))",
            name="ck_workflow_step_runtime",
        ),
        CheckConstraint(
            f"{pending} = (started_at IS NULL) AND "
            "(state IN ('pending', 'running')) = (finished_at IS NULL) AND "
            "(state = 'succeeded') = (output_ciphertext IS NOT NULL)",
            name="ck_workflow_step_boundaries",
        ),
        **OPTIONS,
    )
    reservations = Table(
        "task_workflow_reservations",
        metadata,
        Column("id", ID, primary_key=True),
        Column("tenant_id", ID, nullable=False),
        Column("task_id", ID, nullable=False),
        Column("run_id", ID, nullable=False),
        Column("generation", _NUMBER, nullable=False),
        Column("step_execution_id", ID, nullable=False),
        Column("kind", CODE, nullable=False),
        Column("state", CODE, nullable=False),
        Column("reserved_tokens", _TOKENS, nullable=False),
        Column("charged_tokens", _TOKENS, nullable=False),
        Column("created_at", UTC, nullable=False),
        Column("settled_at", UTC),
        ForeignKeyConstraint(
            (*_RUN, "step_execution_id"),
            (
                "task_workflow_steps.tenant_id",
                "task_workflow_steps.task_id",
                "task_workflow_steps.run_id",
                "task_workflow_steps.generation",
                "task_workflow_steps.id",
            ),
            name="fk_workflow_reservation_step",
        ),
        CheckConstraint(
            "(kind = 'tool' AND reserved_tokens = 0 AND charged_tokens = 0) OR "
            "(kind = 'model' AND reserved_tokens > 0 AND charged_tokens > 0)",
            name="ck_workflow_reservation_amount",
        ),
        CheckConstraint(
            "state IN ('reserved', 'settled', 'unknown') AND "
            "(state = 'reserved') = (settled_at IS NULL)",
            name="ck_workflow_reservation_state",
        ),
        **OPTIONS,
    )
    return workflows, steps, reservations


_workflows, _steps, _reservations = register_task_workflow_tables(metadata)


class TaskWorkflow(Base):
    __table__ = _workflows


class TaskWorkflowStep(Base):
    __table__ = _steps


class TaskWorkflowReservation(Base):
    __table__ = _reservations
