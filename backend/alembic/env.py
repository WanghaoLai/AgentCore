import asyncio

from alembic import context
from app.db import (  # noqa: F401 - Register lifecycle and review metadata.
    session_lifecycle,
    task_artifact,
    task_review,
    task_schema,
    task_workflow,
)
from app.db.async_engine import create_engine
from app.db.settings import DatabaseSettings
from sqlalchemy import text

config = context.config


def migrate(connection):
    context.configure(
        connection=connection,
        target_metadata=task_schema.metadata,
        compare_type=True,
        include_object=lambda obj, name, type_, reflected, compare_to: (
            name != "schema_migrations"
        ),
    )
    with context.begin_transaction():
        context.run_migrations()


async def online():
    settings = config.attributes.get("settings") or DatabaseSettings()
    engine = create_engine(settings)
    try:
        async with engine.connect() as connection:
            if (
                await connection.scalar(
                    text("SELECT GET_LOCK(:lock_name, 10)"),
                    {"lock_name": settings.database + ":schema"},
                )
                != 1
            ):
                raise RuntimeError("Could not acquire migration lock")
            await connection.commit()
            try:
                await connection.run_sync(migrate)
                await connection.commit()
            finally:
                await connection.rollback()
                await connection.execute(
                    text("SELECT RELEASE_LOCK(:lock_name)"),
                    {"lock_name": settings.database + ":schema"},
                )
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Online migration required: existing schema must be verified")
elif config.attributes.get("connection") is not None:
    migrate(config.attributes["connection"])
else:
    asyncio.run(online())
