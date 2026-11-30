from contextlib import asynccontextmanager

import anyio

from app.db.async_engine import (
    DatabaseRevisionError,
    create_engine,
    session_factory,
    verify_connection,
    verify_revision,
)
from app.db.settings import DatabaseSettings


@asynccontextmanager
async def database_resources():
    settings = DatabaseSettings()
    if not settings.enabled or settings.user is None:
        yield None, None, frozenset()
        return
    engine = create_engine(settings)
    try:
        try:
            await verify_connection(engine)
            await verify_revision(engine)
        except DatabaseRevisionError:
            raise
        except Exception:  # noqa: BLE001 - Connection exceptions can contain credentials.
            raise RuntimeError(
                "Database connection failed; check local configuration"
            ) from None
        password = settings.password.get_secret_value()
        yield (
            engine,
            session_factory(engine),
            frozenset({password}) if password else frozenset(),
        )
    finally:
        with anyio.CancelScope(shield=True):
            await engine.dispose()


@asynccontextmanager
async def database_lifespan(app):
    app.state.db_engine = None
    app.state.db_sessions = None
    async with database_resources() as (engine, sessions, secrets):
        app.state.db_engine = engine
        app.state.db_sessions = sessions
        try:
            yield secrets
        finally:
            app.state.db_engine = None
            app.state.db_sessions = None
