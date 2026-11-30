"""Verify/adopt the original schema, or initialize an empty database. Never blind-stamp."""

from alembic import op
from app.db.initial_schema import Base, Role
from app.db.migrate import (
    MIGRATIONS,
    ROLE_SEEDS,
    VERSION,
    schema_checksum,
    verify_schema,
)
from sqlalchemy import insert, inspect

revision = "0001_initial"
down_revision = None
branch_labels = depends_on = None


def upgrade():
    connection = op.get_bind()
    existing = set(inspect(connection).get_table_names()) - {"alembic_version"}
    if not existing:
        Base.metadata.create_all(connection)
        MIGRATIONS.create(connection)
        connection.execute(insert(Role), ROLE_SEEDS)
        connection.execute(
            insert(MIGRATIONS), {"version": VERSION, "checksum": schema_checksum()}
        )
    verify_schema(connection, allow_alembic=True)


def downgrade():
    raise RuntimeError(
        "Refusing to drop the initial business tables; restore a backup explicitly"
    )
