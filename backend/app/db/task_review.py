"""Append-only operator decisions for the source Run of a task review."""

from sqlalchemy import CheckConstraint, Column, ForeignKeyConstraint, Table, text
from sqlalchemy.dialects.mysql import INTEGER, VARCHAR

from app.db.schema import ID, OPTIONS, UTC, Base


def register_task_reviews(metadata):
    return Table(
        "task_reviews",
        metadata,
        Column("tenant_id", ID, primary_key=True),
        Column("task_id", ID, primary_key=True),
        Column("run_id", ID, primary_key=True),
        Column("generation", INTEGER(unsigned=True), primary_key=True),
        Column("actor_user_id", ID, nullable=False),
        Column(
            "decision",
            VARCHAR(8, charset="ascii", collation="ascii_bin"),
            nullable=False,
        ),
        Column(
            "result_status",
            VARCHAR(16, charset="ascii", collation="ascii_bin"),
            nullable=False,
        ),
        Column(
            "created_at",
            UTC,
            nullable=False,
            server_default=text("CURRENT_TIMESTAMP(6)"),
        ),
        ForeignKeyConstraint(
            ("tenant_id", "task_id", "run_id", "generation"),
            (
                "task_runs.tenant_id",
                "task_runs.task_id",
                "task_runs.id",
                "task_runs.generation",
            ),
            name="fk_task_reviews_run",
        ),
        CheckConstraint(
            "(decision = 'retry' AND result_status = 'queued') OR "
            "(decision = 'close' AND result_status IN ('failed', 'cancelled', 'timed_out'))",
            name="ck_task_reviews_outcome",
        ),
        **OPTIONS,
    )


class TaskReview(Base):
    __table__ = register_task_reviews(Base.metadata)
