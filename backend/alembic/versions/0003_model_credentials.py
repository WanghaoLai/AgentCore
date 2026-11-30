"""Private encrypted model credentials; old shared/environment configurations remain intact."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003_model_credentials"
down_revision = "0002_frontend_fields"
branch_labels = depends_on = None


def upgrade():
    identifier = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
    utc = mysql.DATETIME(fsp=6)
    op.create_table(
        "model_credentials",
        sa.Column("id", identifier, primary_key=True),
        sa.Column("tenant_id", identifier, nullable=False),
        sa.Column("owner_user_id", identifier, nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("key_version", sa.String(16), nullable=False, server_default="v1"),
        sa.Column("key_hint", sa.String(16), nullable=False),
        sa.Column(
            "created_at",
            utc,
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
        ),
        sa.Column(
            "updated_at",
            utc,
            nullable=False,
            server_default=sa.text(
                "CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6)"
            ),
        ),
        sa.UniqueConstraint(
            "tenant_id", "owner_user_id", "id", name="uq_credentials_owner_id"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_credentials_membership",
            ondelete="RESTRICT",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.add_column(
        "model_configs", sa.Column("owner_user_id", identifier, nullable=True)
    )
    op.add_column(
        "model_configs", sa.Column("credential_id", identifier, nullable=True)
    )
    op.create_foreign_key(
        "fk_models_owner",
        "model_configs",
        "memberships",
        ["tenant_id", "owner_user_id"],
        ["tenant_id", "user_id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_models_credential",
        "model_configs",
        "model_credentials",
        ["tenant_id", "owner_user_id", "credential_id"],
        ["tenant_id", "owner_user_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_models_credential_owner",
        "model_configs",
        "credential_id IS NULL OR (owner_user_id IS NOT NULL AND credential_ref IS NULL)",
    )
    op.add_column("agents", sa.Column("owner_user_id", identifier, nullable=True))
    op.create_foreign_key(
        "fk_agents_owner",
        "agents",
        "memberships",
        ["tenant_id", "owner_user_id"],
        ["tenant_id", "user_id"],
        ondelete="RESTRICT",
    )


def downgrade():
    raise RuntimeError(
        "Credential downgrade would discard encrypted keys; export/restore explicitly"
    )
