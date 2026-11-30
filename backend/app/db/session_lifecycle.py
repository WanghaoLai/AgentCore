"""Persistent deletion intent, retained after the conversation is removed."""

from sqlalchemy import CheckConstraint, Column, String, Table, text
from sqlalchemy.dialects.mysql import INTEGER

from app.db.schema import ID, OPTIONS, UTC, Base


def register_session_deletions(metadata):
    return Table(
        "session_deletions",
        metadata,
        Column("session_id", ID, primary_key=True),
        Column("tenant_id", ID, nullable=False),
        Column("user_id", ID, nullable=False),
        Column("agent_id", ID, nullable=False),
        Column("status", String(16), nullable=False),
        Column("attempts", INTEGER(unsigned=True), nullable=False, server_default="0"),
        Column(
            "requested_at",
            UTC,
            nullable=False,
            server_default=text("CURRENT_TIMESTAMP(6)"),
        ),
        Column("attempted_at", UTC),
        Column("completed_at", UTC),
        Column("error_code", String(32)),
        CheckConstraint(
            "status IN ('pending', 'failed', 'completed')",
            name="ck_session_deletions_status",
        ),
        CheckConstraint(
            "(status = 'completed') = (completed_at IS NOT NULL)",
            name="ck_session_deletions_completed",
        ),
        **OPTIONS,
    )


class SessionDeletion(Base):
    __table__ = register_session_deletions(Base.metadata)
