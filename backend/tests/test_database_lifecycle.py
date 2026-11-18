import asyncio
from types import SimpleNamespace

import httpx
import pytest
from app import main
from app.db import lifecycle
from app.db.engine import get_db
from fastapi import HTTPException
from pydantic import SecretStr
from starlette.datastructures import State


@pytest.mark.parametrize("failure", [False, True])
def test_database_lifecycle_closes_pool_and_hides_connection_failures(
    monkeypatch, failure
):
    async def scenario():
        disposed = []
        engine = SimpleNamespace(dispose=lambda: disposed.append(True))
        factory = object()
        settings = SimpleNamespace(
            enabled=True, user="test", password=SecretStr("private-db-password")
        )
        monkeypatch.setattr(lifecycle, "DatabaseSettings", lambda: settings)
        monkeypatch.setattr(lifecycle, "create_database_engine", lambda _: engine)
        monkeypatch.setattr(lifecycle, "session_factory", lambda _: factory)

        def verify(_):
            if failure:
                raise RuntimeError("private-db-password: internal connection details")

        monkeypatch.setattr(lifecycle, "verify_connection", verify)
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
                assert app.state.db_engine is engine
                assert app.state.db_sessions is factory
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
def test_unconfigured_or_disabled_database_keeps_chat_optional(monkeypatch, settings):
    async def scenario():
        monkeypatch.setattr(lifecycle, "DatabaseSettings", lambda: settings)
        monkeypatch.setattr(
            lifecycle,
            "create_database_engine",
            lambda _: pytest.fail("No engine expected"),
        )
        app = SimpleNamespace(state=State())
        async with lifecycle.database_lifespan(app) as secrets:
            assert not secrets and app.state.db_engine is None

    asyncio.run(scenario())


def test_session_dependency_rolls_back_failed_work_and_closes():
    events = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("close")

        def rollback(self):
            events.append("rollback")

    session = Session()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(db_sessions=lambda: session))
    )
    dependency = get_db(request)
    assert next(dependency) is session
    with pytest.raises(RuntimeError):
        dependency.throw(RuntimeError("transaction failed"))
    assert events == ["rollback", "close"]


def test_session_dependency_returns_503_if_not_configured():
    request = SimpleNamespace(app=SimpleNamespace(state=State()))
    with pytest.raises(HTTPException) as caught:
        next(get_db(request))
    assert caught.value.status_code == 503


def test_database_health_is_read_only_and_does_not_expose_errors(monkeypatch):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(main.app), base_url="http://test"
        ) as client:
            monkeypatch.setattr(main.app.state, "db_engine", None, raising=False)
            assert (await client.get("/health/db")).status_code == 503
            monkeypatch.setattr(main.app.state, "db_engine", object())
            monkeypatch.setattr(main, "verify_connection", lambda _: None)
            response = await client.get("/health/db")
            assert response.json() == {"status": "ok", "database": "agentcore"}

            def failed(_):
                raise RuntimeError("private-password traceback")

            monkeypatch.setattr(main, "verify_connection", failed)
            response = await client.get("/health/db")
            assert response.status_code == 503
            assert "private" not in response.text and "traceback" not in response.text

    asyncio.run(scenario())
