"""HTTP submission against disposable MySQL with no Redis dependency."""

import asyncio
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from app import main
from app.auth import Identity, issue_token
from app.db.async_engine import session_factory
from app.db.schema import ChatSession, Membership, Message, ModelConfig
from app.db.task_schema import Task, TaskEvent, TaskOutbox, TaskRun
from app.services.chat import recover_interrupted
from app.services.credentials import CredentialVault
from app.settings import Settings
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from test_database_mysql import database_factory as _database_factory
from test_task_schema_mysql import async_for, create_graph, migration_config, new_id

database_factory = _database_factory
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)
MODEL_KEY = "private-task-model-key-fixture"
SIGNING_KEY = "test-task-signing-" * 4


@pytest.fixture
def task_platform(database_factory, tmp_path, monkeypatch):
    @asynccontextmanager
    async def setup(**settings_changes):
        with database_factory() as (sync_engine, name):
            with sync_engine.begin() as connection:
                command.upgrade(migration_config(connection), "head")
                owner = create_graph(connection)
                peer = create_graph(connection, existing_tenant=owner["tenant_id"])
                stranger = create_graph(connection)
                viewer = create_graph(connection, existing_tenant=owner["tenant_id"])
                connection.execute(
                    update(Membership)
                    .where(Membership.user_id == viewer["user_id"])
                    .values(role_code="viewer")
                )
                connection.execute(
                    update(ModelConfig)
                    .where(ModelConfig.id == owner["model_config_id"])
                    .values(
                        credential_ref="env:TASK_TEST_API_KEY",
                        model="task-fixture",
                        max_tokens=256,
                    )
                )
            monkeypatch.setenv("TASK_TEST_API_KEY", MODEL_KEY)
            engine = async_for(name)
            sessions = session_factory(engine)
            settings = Settings(
                _env_file=None,
                data_dir=tmp_path,
                durable_tasks_enabled=True,
                **settings_changes,
            )
            state = main.app.state
            vault = CredentialVault(settings)
            for key, value in (
                ("db_sessions", sessions),
                ("settings", settings),
                ("runtime", SimpleNamespace(secrets=frozenset())),
                ("credential_vault", vault),
                ("signing_key", SIGNING_KEY),
            ):
                monkeypatch.setitem(state._state, key, value)
            identities = {
                role: Identity(
                    graph["user_id"],
                    graph["tenant_id"],
                    role if role == "viewer" else "member",
                )
                for role, graph in (
                    ("owner", owner),
                    ("peer", peer),
                    ("stranger", stranger),
                    ("viewer", viewer),
                )
            }
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(main.app), base_url="http://fixture"
                ) as client:
                    headers = {
                        role: {
                            "Authorization": f"Bearer {issue_token(SimpleNamespace(app=main.app), identity)}"
                        }
                        for role, identity in identities.items()
                    }
                    yield SimpleNamespace(
                        client=client,
                        headers=headers,
                        settings=settings,
                        sessions=sessions,
                        vault=vault,
                        graph=owner,
                        db_name=name,
                    )
            finally:
                await engine.dispose()

    return setup


def submit(platform, key, *, role="owner", message="Hello phase 3"):
    return platform.client.post(
        "/api/v1/tasks",
        headers={**platform.headers[role], "Idempotency-Key": key},
        json={"agent_id": platform.graph["agent_id"], "message": message},
    )


