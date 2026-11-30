"""Preserve the fixed loop stop reason without rewriting existing messages."""

from alembic import op
from sqlalchemy import text

revision = "0005_loop_stop_reason"
down_revision = "0004_harness_stop_reasons"
branch_labels = depends_on = None

PREVIOUS = "'agent_execution_failed', 'client_disconnected', 'server_shutdown', 'command_not_available', 'budget_exceeded', 'deadline_exceeded', 'usage_unavailable', 'queue_timeout', 'cleanup_timeout', 'worker_unavailable'"


def replace_constraint(codes):
    op.execute(
        text(
            "ALTER TABLE messages DROP CHECK ck_messages_error_code, "
            "ADD CONSTRAINT ck_messages_error_code CHECK "
            f"(error_code IS NULL OR (status IN ('failed', 'cancelled') AND error_code IN ({codes})))"
        )
    )


def upgrade():
    replace_constraint(PREVIOUS + ", 'loop_detected'")


def downgrade():
    if op.get_bind().scalar(
        text("SELECT COUNT(*) FROM messages WHERE error_code = 'loop_detected'")
    ):
        raise RuntimeError(
            "Loop stop records require a reviewed rollback before restoring the previous constraint"
        )
    replace_constraint(PREVIOUS)
