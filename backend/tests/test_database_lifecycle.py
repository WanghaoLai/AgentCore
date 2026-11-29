import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from app import main
from app.db import lifecycle
from app.db.async_engine import SCHEMA_REVISION, DatabaseRevisionError, get_db
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy.exc import ProgrammingError
from starlette.datastructures import State


@pytest.mark.parametrize("failure", [False, True])
def test_async_database_lifecycle_closes_pool_and_hides_failures(monkeypatch, failure):
    async def scenario():
        disposed = []

        async def dispose():
            disposed.append(True)

        engine = SimpleNamespace(dispose=dispose)
        factory = object()
        settings = SimpleNamespace(
            enabled=True, user="test", password=SecretStr("private-db-password")
        )
        monkeypatch.setattr(lifecycle, "DatabaseSettings", lambda: settings)
        monkeypatch.setattr(lifecycle, "create_engine", lambda _: engine)
        monkeypatch.setattr(lifecycle, "session_factory", lambda _: factory)

        async def verify(_):
            if failure:
                raise RuntimeError("private-db-password: internal connection details")

        monkeypatch.setattr(lifecycle, "verify_connection", verify)
        monkeypatch.setattr(lifecycle, "verify_revision", verify)
        app = SimpleNamespace(state=State())
        if failure:
            with pytest.raises(
                RuntimeError, match="Database connection failed"
            ) as caught:
                async with lifecycle.database_lifespan(app):
                    pytest.fail("Failed startup must not yield")
            assert "private-db-password" not in str(caught.value)
        else:
            async with lifecycle.database_lifespan(app) as secrets:
                assert secrets == frozenset({"private-db-password"})
                assert (
                    app.state.db_engine is engine and app.state.db_sessions is factory
                )
        assert disposed == [True]
        assert app.state.db_engine is None and app.state.db_sessions is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "settings",
    [
        SimpleNamespace(enabled=False, user="test"),
        SimpleNamespace(enabled=True, user=None),
    ],
)
def test_disabled_database_has_no_sessions(monkeypatch, settings):
    async def scenario():
        monkeypatch.setattr(lifecycle, "DatabaseSettings", lambda: settings)
        monkeypatch.setattr(
            lifecycle, "create_engine", lambda _: pytest.fail("No engine expected")
        )
        app = SimpleNamespace(state=State())
        async with lifecycle.database_lifespan(app) as secrets:
            assert not secrets and app.state.db_sessions is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("versions", "mysql_error", "expected_error"),
    [
        (["0005_loop_stop_reason"], None, DatabaseRevisionError),
        ([], None, DatabaseRevisionError),
        ([SCHEMA_REVISION, "private-unexpected-revision"], None, DatabaseRevisionError),
        (None, 1146, DatabaseRevisionError),  # No Alembic metadata table.
        (None, 1142, RuntimeError),  # SELECT denied is not a migration issue.
        ([SCHEMA_REVISION], None, None),
    ],
)
def test_real_revision_check_gates_pool_publication_and_always_disposes(
    monkeypatch, versions, mysql_error, expected_error
):
    async def scenario():
        disposed = []

        async def scalars(_statement):
            if mysql_error is not None:
                raise ProgrammingError(
                    "SELECT version_num FROM alembic_version",
                    {},
                    Exception(mysql_error, "private-db-password: internal error"),
                )
            return SimpleNamespace(all=lambda: versions)

        @asynccontextmanager
        async def connect():
            yield SimpleNamespace(scalars=scalars)

        async def dispose():
            disposed.append(True)

        async def verify_connection(_engine):
            pass

        settings = SimpleNamespace(
            enabled=True, user="test", password=SecretStr("private-db-password")
        )
        monkeypatch.setattr(lifecycle, "DatabaseSettings", lambda: settings)
        monkeypatch.setattr(
            lifecycle,
            "create_engine",
            lambda _: SimpleNamespace(connect=connect, dispose=dispose),
        )
        monkeypatch.setattr(lifecycle, "verify_connection", verify_connection)
        factory = object()
        monkeypatch.setattr(lifecycle, "session_factory", lambda _: factory)
        app = SimpleNamespace(state=State())
        if expected_error is None:
            async with lifecycle.database_lifespan(app):
                assert app.state.db_sessions is factory
        else:
            with pytest.raises(expected_error) as caught:
                async with lifecycle.database_lifespan(app):
                    pytest.fail("Stale or ambiguous revisions must block startup")
            assert type(caught.value) is expected_error
            message = str(caught.value)
            assert "private-" not in message
            if expected_error is DatabaseRevisionError:
                assert SCHEMA_REVISION in message
                assert "backend/alembic.ini current" in message
                assert "backend/alembic.ini upgrade head" in message
            else:
                assert "Database connection failed" in message
        assert disposed == [True]
        assert app.state.db_engine is None and app.state.db_sessions is None

    asyncio.run(scenario())


def test_async_session_dependency_closes_on_failure():
    async def scenario():
        events = []

        class Session:
            async def close(self):
                events.append("close-and-rollback")

        session = Session()
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(db_sessions=lambda: session))
        )
        dependency = get_db(request)
        assert await anext(dependency) is session
        with pytest.raises(RuntimeError):
            await dependency.athrow(RuntimeError("transaction failed"))
        assert events == ["close-and-rollback"]
        with pytest.raises(HTTPException) as caught:
            await anext(get_db(SimpleNamespace(app=SimpleNamespace(state=State()))))
        assert caught.value.status_code == 503

    asyncio.run(scenario())


def test_database_health_is_read_only_and_hides_errors(monkeypatch):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(main.app), base_url="http://test"
        ) as client:
            monkeypatch.setitem(main.app.state._state, "db_engine", None)
            assert (await client.get("/health/db")).status_code == 503
            monkeypatch.setitem(main.app.state._state, "db_engine", object())

            async def verify(_):
                pass

            monkeypatch.setattr(main, "verify_connection", verify)
            assert (await client.get("/health/db")).json() == {
                "status": "ok",
                "database": "agentcore",
            }

            async def failed(_):
                raise RuntimeError("private-password traceback")

            monkeypatch.setattr(main, "verify_connection", failed)
            response = await client.get("/health/db")
            assert response.status_code == 503
            assert "private" not in response.text and "traceback" not in response.text

    asyncio.run(scenario())
