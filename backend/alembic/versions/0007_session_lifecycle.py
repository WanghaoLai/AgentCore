"""Keep deletion intent independent of the lifetime of the session row."""

from alembic import op
from app.db.session_lifecycle import register_session_deletions
from sqlalchemy import MetaData, inspect, text

revision = "0007_session_lifecycle"
down_revision = "0006_durable_tasks"
branch_labels = depends_on = None


def upgrade():
    register_session_deletions(MetaData()).create(op.get_bind(), checkfirst=True)


def downgrade():
    connection = op.get_bind()
    if not inspect(connection).has_table("session_deletions"):
        return
    if connection.scalar(text("SELECT 1 FROM session_deletions LIMIT 1")):
        raise RuntimeError("Session deletion audit requires a reviewed rollback")
    op.drop_table("session_deletions")
