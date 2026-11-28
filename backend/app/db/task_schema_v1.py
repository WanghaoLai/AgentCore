"""Frozen MySQL definitions for revision 0006. Later revisions extend these separately."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    Table,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.mysql import (
    BIGINT,
    CHAR,
    DATETIME,
    INTEGER,
    JSON,
    LONGTEXT,
    SMALLINT,
    TINYINT,
    VARCHAR,
)

TASK_TABLE_NAMES = (
    "tasks",
    "task_runs",
    "task_events",
    "task_checkpoints",
    "task_outbox",
    "tool_executions",
)
SESSION_SCOPE = ("tenant_id", "id", "user_id", "agent_id", "execution_mode")
SESSION_SCOPE_KEY = "uq_sessions_durable_scope"
SESSION_MODE_CHECK = "ck_sessions_execution_mode"
SESSION_MODES = "execution_mode IN ('chat', 'durable')"

_ID = CHAR(36, charset="ascii", collation="ascii_bin")
_HASH = CHAR(64, charset="ascii", collation="ascii_bin")
_TIME = DATETIME(fsp=6)
_SEQUENCE = BIGINT(unsigned=True)
_GENERATION = INTEGER(unsigned=True)
_VERSION = SMALLINT(unsigned=True)
_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}
_RUN_SCOPE = ("tenant_id", "task_id", "run_id", "generation")
_TASK_TERMINAL = "'succeeded', 'failed', 'cancelled', 'timed_out'"
_STOP_INTENTS = "'user_cancelled', 'queue_timeout', 'deadline_exceeded'"


def _ascii(size):
    return VARCHAR(size, charset="ascii", collation="ascii_bin")


def _fk(name, columns, table, targets):
    # InnoDB defaults to RESTRICT. The implicit form permits CHECK on FK columns.
    return ForeignKeyConstraint(columns, [f"{table}.{c}" for c in targets], name=name)


def _run_fk(name):
    return _fk(
        name, _RUN_SCOPE, "task_runs", ("tenant_id", "task_id", "id", "generation")
    )


def _created_at():
    return Column(
        "created_at", _TIME, nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )


def register_task_tables(metadata):
    tasks = Table(
        "tasks",
        metadata,
        Column("id", _ID, primary_key=True),
        Column("tenant_id", _ID, nullable=False),
        Column("user_id", _ID, nullable=False),
        Column("agent_id", _ID, nullable=False),
        Column("model_config_id", _ID, nullable=False),
        Column("session_id", _ID, nullable=False),
        Column("session_mode", _ascii(16), nullable=False, server_default="durable"),
        Column("idempotency_key", _ascii(128), nullable=False),
        Column("request_hmac", _HASH, nullable=False),
        Column("input_ciphertext", LONGTEXT, nullable=False),
        Column("input_key_version", _ascii(32), nullable=False),
        Column("config_version", _VERSION, nullable=False),
        Column("config_ref", _ascii(128), nullable=False),
        Column("config_digest", _HASH, nullable=False),
        Column("status", _ascii(16), nullable=False),
        Column("reason", _ascii(32)),
        Column("stop_intent", _ascii(32)),
        Column("current_generation", _GENERATION, nullable=False),
        Column("max_runs", _GENERATION, nullable=False),
        Column("next_event_seq", _SEQUENCE, nullable=False),
        Column("deadline_at", _TIME, nullable=False),
        _created_at(),
        Column("finished_at", _TIME),
        UniqueConstraint("tenant_id", "id", name="uq_tasks_tenant_id"),
        UniqueConstraint("tenant_id", "session_id", name="uq_tasks_session"),
        UniqueConstraint(
            "tenant_id", "user_id", "idempotency_key", name="uq_tasks_submission"
        ),
        _fk(
            "fk_tasks_session_scope",
            ("tenant_id", "session_id", "user_id", "agent_id", "session_mode"),
            "sessions",
            SESSION_SCOPE,
        ),
        _fk(
            "fk_tasks_model",
            ("tenant_id", "model_config_id"),
            "model_configs",
            ("tenant_id", "id"),
        ),
        Index("ix_tasks_owner_recent", "tenant_id", "user_id", "created_at", "id"),
        Index("ix_tasks_deadline", "status", "deadline_at", "id"),
        CheckConstraint("session_mode = 'durable'", name="ck_tasks_session_mode"),
        CheckConstraint(
            f"status IN ('queued', 'running', 'cancelling', 'needs_review', {_TASK_TERMINAL})",
            name="ck_tasks_status",
        ),
        CheckConstraint(
            f"(status IN ({_TASK_TERMINAL})) = (finished_at IS NOT NULL)",
            name="ck_tasks_finished",
        ),
        CheckConstraint(
            f"(stop_intent IS NULL OR stop_intent IN ({_STOP_INTENTS})) "
            "AND (status <> 'cancelling' OR stop_intent IS NOT NULL) "
            "AND (status NOT IN ('queued', 'running', 'succeeded') OR stop_intent IS NULL)",
            name="ck_tasks_stop_intent",
        ),
        CheckConstraint(
            "current_generation BETWEEN 1 AND max_runs AND next_event_seq > 0 AND config_version > 0",
            name="ck_tasks_counters",
        ),
        CheckConstraint("deadline_at > created_at", name="ck_tasks_deadline"),
        **_OPTIONS,
    )
    runs = Table(
        "task_runs",
        metadata,
        Column("id", _ID, primary_key=True),
        Column("tenant_id", _ID, nullable=False),
        Column("task_id", _ID, nullable=False),
        Column("generation", _GENERATION, nullable=False),
        Column("retry_of_run_id", _ID),
        Column("status", _ascii(16), nullable=False),
        Column("reason", _ascii(32)),
        Column("worker_id", _ID),
        Column("lease_expires_at", _TIME),
        Column("heartbeat_at", _TIME),
        Column("queue_deadline_at", _TIME, nullable=False),
        Column("run_deadline_at", _TIME),
        Column("started_at", _TIME),
        Column("finished_at", _TIME),
        Column(
            "external_start_possible",
            TINYINT(unsigned=True),
            nullable=False,
            server_default=text("0"),
        ),
        Column("trace_id", CHAR(32, charset="ascii", collation="ascii_bin")),
        Column("input_tokens", _SEQUENCE),
        Column("output_tokens", _SEQUENCE),
        Column("total_tokens", _SEQUENCE),
        _created_at(),
        UniqueConstraint(
            "tenant_id", "task_id", "generation", name="uq_task_runs_generation"
        ),
        UniqueConstraint("tenant_id", "task_id", "id", name="uq_task_runs_scope"),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "id",
            "generation",
            name="uq_task_runs_scope_generation",
        ),
        UniqueConstraint(
            "tenant_id", "task_id", "retry_of_run_id", name="uq_task_runs_retry"
        ),
        _fk(
            "fk_task_runs_task", ("tenant_id", "task_id"), "tasks", ("tenant_id", "id")
        ),
        _fk(
            "fk_task_runs_predecessor",
            ("tenant_id", "task_id", "retry_of_run_id"),
            "task_runs",
            ("tenant_id", "task_id", "id"),
        ),
        Index("ix_task_runs_lease", "status", "lease_expires_at", "id"),
        Index("ix_task_runs_queue_deadline", "status", "queue_deadline_at", "id"),
        Index("ix_task_runs_deadline", "status", "run_deadline_at", "id"),
        CheckConstraint(
            "generation > 0 AND ((generation = 1) = (retry_of_run_id IS NULL))",
            name="ck_task_runs_generation",
        ),
        CheckConstraint(
            f"status IN ('queued', 'running', 'cancelling', 'interrupted', {_TASK_TERMINAL})",
            name="ck_task_runs_status",
        ),
        CheckConstraint(
            f"(status IN ('interrupted', {_TASK_TERMINAL})) = (finished_at IS NOT NULL)",
            name="ck_task_runs_finished",
        ),
        CheckConstraint(
            "(status IN ('running', 'cancelling')) = (lease_expires_at IS NOT NULL) "
            "AND (lease_expires_at IS NULL OR (heartbeat_at IS NOT NULL AND lease_expires_at > heartbeat_at)) "
            "AND ((worker_id IS NULL AND started_at IS NULL AND run_deadline_at IS NULL AND heartbeat_at IS NULL) "
            "OR (worker_id IS NOT NULL AND started_at IS NOT NULL AND run_deadline_at > started_at "
            "AND heartbeat_at >= started_at AND run_deadline_at IS NOT NULL AND heartbeat_at IS NOT NULL)) "
            "AND (status <> 'queued' OR worker_id IS NULL)",
            name="ck_task_runs_ownership",
        ),
        CheckConstraint(
            "external_start_possible IN (0, 1) AND (external_start_possible = 0 OR started_at IS NOT NULL)",
            name="ck_task_runs_external_start",
        ),
        CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)",
            name="ck_task_runs_tokens",
        ),
        **_OPTIONS,
    )
    events = Table(
        "task_events",
        metadata,
        Column("tenant_id", _ID, primary_key=True),
        Column("task_id", _ID, primary_key=True),
        Column("seq", _SEQUENCE, primary_key=True),
        Column("run_id", _ID, nullable=False),
        Column("generation", _GENERATION, nullable=False),
        Column("event_type", _ascii(64), nullable=False),
        Column("schema_version", _VERSION, nullable=False),
        Column("payload", JSON(none_as_null=True), nullable=False),
        _created_at(),
        UniqueConstraint(*_RUN_SCOPE, "seq", name="uq_task_events_run_seq"),
        _run_fk("fk_task_events_run"),
        CheckConstraint(
            "seq > 0 AND schema_version > 0", name="ck_task_events_counters"
        ),
        **_OPTIONS,
    )
    checkpoints = Table(
        "task_checkpoints",
        metadata,
        Column("id", _ID, primary_key=True),
        Column("tenant_id", _ID, nullable=False),
        Column("task_id", _ID, nullable=False),
        Column("run_id", _ID, nullable=False),
        Column("generation", _GENERATION, nullable=False),
        Column("ordinal", _SEQUENCE, nullable=False),
        Column("kind", _ascii(32), nullable=False),
        Column("schema_version", _VERSION, nullable=False),
        Column("event_seq", _SEQUENCE, nullable=False),
        Column("config_digest", _HASH, nullable=False),
        Column("artifact_ref", _ascii(255)),
        Column("artifact_digest", _HASH),
        _created_at(),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "run_id",
            "ordinal",
            name="uq_task_checkpoints_ordinal",
        ),
        _fk(
            "fk_task_checkpoints_event",
            (*_RUN_SCOPE, "event_seq"),
            "task_events",
            (*_RUN_SCOPE, "seq"),
        ),
        CheckConstraint(
            "ordinal > 0 AND schema_version > 0", name="ck_task_checkpoints_counters"
        ),
        CheckConstraint(
            "kind IN ('input_ready', 'external_start_possible', 'tool_boundary', 'result_committed')",
            name="ck_task_checkpoints_kind",
        ),
        CheckConstraint(
            "(artifact_ref IS NULL) = (artifact_digest IS NULL)",
            name="ck_task_checkpoints_artifact",
        ),
        **_OPTIONS,
    )
    outbox = Table(
        "task_outbox",
        metadata,
        Column("id", _ID, primary_key=True),
        Column("tenant_id", _ID, nullable=False),
        Column("task_id", _ID, nullable=False),
        Column("run_id", _ID, nullable=False),
        Column("generation", _GENERATION, nullable=False),
        Column("dispatch_seq", _SEQUENCE, nullable=False, server_default=text("1")),
        Column("status", _ascii(16), nullable=False),
        Column("available_at", _TIME, nullable=False),
        Column("claim_token", _ID),
        Column("claim_expires_at", _TIME),
        Column("enqueued_at", _TIME),
        Column("attempt_count", _GENERATION, nullable=False, server_default=text("0")),
        Column("last_error_code", _ascii(32)),
        _created_at(),
        UniqueConstraint(
            "tenant_id", "task_id", "generation", name="uq_task_outbox_generation"
        ),
        _run_fk("fk_task_outbox_run"),
        Index("ix_task_outbox_available", "status", "available_at", "id"),
        Index("ix_task_outbox_claim_expiry", "status", "claim_expires_at", "id"),
        CheckConstraint("dispatch_seq > 0", name="ck_task_outbox_dispatch"),
        CheckConstraint(
            "status IN ('pending', 'claimed', 'enqueued', 'closed')",
            name="ck_task_outbox_status",
        ),
        CheckConstraint(
            "(claim_token IS NULL) = (claim_expires_at IS NULL) "
            "AND (status = 'claimed') = (claim_token IS NOT NULL) "
            "AND (status <> 'enqueued' OR enqueued_at IS NOT NULL)",
            name="ck_task_outbox_claim",
        ),
        **_OPTIONS,
    )
    tools = Table(
        "tool_executions",
        metadata,
        Column("id", _ID, primary_key=True),
        Column("tenant_id", _ID, nullable=False),
        Column("task_id", _ID, nullable=False),
        Column("run_id", _ID, nullable=False),
        Column("generation", _GENERATION, nullable=False),
        Column("invocation_id", _ID, nullable=False),
        Column("capability_id", _ascii(128), nullable=False),
        Column("capability_revision", _ascii(64), nullable=False),
        Column("operation_key", _ascii(128)),
        Column("operation_claim_key", _ascii(128)),
        Column("operation_owner_id", _ID),
        Column("arguments_hmac", _HASH, nullable=False),
        Column("state", _ascii(24), nullable=False),
        Column("started_at", _TIME, nullable=False),
        Column("finished_at", _TIME),
        Column("external_receipt_ref", _ascii(255)),
        Column("result_ref", _ascii(255)),
        UniqueConstraint(
            "tenant_id", "run_id", "invocation_id", name="uq_tool_executions_invocation"
        ),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "capability_id",
            "operation_claim_key",
            name="uq_tool_executions_operation",
        ),
        UniqueConstraint(
            "tenant_id",
            "task_id",
            "capability_id",
            "operation_claim_key",
            "id",
            name="uq_tool_executions_owner",
        ),
        _run_fk("fk_tool_executions_run"),
        _fk(
            "fk_tool_executions_operation_owner",
            (
                "tenant_id",
                "task_id",
                "capability_id",
                "operation_key",
                "operation_owner_id",
            ),
            "tool_executions",
            ("tenant_id", "task_id", "capability_id", "operation_claim_key", "id"),
        ),
        Index("ix_tool_executions_task_state", "tenant_id", "task_id", "state"),
        CheckConstraint(
            "(operation_key IS NULL AND operation_claim_key IS NULL AND operation_owner_id IS NULL) "
            "OR (operation_key IS NOT NULL AND operation_claim_key IS NOT NULL "
            "AND operation_key = operation_claim_key AND operation_owner_id IS NULL) "
            "OR (operation_key IS NOT NULL AND operation_claim_key IS NULL AND operation_owner_id IS NOT NULL)",
            name="ck_tool_executions_operation",
        ),
        CheckConstraint(
            "state IN ('started', 'succeeded', 'failed_known_no_effect', 'unknown') "
            "AND (state = 'started') = (finished_at IS NULL)",
            name="ck_tool_executions_state",
        ),
        **_OPTIONS,
    )
    return tasks, runs, events, checkpoints, outbox, tools
