"""Record operator decisions for durable task review."""

from alembic import op
from app.db.task_review import register_task_reviews
from app.db.task_schema_v1 import register_task_tables
from sqlalchemy import MetaData, inspect, text

revision = "0008_task_review"
down_revision = "0007_session_lifecycle"
branch_labels = depends_on = None


def upgrade():
    metadata = MetaData()
    register_task_tables(metadata)
    register_task_reviews(metadata).create(op.get_bind(), checkfirst=True)


def downgrade():
    connection = op.get_bind()
    if not inspect(connection).has_table("task_reviews"):
        return
    if connection.scalar(text("SELECT 1 FROM task_reviews LIMIT 1")):
        raise RuntimeError("Task review audit requires a reviewed rollback")
    op.drop_table("task_reviews")
