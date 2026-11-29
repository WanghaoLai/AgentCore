"""Async database access for application requests; sync engine is legacy migration-only."""

from collections.abc import AsyncIterator

import anyio
from fastapi import HTTPException, Request
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.settings import DatabaseSettings

SCHEMA_REVISION = "0007_session_lifecycle"


class DatabaseRevisionError(RuntimeError):
    def __init__(self):
        super().__init__(
            f"Database migration required: expected {SCHEMA_REVISION}. "
            "Run `.venv/bin/alembic -c backend/alembic.ini current` to check "
            "the installed revision. If behind, back up the database and run "
            "`.venv/bin/alembic -c backend/alembic.ini upgrade head`."
        )


def create_engine(settings: DatabaseSettings):
    engine = create_async_engine(
        settings.url.set(drivername="mysql+asyncmy"),
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        connect_args={"connect_timeout": 5},
        hide_parameters=True,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def configure(connection, _):
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION time_zone = '+00:00'")
            cursor.execute("SET SESSION foreign_key_checks = 1")
            cursor.execute(
                "SET SESSION sql_mode = 'STRICT_TRANS_TABLES,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'"
            )

    return engine


async def verify_connection(engine):
    async with engine.connect() as connection:
        if await connection.scalar(text("SELECT DATABASE()")) != "agentcore":
            raise RuntimeError("Unexpected database target")
        await connection.execute(text("SELECT 1"))


async def verify_revision(engine):
    async with engine.connect() as connection:
        try:
            versions = (
                await connection.scalars(
                    text("SELECT version_num FROM alembic_version")
                )
            ).all()
        except DBAPIError as error:
            # MySQL ER_NO_SUCH_TABLE: the database has no Alembic metadata yet.
            if error.orig.args[:1] == (1146,):
                raise DatabaseRevisionError() from None
            raise
        if versions != [SCHEMA_REVISION]:
            raise DatabaseRevisionError()


def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    factory = getattr(request.app.state, "db_sessions", None)
    if factory is None:
        raise HTTPException(503, "Database is not configured")
    session = factory()
    try:
        yield session
    finally:
        with anyio.CancelScope(shield=True):
            await session.close()
