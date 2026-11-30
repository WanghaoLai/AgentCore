"""Add the durable runtime schema without rewriting existing chat history."""

from alembic import op
from app.db.task_schema_v1 import (
    SESSION_MODE_CHECK,
    SESSION_MODES,
    SESSION_SCOPE,
    SESSION_SCOPE_KEY,
    TASK_TABLE_NAMES,
    register_task_tables,
)
from sqlalchemy import CheckConstraint, MetaData, Table, UniqueConstraint, inspect, text

revision = "0006_durable_tasks"
down_revision = "0005_loop_stop_reason"
branch_labels = depends_on = None


def _has_session_mode(connection):
    schema = inspect(connection)
    columns = {column["name"]: column for column in schema.get_columns("sessions")}
    if "execution_mode" not in columns:
        return False
    mode = columns["execution_mode"]
    keys = {
        key["name"]: key["column_names"]
        for key in schema.get_unique_constraints("sessions")
    }
    checks = {check["name"] for check in schema.get_check_constraints("sessions")}
    if (
        mode["nullable"]
        or mode["default"] != "'chat'"
        or keys.get(SESSION_SCOPE_KEY) != list(SESSION_SCOPE)
        or SESSION_MODE_CHECK not in checks
    ):
        raise RuntimeError("Incomplete durable session schema. Inspect migration 0006.")
    return True


def _ensure_table(connection, table):
    # A client/process interruption can leave MySQL DDL committed before
    # Alembic advances its revision. Resume only recognizable 0006 tables.
    schema = inspect(connection)
    if not schema.has_table(table.name):
        table.create(connection)
        return
    name = table.name
    uniques = {
        key["name"]: key["column_names"] for key in schema.get_unique_constraints(name)
    }
    foreign_keys = {
        key["name"]: (
            key["constrained_columns"],
            key["referred_table"],
            key["referred_columns"],
        )
        for key in schema.get_foreign_keys(name)
        if all(
            key["options"].get(action, "RESTRICT") in {"RESTRICT", "NO ACTION"}
            for action in ("ondelete", "onupdate")
        )
    }
    if (
        {column["name"] for column in schema.get_columns(name)}
        != set(table.columns.keys())
        or schema.get_pk_constraint(name)["constrained_columns"]
        != list(table.primary_key.columns.keys())
        or uniques
        != {
            key.name: list(key.columns.keys())
            for key in table.constraints
            if isinstance(key, UniqueConstraint)
        }
        or foreign_keys
        != {
            key.name: (
                list(key.columns.keys()),
                key.referred_table.name,
                [element.column.name for element in key.elements],
            )
            for key in table.foreign_key_constraints
        }
        or {check["name"] for check in schema.get_check_constraints(name)}
        != {
            check.name
            for check in table.constraints
            if isinstance(check, CheckConstraint)
        }
    ):
        raise RuntimeError(f"Unexpected {name} definition. Inspect migration 0006.")
    indexes = {index["name"]: index for index in schema.get_indexes(name)}
    for index in table.indexes:
        existing = indexes.get(index.name)
        if existing is None:
            index.create(connection)
        elif existing["unique"] or existing["column_names"] != list(
            index.columns.keys()
        ):
            raise RuntimeError(
                f"Unexpected {index.name} definition. Inspect migration 0006."
            )


def upgrade():
    connection = op.get_bind()
    if not _has_session_mode(connection):
        columns = ", ".join(SESSION_SCOPE)
        op.execute(
            f"ALTER TABLE sessions ADD COLUMN execution_mode VARCHAR(16) "
            "CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'chat', "
            f"ADD CONSTRAINT {SESSION_MODE_CHECK} CHECK ({SESSION_MODES}), "
            f"ADD CONSTRAINT {SESSION_SCOPE_KEY} UNIQUE ({columns})"
        )
    metadata = MetaData()
    for name in ("sessions", "model_configs"):
        Table(name, metadata, autoload_with=connection, resolve_fks=False)
    for table in register_task_tables(metadata):
        _ensure_table(connection, table)


def downgrade():
    connection = op.get_bind()
    schema = inspect(connection)
    with_mode = _has_session_mode(connection)
    if (
        with_mode
        and connection.scalar(
            text("SELECT 1 FROM sessions WHERE execution_mode = 'durable' LIMIT 1")
        )
    ) or any(
        schema.has_table(name)
        and connection.scalar(text(f"SELECT 1 FROM {name} LIMIT 1"))
        for name in TASK_TABLE_NAMES
    ):
        raise RuntimeError("Durable task data requires a reviewed rollback")
    for name in reversed(TASK_TABLE_NAMES):
        if schema.has_table(name):
            op.drop_table(name)
    if with_mode:
        op.execute(
            f"ALTER TABLE sessions DROP INDEX {SESSION_SCOPE_KEY}, "
            f"DROP CHECK {SESSION_MODE_CHECK}, DROP COLUMN execution_mode"
        )
