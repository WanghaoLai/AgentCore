"""Persist the existing frontend's Agent presentation and session bookmark fields."""

import sqlalchemy as sa
from alembic import op

revision = "0002_frontend_fields"
down_revision = "0001_initial"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "agents",
        sa.Column("category", sa.String(64), nullable=False, server_default="通用助手"),
    )
    op.add_column(
        "agents",
        sa.Column("icon", sa.String(16), nullable=False, server_default="general"),
    )
    op.add_column(
        "sessions",
        sa.Column("starred", sa.Boolean(), nullable=False, server_default="0"),
    )


def downgrade():
    op.drop_column("sessions", "starred")
    op.drop_column("agents", "icon")
    op.drop_column("agents", "category")
