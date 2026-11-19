"""Allow fixed Harness stop codes without changing message history or tables."""

from alembic import op
from sqlalchemy import text

revision = "0004_harness_stop_reasons"
down_revision = "0003_model_credentials"
branch_labels = depends_on = None

LEGACY = "'agent_execution_failed', 'client_disconnected', 'server_shutdown'"
CURRENT = (
    LEGACY
    + ", 'command_not_available', 'budget_exceeded', 'deadline_exceeded', 'usage_unavailable', 'queue_timeout', 'cleanup_timeout', 'worker_unavailable'"
)


def replace_constraint(codes):
    # Both DDL clauses form one atomic MySQL 8 ALTER; no interval without CHECK.
    op.execute(
        text(
            "ALTER TABLE messages DROP CHECK ck_messages_error_code, "
            "ADD CONSTRAINT ck_messages_error_code CHECK "
            f"(error_code IS NULL OR (status IN ('failed', 'cancelled') AND error_code IN ({codes})))"
        )
    )


def upgrade():
    replace_constraint(CURRENT)


def downgrade():
    # Never erase real stop reasons simply to satisfy an older schema.
    if op.get_bind().scalar(
        text(f"SELECT COUNT(*) FROM messages WHERE error_code NOT IN ({LEGACY})")
    ):
        raise RuntimeError(
            "Harness stop records require a reviewed rollback before restoring the legacy constraint"
        )
    replace_constraint(LEGACY)