@pytest.mark.asyncio
async def test_submit_is_atomic_idempotent_and_scoped(task_platform):
    async with task_platform() as platform:
        key = new_id()
        prompt = f"User input {MODEL_KEY}"
        first, repeat = await asyncio.gather(
            submit(platform, key, message=prompt), submit(platform, key, message=prompt)
        )
        assert first.status_code == repeat.status_code == 202
        assert first.json() == repeat.json()
        body = first.json()
        assert body["status"] == "queued"
        assert first.headers["location"] == f"/api/v1/tasks/{body['task_id']}"
        assert (await submit(platform, key, message="different")).status_code == 409
        assert (await submit(platform, key, role="viewer")).status_code == 403
        route = first.headers["location"]
        for role in ("peer", "stranger"):
            assert (
                await platform.client.get(route, headers=platform.headers[role])
            ).status_code == 404
        details = await platform.client.get(route, headers=platform.headers["owner"])
        assert details.status_code == 200 and details.json()["last_event_seq"] == 1
        assert MODEL_KEY not in details.text and "input_ciphertext" not in details.text
        async with platform.sessions() as db:
            task = await db.get(Task, body["task_id"])
            assert prompt not in task.input_ciphertext
            assert (
                platform.vault.decrypt_task_input(
                    task.input_ciphertext,
                    tenant=task.tenant_id,
                    owner=task.user_id,
                    task=task.id,
                )
                == prompt
            )
            with pytest.raises(RuntimeError, match="cannot be decrypted"):
                platform.vault.decrypt(
                    task.input_ciphertext,
                    tenant=task.tenant_id,
                    owner=task.user_id,
                    credential=task.id,
                )
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(Task)
                    .where(
                        Task.user_id == task.user_id, Task.tenant_id == task.tenant_id
                    )
                )
                == 1
            )
            for model in (TaskRun, TaskEvent, TaskOutbox):
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(model)
                        .where(model.task_id == task.id)
                    )
                    == 1
                )
            assert (
                await db.get(ChatSession, body["session_id"])
            ).execution_mode == "durable"
        await recover_interrupted(platform.sessions, platform.settings.data_dir)
        messages = await platform.client.get(
            f"/api/v1/sessions/{body['session_id']}/messages",
            headers=platform.headers["owner"],
        )
        assert [(m["role"], m["status"], m["content"]) for m in messages.json()] == [
            ("user", "completed", "User input [REDACTED]"),
            ("assistant", "streaming", ""),
        ]
        sessions = await platform.client.get(
            "/api/v1/sessions", headers=platform.headers["owner"]
        )
        assert {row["id"] for row in sessions.json()} == {platform.graph["session_id"]}
        assert (
            await platform.client.delete(
                f"/api/v1/sessions/{body['session_id']}",
                headers=platform.headers["owner"],
            )
        ).status_code == 409
        assert (
            await platform.client.post(
                "/api/v1/chat",
                headers=platform.headers["owner"],
                json={"session_id": body["session_id"], "message": "legacy append"},
            )
        ).status_code == 409


@pytest.mark.asyncio
async def test_lost_commit_response_is_recoverable_by_same_key(
    task_platform, monkeypatch
):
    async with task_platform() as platform:
        commit = platform.sessions.class_.commit

        async def lost_ack(db):
            await commit(db)
            raise OperationalError(
                "commit", None, RuntimeError("simulated lost response")
            )

        key = new_id()
        with monkeypatch.context() as patch:
            patch.setattr(platform.sessions.class_, "commit", lost_ack)
            assert (await submit(platform, key)).status_code == 503
        accepted = await submit(platform, key)
        assert accepted.status_code == 202
        async with platform.sessions() as db:
            messages = (
                await db.scalars(
                    select(Message).where(
                        Message.session_id == accepted.json()["session_id"]
                    )
                )
            ).all()
            assert len(messages) == 2


@pytest.mark.asyncio
async def test_flag_and_idempotency_header_validation(task_platform, monkeypatch):
    async with task_platform() as platform:
        headers = platform.headers["owner"]
        body = {"agent_id": platform.graph["agent_id"], "message": "hello"}
        invalid = await platform.client.post(
            "/api/v1/tasks", headers=headers, json=body
        )
        assert invalid.status_code == 422
        monkeypatch.setitem(
            main.app.state._state,
            "settings",
            platform.settings.model_copy(update={"durable_tasks_enabled": False}),
        )
        for response in (
            await submit(platform, new_id()),
            await platform.client.get("/api/v1/tasks", headers=headers),
        ):
            assert response.status_code == 404
            assert response.json()["detail"]["code"] == "durable_tasks_disabled"
