"""Add authenticated workflow artifact storage and step references."""

from alembic import op
from app.db.task_artifact import register_task_artifacts
from app.db.task_schema_v1 import register_task_tables
from app.db.task_workflow import register_task_workflow_tables
from sqlalchemy import Column, MetaData, inspect, select, text
from sqlalchemy.dialects.mysql import JSON

revision = "0011_task_artifacts"
down_revision = "0010_step_checkpoint"
branch_labels = depends_on = None


def _table():
    metadata = MetaData()
    register_task_tables(metadata)
    register_task_workflow_tables(metadata)
    return register_task_artifacts(metadata)


def _has_refs(bind):
    return any(
        column["name"] == "artifact_refs"
        for column in inspect(bind).get_columns("task_workflow_steps")
    )


def upgrade():
    bind = op.get_bind()
    if not _has_refs(bind):
        op.add_column(
            "task_workflow_steps", Column("artifact_refs", JSON(none_as_null=True))
        )
    _table().create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    table = _table()
    exists = inspect(bind).has_table(table.name)
    has_refs = _has_refs(bind)
    if (exists and bind.scalar(select(table.c.id).limit(1))) or (
        has_refs
        and bind.scalar(
            text(
                "SELECT 1 FROM task_workflow_steps WHERE artifact_refs IS NOT NULL LIMIT 1"
            )
        )
    ):
        raise RuntimeError("Workflow artifact evidence requires a reviewed rollback")
    if exists:
        table.drop(bind)
    if has_refs:
        op.drop_column("task_workflow_steps", "artifact_refs")
