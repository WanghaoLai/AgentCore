from collections.abc import Iterator

from fastapi import HTTPException, Request
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.settings import DatabaseSettings


def create_database_engine(settings: DatabaseSettings) -> Engine:
    engine = create_engine(
        settings.url,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        connect_args={"connect_timeout": 5, "read_timeout": 30, "write_timeout": 30},
        hide_parameters=True,
        echo=False,
    )

    @event.listens_for(engine, "connect")
    def configure_connection(connection, _):
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION time_zone = '+00:00'")
            cursor.execute("SET SESSION foreign_key_checks = 1")
            cursor.execute(
                "SET SESSION sql_mode = 'STRICT_TRANS_TABLES,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION'"
            )

    return engine


def verify_connection(engine: Engine) -> None:
    with engine.connect() as connection:
        if connection.scalar(text("SELECT DATABASE()")) != "agentcore":
            raise RuntimeError("Unexpected database target")
        connection.execute(text("SELECT 1"))


def session_factory(engine: Engine):
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def get_db(request: Request) -> Iterator[Session]:
    """Sync FastAPI dependency; transaction commit remains explicit at the service layer."""
    factory = getattr(request.app.state, "db_sessions", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    with factory() as session:
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
