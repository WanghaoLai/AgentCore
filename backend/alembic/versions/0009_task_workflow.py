"""Add durable workflow records without changing the v1 task tables."""

from alembic import op
from app.db.task_schema_v1 import register_task_tables
from app.db.task_workflow import register_task_workflow_tables
from sqlalchemy import MetaData, inspect, select

revision = "0009_task_workflow"
down_revision = "0008_task_review"
branch_labels = depends_on = None


def _tables():
    metadata = MetaData()
    register_task_tables(metadata)
    return register_task_workflow_tables(metadata, checkpoints=False)


def upgrade():
    bind = op.get_bind()
    for table in _tables():
        table.create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    tables = [table for table in _tables() if inspect(bind).has_table(table.name)]
    if any(
        bind.scalar(select(table.c.task_id).limit(1)) is not None for table in tables
    ):
        raise RuntimeError("Durable workflow records require a reviewed rollback")
    for table in reversed(tables):
        table.drop(bind)
