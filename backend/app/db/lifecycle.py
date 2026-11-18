from contextlib import asynccontextmanager

import anyio

from app.db.engine import create_database_engine, session_factory, verify_connection
from app.db.settings import DatabaseSettings


@asynccontextmanager
async def database_lifespan(app):
    settings = DatabaseSettings()
    app.state.db_engine = None
    app.state.db_sessions = None
    if not settings.enabled or settings.user is None:
        yield frozenset()
        return
    engine = create_database_engine(settings)
    try:
        try:
            await anyio.to_thread.run_sync(verify_connection, engine)
        except Exception:  # noqa: BLE001 - Connection exceptions can contain credentials.
            raise RuntimeError(
                "Database connection failed; check local configuration"
            ) from None
        app.state.db_engine = engine
        app.state.db_sessions = session_factory(engine)
        password = settings.password.get_secret_value()
        yield frozenset({password}) if password else frozenset()
    finally:
        app.state.db_sessions = None
        app.state.db_engine = None
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(engine.dispose)
