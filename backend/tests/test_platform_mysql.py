"""Real MySQL + HTTP API acceptance. Only generated scratch databases are dropped."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from app import main
from app.auth import password_hasher
from app.db.async_engine import SCHEMA_REVISION, create_engine, session_factory
from app.db.engine import create_database_engine
from app.db.migrate import apply_schema
from app.db.schema import (
    Membership,
    Message,
    Tenant,
    User,
)
from app.db.settings import DatabaseSettings
from app.runtime.types import RunEvent, RunResult
from app.settings import Settings
from sqlalchemy import inspect, select, text

pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
    reason="Requires local disposable MySQL databases",
)


@pytest.fixture(scope="module")
def mysql_name():
    settings = DatabaseSettings()
    admin = create_database_engine(settings)
    name = "agentcore_test_" + uuid4().hex
    with admin.begin() as connection:
        connection.execute(
            text(
                f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        )
    legacy = create_database_engine(settings.model_copy(update={"database": name}))
    try:
        apply_schema(legacy, expected_database=name)
        with legacy.begin() as connection:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.upgrade(config, "head")
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == SCHEMA_REVISION
            )
            # Empty-data roundtrip validates backward compatibility without
            # rewriting any historical message codes.
            command.downgrade(config, "0003_model_credentials")
            command.upgrade(config, "head")
            assert connection.scalar(text("SELECT COUNT(*) FROM roles")) == 4
            assert "starred" in {
                c["name"] for c in inspect(connection).get_columns("sessions")
            }
        # Exercise the real async migration entry point and named lock as well.
        online_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        online_config.attributes["settings"] = settings.model_copy(
            update={"database": name}
        )
        command.upgrade(online_config, "head")
        yield name
    finally:
        legacy.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP DATABASE `{name}`"))
        admin.dispose()


class Runtime:
    secrets = frozenset({"credential-known"})

    def __init__(self):
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        return RunResult("公开回答", request.session_id)

    async def stream(self, request):
        self.requests.append(request)
        yield RunEvent("run.started", request.run_id, request.session_id)
        yield RunEvent(
            "text.delta", request.run_id, request.session_id, {"delta": "公开回答"}
        )
        if request.message == "fail":
            yield RunEvent.failed(request)
        else:
            yield RunEvent(
                "run.completed",
                request.run_id,
                request.session_id,
                {
                    "content": "公开回答",
                    "usage": {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
                },
            )


@pytest.fixture
def platform(mysql_name, monkeypatch, tmp_path):
    @asynccontextmanager
    async def setup(runtime=None):
        engine = create_engine(
            DatabaseSettings().model_copy(update={"database": mysql_name})
        )
        factory = session_factory(engine)
        settings = Settings(data_dir=tmp_path)
        monkeypatch.setitem(main.app.state._state, "db_sessions", factory)
        monkeypatch.setitem(main.app.state._state, "settings", settings)
        from app.services.credentials import CredentialVault

        monkeypatch.setitem(
            main.app.state._state, "credential_vault", CredentialVault(settings)
        )
        monkeypatch.setitem(main.app.state._state, "signing_key", "test-key-" * 8)
        monkeypatch.setitem(main.app.state._state, "runtime", runtime or Runtime())
        monkeypatch.setenv("TEST_MODEL_API_KEY", "credential-known")
        suffix = uuid4().hex
        emails = {}
        users = {}
        async with factory() as db:
            tenant = Tenant(name="本地测试", slug=suffix)
            db.add(tenant)
            await db.flush()
            for role in ("owner", "member", "viewer"):
                user = User(
                    email=f"{role}-{suffix}@example.test",
                    display_name=role,
                    password_hash=password_hasher.hash(" Strong password 123! "),
                )
                db.add(user)
                await db.flush()
                db.add(Membership(tenant_id=tenant.id, user_id=user.id, role_code=role))
                emails[role] = user.email
                users[role] = user.id
            await db.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(main.app), base_url="http://test"
        ) as client:
            tokens = {}
            for role, email in emails.items():
                response = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": " Strong password 123! "},
                )
                assert response.status_code == 200, response.text
                assert "HttpOnly" in response.headers["set-cookie"]
                tokens[role] = {
                    "Authorization": "Bearer " + response.json()["access_token"]
                }
            try:
                yield client, tokens, factory, tenant.id, users
            finally:
                await engine.dispose()

    return setup


MODEL = {
    "name": "测试模型",
    "provider": "OpenAI",
    "model": "controlled-model",
    "credential_ref": "env:TEST_MODEL_API_KEY",
    "temperature": 0.4,
    "max_tokens": 256,
    "is_enabled": True,
}


async def create_graph(client, headers, model=None):
    response = await client.post(
        "/api/v1/model-configs", headers=headers, json=model or MODEL
    )
    assert response.status_code == 201, response.text
    model = response.json()
    response = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": "助手",
            "model_config_id": model["id"],
            "system_prompt": "Answer concisely in Chinese.",
            "category": "数据分析",
            "icon": "data",
        },
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    response = await client.post(
        "/api/v1/sessions", headers=headers, json={"agent_id": agent["id"]}
    )
    assert response.status_code == 201, response.text
    return model, agent, response.json()


def test_auth_rbac_validation_and_current_membership(platform):
    async def scenario():
        async with platform() as (client, tokens, _factory, tenant, users):
            client.cookies.clear()
            assert (await client.get("/api/v1/agents")).status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "missing@example.test", "password": "wrong"},
                )
            ).status_code == 401
            response = await client.post(
                "/api/v1/auth/login", json={"email": "bad", "password": "private-input"}
            )
            assert response.status_code == 422 and "private-input" not in response.text
            response = await client.post(
                "/api/v1/model-configs", headers=tokens["member"], json=MODEL
            )
            assert response.status_code == 403
            assert (
                await client.get(
                    "/api/v1/users/me", headers={"Authorization": "Bearer invalid"}
                )
            ).status_code == 401
            response = await client.patch(
                "/api/v1/users/me",
                headers=tokens["member"],
                json={"display_name": "新名称"},
            )
            assert response.json()["display_name"] == "新名称"
            response = await client.patch(
                f"/api/v1/memberships/{users['member']}",
                headers=tokens["owner"],
                json={"status": "inactive"},
            )
            assert response.status_code == 200
            assert (
                await client.get("/api/v1/users/me", headers=tokens["member"])
            ).status_code == 401
            claims = {
                "sub": users["owner"],
                "tenant": tenant,
                "iat": 1,
                "exp": 2,
                "iss": "agentcore",
                "aud": "agentcore-local",
            }
            expired = jwt.encode(claims, "test-key-" * 8, algorithm="HS256")
            assert (
                await client.get(
                    "/api/v1/users/me", headers={"Authorization": "Bearer " + expired}
                )
            ).status_code == 401

    asyncio.run(scenario())


def test_atomic_capability_selection_and_safe_service_toggle(platform):
    from app.db.schema import Agent

    async def scenario():
        async with platform() as (client, tokens, factory, _tenant, _users):
            _, agent, _ = await create_graph(client, tokens["owner"])
            for role in ("owner", "member", "viewer"):
                config = await client.get(
                    "/api/v1/harness/config", headers=tokens[role]
                )
                assert (
                    config.status_code == 200
                    and config.json()["child_agents_enabled"] is False
                )
                assert set(config.json()) == {
                    "enabled",
                    "child_agents_enabled",
                    "limits",
                }
            server = await client.post(
                "/api/v1/mcp/servers",
                headers=tokens["owner"],
                json={
                    "expected_revision": 0,
                    "name": "source",
                    "transport": "knowledge",
                    "tools": ["search", "get_document"],
                },
            )
            server_id = server.json()["server"]["id"]
            assert (
                await client.post(
                    "/api/v1/skills/publish",
                    headers=tokens["owner"],
                    json={"expected_revision": 1, "name": "business-research"},
                )
            ).status_code == 200
            endpoint = "/api/v1/agents/" + agent["id"] + "/capabilities"
            invalid = await client.put(
                endpoint,
                headers=tokens["owner"],
                json={
                    "expected_revision": 2,
                    "server_ids": [server_id],
                    "names": ["not-published"],
                },
            )
            assert invalid.status_code == 404
            before = (
                await client.get(
                    "/api/v1/agents/" + agent["id"] + "/mcp", headers=tokens["owner"]
                )
            ).json()
            assert before["revision"] == 2 and before["server_ids"] == []
            chosen = await client.put(
                endpoint,
                headers=tokens["owner"],
                json={
                    "expected_revision": 2,
                    "server_ids": [server_id],
                    "names": ["business-research"],
                },
            )
            assert chosen.status_code == 200 and chosen.json()["revision"] == 3
            skill_view = (
                await client.get(
                    "/api/v1/agents/" + agent["id"] + "/skills", headers=tokens["owner"]
                )
            ).json()
            assert skill_view["revision"] == 3 and skill_view["skills"][0]["available"]
            async with factory() as db:
                (await db.get(Agent, agent["id"])).owner_user_id = None
                await db.commit()
            for role in ("member", "viewer"):
                assert (
                    await client.put(
                        endpoint,
                        headers=tokens[role],
                        json={"expected_revision": 3, "server_ids": [], "names": []},
                    )
                ).status_code == 403
                assert (
                    await client.patch(
                        "/api/v1/mcp/servers/" + server_id,
                        headers=tokens[role],
                        json={"expected_revision": 3, "enabled": False},
                    )
                ).status_code == 403
            updated = await client.patch(
                "/api/v1/mcp/servers/" + server_id,
                headers=tokens["owner"],
                json={"expected_revision": 3, "enabled": False},
            )
            assert updated.status_code == 200 and updated.json()["revision"] == 4
            view = (
                await client.get(
                    "/api/v1/agents/" + agent["id"] + "/skills", headers=tokens["owner"]
                )
            ).json()
            assert view["skills"][0]["reason"] == "mcp_unavailable"

    asyncio.run(scenario())


def test_skill_publication_and_agent_selection_use_existing_rbac_and_revision(platform):
    from app.db.schema import Agent

    async def scenario():
        async with platform() as (client, tokens, factory, _tenant, _users):
            _, agent, _ = await create_graph(client, tokens["owner"])
            endpoint = "/api/v1/agents/" + agent["id"] + "/skills"
            for role in ("member", "viewer"):
                assert (
                    await client.get("/api/v1/skills", headers=tokens[role])
                ).status_code == 403
                assert (
                    await client.post(
                        "/api/v1/skills/publish",
                        headers=tokens[role],
                        json={"expected_revision": 0, "name": "business-research"},
                    )
                ).status_code == 403
                assert (
                    await client.get(endpoint, headers=tokens[role])
                ).status_code == 404
            catalog = await client.get("/api/v1/skills", headers=tokens["owner"])
            assert (
                catalog.status_code == 200
                and catalog.json()["catalog"][0]["name"] == "business-research"
            )
            published = await client.post(
                "/api/v1/skills/publish",
                headers=tokens["owner"],
                json={"expected_revision": 0, "name": "business-research"},
            )
            assert published.status_code == 200 and published.json()["revision"] == 1
            assert "SKILL.md" not in published.text and "content" not in published.text
            assert (
                await client.post(
                    "/api/v1/skills/publish",
                    headers=tokens["owner"],
                    json={"expected_revision": 0, "name": "business-research"},
                )
            ).status_code == 409
            assert (
                await client.put(
                    endpoint,
                    headers=tokens["owner"],
                    json={"expected_revision": 1, "names": ["../private"]},
                )
            ).status_code == 422
            selected = await client.put(
                endpoint,
                headers=tokens["owner"],
                json={"expected_revision": 1, "names": ["business-research"]},
            )
            assert selected.status_code == 200 and selected.json()["revision"] == 2
            view = (await client.get(endpoint, headers=tokens["owner"])).json()
            assert view["skills"][0]["reason"] == "mcp_unavailable"
            async with factory() as db:
                (await db.get(Agent, agent["id"])).owner_user_id = None
                await db.commit()
            for role in ("member", "viewer"):
                assert (
                    await client.get(endpoint, headers=tokens[role])
                ).status_code == 200
                assert (
                    await client.put(
                        endpoint,
                        headers=tokens[role],
                        json={"expected_revision": 2, "names": []},
                    )
                ).status_code == 403
            cleared = await client.put(
                endpoint,
                headers=tokens["owner"],
                json={"expected_revision": 2, "names": []},
            )
            assert cleared.status_code == 200 and cleared.json()["names"] == []

    asyncio.run(scenario())


def test_custom_skill_api_respects_role_and_keeps_draft_private(platform):
    async def scenario():
        async with platform() as (client, tokens, _factory, _tenant, _users):
            _, agent, _ = await create_graph(client, tokens["owner"])
            collection = "/api/v1/skills/custom"
            path = collection + "/meeting-summary"
            agent_skills = f"/api/v1/agents/{agent['id']}/skills"
            content = {
                "description": "整理纪要",
                "body": "## 私有草稿\n- 列出行动项",
                "requires_knowledge_mcp": False,
            }
            payload = {
                "name": "meeting-summary",
                "expected_revision": 0,
                "content": content,
            }
            for role in ("member", "viewer"):
                headers = tokens[role]
                assert (
                    await client.post(collection, headers=headers, json=payload)
                ).status_code == 403
                assert (await client.get(path, headers=headers)).status_code == 403
                assert (
                    await client.put(
                        path,
                        headers=headers,
                        json={"expected_revision": 0, "content": content},
                    )
                ).status_code == 403

            owner = tokens["owner"]
            created = await client.post(collection, headers=owner, json=payload)
            assert created.status_code == 201 and created.json()["revision"] == 1
            assert (await client.get(path, headers=owner)).json() == {
                "revision": 1,
                "content": content,
            }
            assert not (await client.get(agent_skills, headers=owner)).json()["skills"]
            catalog = (await client.get("/api/v1/skills", headers=owner)).json()
            assert catalog["catalog"][1]["source"] == "workspace"
            assert "body" not in catalog["catalog"][1]

            duplicate = await client.post(
                collection, headers=owner, json={**payload, "expected_revision": 1}
            )
            assert (
                duplicate.status_code == 409
                and duplicate.json()["detail"]["code"] == "skill_conflict"
            )
            stale = await client.put(
                path,
                headers=owner,
                json={"expected_revision": 0, "content": content, "publish": True},
            )
            assert (
                stale.status_code == 409
                and stale.json()["detail"]["code"] == "revision_conflict"
            )
            published = await client.put(
                path,
                headers=owner,
                json={"expected_revision": 1, "content": content, "publish": True},
            )
            assert published.status_code == 200 and published.json()["revision"] == 2
            view = (await client.get(agent_skills, headers=owner)).json()["skills"][0]
            assert view["available"] and view["source"] == "workspace"
            assert "body" not in view

    asyncio.run(scenario())


def test_mcp_management_rbac_revisions_selection_and_safe_projection(platform):
    from app.db.schema import Agent

    async def scenario():
        async with platform() as (client, tokens, factory, tenant, _users):
            _, agent, _ = await create_graph(client, tokens["owner"])
            base = "/api/v1/mcp/servers"
            selected = "/api/v1/agents/" + agent["id"] + "/mcp"
            values = {
                "expected_revision": 0,
                "name": "Published knowledge",
                "transport": "knowledge",
                "tools": ["search", "get_document"],
            }
            for role in ("member", "viewer"):
                assert (
                    await client.post(base, headers=tokens[role], json=values)
                ).status_code == 403
                assert (await client.get(base, headers=tokens[role])).status_code == 403
                assert (
                    await client.get(selected, headers=tokens[role])
                ).status_code == 404
            created = await client.post(base, headers=tokens["owner"], json=values)
            assert created.status_code == 201, created.text
            server_id = created.json()["server"]["id"]
            assert created.json()["revision"] == 1
            stale = await client.post(base, headers=tokens["owner"], json=values)
            assert stale.status_code == 409
            assert (
                await client.put(
                    selected,
                    headers=tokens["owner"],
                    json={"expected_revision": 1, "server_ids": [str(uuid4())]},
                )
            ).status_code == 404
            chosen = await client.put(
                selected,
                headers=tokens["owner"],
                json={"expected_revision": 1, "server_ids": [server_id]},
            )
            assert chosen.status_code == 200 and chosen.json()["revision"] == 2
            current = await client.get(selected, headers=tokens["owner"])
            assert current.json()["configuration_status"] == "configured"
            assert current.json()["requires_harness"] is True
            # Existing tenant-shared Agent: readers can inspect selection, but
            # neither a member nor viewer can change the administrator's grants.
            async with factory() as db:
                (await db.get(Agent, agent["id"])).owner_user_id = None
                await db.commit()
            for role in ("member", "viewer"):
                visible = await client.get(selected, headers=tokens[role])
                assert visible.status_code == 200 and not visible.json()["can_manage"]
                assert (
                    await client.put(
                        selected,
                        headers=tokens[role],
                        json={"expected_revision": 2, "server_ids": []},
                    )
                ).status_code == 403
            reference = (
                "env:AGENTCORE_MCP_" + tenant.replace("-", "").upper() + "_SOURCE_TOKEN"
            )
            remote = {
                "expected_revision": 2,
                "name": "remote",
                "transport": "https",
                "url": "https://mcp.example.test/mcp",
                "authorization_ref": reference,
                "tools": ["read"],
            }
            added = await client.post(base, headers=tokens["owner"], json=remote)
            assert added.status_code == 201, added.text
            assert added.json()["server"]["has_authorization"] is True
            for response in (added, await client.get(base, headers=tokens["owner"])):
                assert (
                    reference not in response.text and "https://" not in response.text
                )
            invalid = {**values, "expected_revision": 3, "command": "secret-command"}
            rejected = await client.post(base, headers=tokens["owner"], json=invalid)
            assert rejected.status_code == 422 and "secret-command" not in rejected.text
            disabled = await client.put(
                base + "/" + server_id,
                headers=tokens["owner"],
                json={**values, "expected_revision": 3, "enabled": False},
            )
            assert disabled.status_code == 200
            assert (await client.get(selected, headers=tokens["owner"])).json()[
                "configuration_status"
            ] == "unavailable"
            deleted = await client.delete(
                base + "/" + server_id, headers=tokens["owner"], params={"revision": 4}
            )
            assert deleted.status_code == 200 and deleted.json()["revision"] == 5
            assert (await client.get(selected, headers=tokens["owner"])).json()[
                "server_ids"
            ] == []

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_http_selected_business_mcp_reaches_native_sdk_and_public_history(
    platform, tmp_path, monkeypatch, streaming, enabled
):
    from app.harness import HarnessConfig
    from app.runtime.configured import ConfiguredNanobotRuntime
    from nanobot.providers import factory
    from nanobot.providers.base import (
        LLMProvider,
        LLMResponse,
        LLMUsage,
        ToolCallRequest,
    )

    providers = []

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.calls = 0
            self.closed = False

        def get_default_model(self):
            return "controlled-model"

        async def chat(self, **kwargs):
            self.calls += 1
            tools = [
                t["function"]["name"]
                for t in kwargs["tools"]
                if t["function"]["name"].startswith("mcp_")
            ]
            assert len(tools) == 1 and tools[0].endswith("_get_document")
            if self.calls == 1:
                return LLMResponse(
                    content=None,
                    tool_calls=[
                        ToolCallRequest(
                            id="lookup",
                            name=tools[0],
                            arguments={"document_id": "harness-overview"},
                        )
                    ],
                    finish_reason="tool_calls",
                    usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                )
            assert "knowledge://" in str(kwargs["messages"][-1]["content"])
            return LLMResponse(
                content="Verified citation: knowledge://"
                + tools[0][4:-13]
                + "/documents/harness-overview",
                usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
            )

        async def aclose(self):
            self.closed = True

    def make(settings):
        provider = Provider()
        provider.generation = settings.resolve_preset().to_generation_settings()
        providers.append(provider)
        return provider

    monkeypatch.setattr(factory, "make_provider", make)

    async def scenario():
        runtime = ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=enabled)
        )
        async with platform(runtime) as (client, tokens, _, _tenant, _users):
            _, agent, session = await create_graph(client, tokens["owner"])
            created = await client.post(
                "/api/v1/mcp/servers",
                headers=tokens["owner"],
                json={
                    "expected_revision": 0,
                    "name": "Published knowledge",
                    "transport": "knowledge",
                    "tools": ["get_document"],
                },
            )
            assert created.status_code == 201, created.text
            chosen = await client.put(
                "/api/v1/agents/" + agent["id"] + "/mcp",
                headers=tokens["owner"],
                json={
                    "expected_revision": 1,
                    "server_ids": [created.json()["server"]["id"]],
                },
            )
            assert chosen.status_code == 200, chosen.text
            route = "/api/v1/chat/stream" if streaming else "/api/v1/chat"
            payload = {
                "session_id": session["id"],
                "message": "Find published knowledge",
            }
            for role, status in (("viewer", 403), ("member", 404)):
                denied = await client.post(route, headers=tokens[role], json=payload)
                assert denied.status_code == status
            assert not providers
            response = await client.post(
                route,
                headers=tokens["owner"],
                json=payload,
            )
            assert response.status_code == 200, response.text
            assert "Verified citation: knowledge://" in response.text
            if streaming:
                assert (
                    "event: run.completed" in response.text
                    and "event: run.failed" not in response.text
                )
            history = await client.get(
                "/api/v1/sessions/" + session["id"] + "/messages",
                headers=tokens["owner"],
            )
            assert (
                history.status_code == 200
                and "Verified citation: knowledge://" in history.text
            )
            other = await client.get(
                "/api/v1/sessions/" + session["id"] + "/messages",
                headers=tokens["member"],
            )
            assert other.status_code == 404
            assert providers[-1].closed and providers[-1].calls == 2
            assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())


def test_crud_stream_history_and_cross_user_access(platform):
    async def scenario():
        async with platform() as (client, tokens, _factory, tenant, users):
            owner = tokens["owner"]
            model, agent, session = await create_graph(client, owner)
            session_id = session["id"]
            assert (
                await client.post(
                    "/api/v1/chat/stream",
                    headers=tokens["viewer"],
                    json={"session_id": session_id, "message": "hi"},
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/api/v1/sessions/{session_id}/messages", headers=tokens["member"]
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/chat/stream",
                    headers=tokens["member"],
                    json={"session_id": session_id, "message": "hi"},
                )
            ).status_code == 404
            response = await client.post(
                "/api/v1/chat/stream",
                headers=owner,
                json={"session_id": session_id, "message": "hello credential-known"},
            )
            assert response.status_code == 200 and "run.completed" in response.text
            history = (
                await client.get(
                    f"/api/v1/sessions/{session_id}/messages", headers=owner
                )
            ).json()
            assert [m["role"] for m in history] == ["user", "assistant"]
            assert history[0]["content"] == "hello [REDACTED]"
            assert (
                history[1]["content"] == "公开回答"
                and history[1]["status"] == "completed"
            )
            assert history[1]["total_tokens"] == 5
            admitted = main.app.state.runtime.requests[-1]
            assert admitted.user_id == users["owner"]
            assert admitted.session_id == session_id
            assert admitted.run_id == history[1]["run_id"]
            assert admitted.config.agent_id == agent["id"]
            assert admitted.config.tenant_id == tenant
            response = await client.post(
                "/api/v1/chat/stream",
                headers=owner,
                json={"session_id": session_id, "message": "fail"},
            )
            assert "run.failed" in response.text
            history = (
                await client.get(
                    f"/api/v1/sessions/{session_id}/messages", headers=owner
                )
            ).json()
            assert history[-1]["status"] == "failed"
            assert (
                await client.patch(
                    f"/api/v1/sessions/{session_id}",
                    headers=owner,
                    json={"starred": True, "status": "archived"},
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/chat",
                    headers=owner,
                    json={"session_id": session_id, "message": "archived"},
                )
            ).status_code == 409
            assert (
                await client.delete(f"/api/v1/agents/{agent['id']}", headers=owner)
            ).status_code == 409
            assert (
                await client.delete(f"/api/v1/sessions/{session_id}", headers=owner)
            ).status_code == 204
            assert (
                await client.delete(f"/api/v1/agents/{agent['id']}", headers=owner)
            ).status_code == 204
            assert (
                await client.delete(
                    f"/api/v1/model-configs/{model['id']}", headers=owner
                )
            ).status_code == 204

    asyncio.run(scenario())


def test_stream_close_and_restart_recovery_persist_terminal_states(platform):
    from app.api.contracts import ChatRequest
    from app.auth import Identity
    from app.services.chat import prepare_chat, recover_interrupted
    from fastapi import Request

    async def scenario():
        async with platform() as (client, tokens, factory, tenant, users):
            _, _, session = await create_graph(client, tokens["owner"])
            request = Request({"type": "http", "app": main.app})
            async with factory() as db:
                plan = await prepare_chat(
                    ChatRequest(message="cancel", session_id=session["id"]),
                    request,
                    Identity(users["owner"], tenant, "owner"),
                    db,
                )
            # A second request must see the committed active run even under REPEATABLE READ.
            response = await client.post(
                "/api/v1/chat/stream",
                headers=tokens["owner"],
                json={"session_id": session["id"], "message": "duplicate"},
            )
            assert response.status_code == 409
            # Socket may close before even pulling the response generator.
            await plan.close()
            async with factory() as db:
                rows = (
                    await db.scalars(
                        select(Message)
                        .where(Message.session_id == session["id"])
                        .order_by(Message.sequence)
                    )
                ).all()
                assert (
                    rows[-1].status == "cancelled"
                    and rows[-1].error_code == "client_disconnected"
                )
            async with factory() as db:
                plan = await prepare_chat(
                    ChatRequest(message="restart", session_id=session["id"]),
                    request,
                    Identity(users["owner"], tenant, "owner"),
                    db,
                )
            await recover_interrupted(factory, main.app.state.settings.data_dir)
            async with factory() as db:
                row = await db.scalar(
                    select(Message).where(
                        Message.run_id == plan.request.run_id,
                        Message.role == "assistant",
                    )
                )
                assert row.status == "streaming"
            plan.session_lock.close()  # Simulate the OS releasing ownership after a kill.
            await recover_interrupted(factory, main.app.state.settings.data_dir)
            async with factory() as db:
                row = await db.scalar(
                    select(Message).where(
                        Message.run_id == plan.request.run_id,
                        Message.role == "assistant",
                    )
                )
                assert row.status == "failed" and row.error_code == "server_shutdown"

    asyncio.run(scenario())


def test_real_sdk_http_provider_and_native_context_history(
    platform, tmp_path, monkeypatch
):
    """Real SDK/provider HTTP execution; the controlled endpoint replaces only the external model."""
    import json
    import socket

    import uvicorn
    from app.runtime.configured import ConfiguredNanobotRuntime
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse

    async def scenario():
        provider = FastAPI()
        requests = []

        @provider.get("/v1/models")
        async def available_models(request: Request):
            assert request.headers.get("Authorization") == "Bearer credential-known"
            return {"data": [{"id": "controlled-model", "internal": "must-not-escape"}]}

        @provider.post("/v1/chat/completions")
        async def complete(request: Request):
            assert request.headers.get("authorization") == "Bearer credential-known"
            payload = await request.json()
            requests.append(payload)
            user_text = str(
                next(
                    (
                        m["content"]
                        for m in reversed(payload["messages"])
                        if m["role"] == "user"
                    ),
                    "",
                )
            )
            call = None
            if (
                "浏览器权限拒绝" in user_text
                and payload["messages"][-1]["role"] != "tool"
            ):
                call = {
                    "id": "browser-tool-" + str(len(requests)),
                    "type": "function",
                    "function": {
                        "name": "read_session",
                        "arguments": json.dumps({"session_key": "other-user"}),
                    },
                }
            elif (
                "浏览器研究任务" in user_text
                and payload["messages"][-1]["role"] != "tool"
            ) or "浏览器循环任务" in user_text:
                name = next(
                    t["function"]["name"]
                    for t in payload["tools"]
                    if t["function"]["name"].endswith("_get_document")
                )
                call = {
                    "id": "browser-tool-" + str(len(requests)),
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps({"document_id": "harness-overview"}),
                    },
                }
            content = "你好 credential-known"
            if "自定义纪要验收" in user_text:
                assert "仅输出已确认的会议行动项" in str(payload["messages"])
                content = "自定义技能已执行"
            if (
                "浏览器研究任务" in user_text
                and payload["messages"][-1]["role"] == "tool"
            ):
                content = (
                    "研究引用："
                    + json.loads(payload["messages"][-1]["content"])["citation"]
                )
            if payload.get("stream"):

                async def chunks():
                    if "浏览器慢任务" in user_text:
                        await asyncio.sleep(60)
                    deltas = (
                        [{"tool_calls": [{"index": 0, **call}]}]
                        if call
                        else [
                            {"content": piece}
                            for piece in ("你好 ", "credential-", "known")
                        ]
                        if content.startswith("你好")
                        else [{"content": content}]
                    )
                    for delta in deltas:
                        yield (
                            "data: "
                            + json.dumps(
                                {
                                    "id": "controlled",
                                    "object": "chat.completion.chunk",
                                    "created": 1,
                                    "model": "controlled-model",
                                    "choices": [
                                        {
                                            "index": 0,
                                            "delta": delta,
                                            "finish_reason": None,
                                        }
                                    ],
                                }
                            )
                            + "\n\n"
                        )
                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "id": "controlled",
                                "object": "chat.completion.chunk",
                                "created": 1,
                                "model": "controlled-model",
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {},
                                        "finish_reason": "tool_calls"
                                        if call
                                        else "stop",
                                    }
                                ],
                                "usage": {
                                    "prompt_tokens": 10,
                                    "completion_tokens": 3,
                                    "total_tokens": 13,
                                },
                            }
                        )
                        + "\n\n"
                    )
                    yield "data: [DONE]\n\n"

                return StreamingResponse(chunks(), media_type="text/event-stream")
            return {
                "id": "controlled",
                "object": "chat.completion",
                "created": 1,
                "model": "controlled-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "你好 credential-known",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 3,
                    "total_tokens": 13,
                },
            }

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(provider, lifespan="off", log_level="error", ws="none")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            runtime = ConfiguredNanobotRuntime(tmp_path)
            async with platform(runtime) as (client, tokens, _factory, _tenant, _users):
                owner = tokens["owner"]
                _, _, session = await create_graph(
                    client,
                    owner,
                    {
                        **MODEL,
                        "provider": "OpenAI Compatible",
                        "credential_ref": None,
                        "api_key": "credential-known",
                        "base_url": f"http://127.0.0.1:{port}/v1",
                    },
                )
                # A page-supplied credential must not be resolved from or written into global env.
                os.environ["TEST_MODEL_API_KEY"] = "different-unused-env-value"
                response = await client.post(
                    "/api/v1/chat/stream",
                    headers=owner,
                    json={"session_id": session["id"], "message": "第一轮"},
                )
                assert (
                    response.status_code == 200
                    and "event: run.completed" in response.text
                ), response.text
                assert (
                    "credential-known" not in response.text
                    and "[REDACTED]" in response.text
                )
                response = await client.post(
                    "/api/v1/chat",
                    headers=owner,
                    json={"session_id": session["id"], "message": "第二轮"},
                )
                assert (
                    response.status_code == 200
                    and response.json()["content"] == "你好 [REDACTED]"
                ), response.text
                history = (
                    await client.get(
                        f"/api/v1/sessions/{session['id']}/messages", headers=owner
                    )
                ).json()
                assert len(history) == 4 and all(
                    row["status"] == "completed" for row in history
                )
                assert "credential-known" not in str(history)
                assert requests[0]["model"] == "controlled-model"
                assert requests[0]["temperature"] == 0.4
                assert "Answer concisely in Chinese." in str(requests[0]["messages"])
                assert "第一轮" in str(requests[-1]["messages"])
                assert "第二轮" in str(requests[-1]["messages"])
                assert not runtime._lock.locked()
                assert os.environ["TEST_MODEL_API_KEY"] == "different-unused-env-value"
                assert not list(tmp_path.rglob("config.json"))
                assert not list(tmp_path.rglob("config.json")), (
                    "SDK credentials must not be written to config files"
                )
                if os.environ.get("AGENTCORE_BROWSER_TEST") == "1":
                    from app.db.schema import Agent
                    from app.harness import HarnessConfig

                    runtime.harness = HarnessConfig(enabled=True)
                    monkeypatch.setitem(
                        main.app.state._state,
                        "settings",
                        main.app.state.settings.model_copy(
                            update={"harness": runtime.harness}
                        ),
                    )
                    async with _factory() as db:
                        row = await db.scalar(
                            select(Agent).where(Agent.id == session["agent_id"])
                        )
                        row.owner_user_id = None
                        await db.commit()
                    ui_socket = socket.socket()
                    ui_socket.bind(("127.0.0.1", 0))
                    ui_port = ui_socket.getsockname()[1]
                    ui_server = uvicorn.Server(
                        uvicorn.Config(
                            main.app, lifespan="off", log_level="error", ws="none"
                        )
                    )
                    ui_task = asyncio.create_task(ui_server.serve(sockets=[ui_socket]))
                    process = None
                    try:
                        async with asyncio.timeout(5):
                            while not ui_server.started:
                                await asyncio.sleep(0.01)
                        email = (
                            await client.get("/api/v1/users/me", headers=owner)
                        ).json()["email"]
                        root = Path(__file__).resolve().parents[2]
                        process = await asyncio.create_subprocess_exec(
                            "node",
                            str(root / "frontend/tests/platform-browser.mjs"),
                            f"http://127.0.0.1:{ui_port}",
                            email,
                            env={
                                **os.environ,
                                "AGENTCORE_BROWSER_PASSWORD": " Strong password 123! ",
                                "AGENTCORE_BROWSER_SCREENSHOT": str(
                                    root / ".local/phase2-task210-browser.png"
                                ),
                            },
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        stdout, stderr = await asyncio.wait_for(
                            process.communicate(), 45
                        )
                        assert process.returncode == 0, (stdout + stderr).decode()
                        history = (
                            await client.get(
                                f"/api/v1/sessions/{session['id']}/messages",
                                headers=owner,
                            )
                        ).json()
                        assert (
                            len(history) == 16 and history[-1]["status"] == "cancelled"
                        )
                        assert any(
                            row["error_code"] == row["stop_reason"] == "loop_detected"
                            for row in history
                        )
                        assert any(
                            row["content"] == "自定义技能已执行" for row in history
                        )
                    finally:
                        if process is not None and process.returncode is None:
                            process.kill()
                            await process.wait()
                        ui_server.should_exit = True
                        await asyncio.wait_for(ui_task, 5)
                        ui_socket.close()
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)
            sock.close()

    asyncio.run(scenario())


def test_harness_stop_codes_persist_sync_and_stream_with_partial_content(
    platform, mysql_name
):
    from app.harness.budget import BudgetLimitError

    class Stopped(Runtime):
        async def run(self, request):
            self.requests.append(request)
            raise BudgetLimitError(request.message)

        async def stream(self, request):
            self.requests.append(request)
            yield RunEvent("run.started", request.run_id, request.session_id)
            yield RunEvent(
                "text.delta",
                request.run_id,
                request.session_id,
                {"delta": "safe-partial"},
            )
            yield RunEvent(
                "run.failed",
                request.run_id,
                request.session_id,
                {"code": request.message, "message": "Execution stopped"},
            )

    async def scenario():
        runtime = Stopped()
        async with platform(runtime) as (client, tokens, factory, _tenant, _users):
            _, _, session = await create_graph(client, tokens["owner"])
            codes = [
                "budget_exceeded",
                "deadline_exceeded",
                "usage_unavailable",
                "queue_timeout",
                "cleanup_timeout",
                "worker_unavailable",
                "loop_detected",
                "command_not_available",
                "PRIVATE-UNTRUSTED-CODE",
            ]
            for streaming in (False, True):
                for code in codes:
                    response = await client.post(
                        "/api/v1/chat/stream" if streaming else "/api/v1/chat",
                        headers=tokens["owner"],
                        json={"session_id": session["id"], "message": code},
                    )
                    assert response.status_code == (200 if streaming else 502)
                    async with factory() as db:
                        row = await db.scalar(
                            select(Message).where(
                                Message.run_id == runtime.requests[-1].run_id,
                                Message.role == "assistant",
                            )
                        )
                        assert row.status == "failed" and row.finished_at is not None
                        assert row.error_code == (
                            code
                            if code != "PRIVATE-UNTRUSTED-CODE"
                            else "agent_execution_failed"
                        )
                        assert row.stop_reason == row.error_code
                        assert row.content == ("safe-partial" if streaming else "")
                        assert row.total_tokens is None

    asyncio.run(scenario())
    # A populated rollback must fail before touching constraints, versions or
    # persisted reasons; the empty roundtrip is covered by mysql_name above.
    legacy = create_database_engine(
        DatabaseSettings().model_copy(update={"database": mysql_name})
    )
    try:
        with legacy.begin() as connection:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.attributes["connection"] = connection
            before = connection.execute(
                text("SELECT error_code, COUNT(*) FROM messages GROUP BY error_code")
            ).all()
            # Verify both historical guards directly at the current head. A
            # multi-revision downgrade can commit an earlier MySQL DDL step.
            from alembic.migration import MigrationContext
            from alembic.operations import Operations
            from alembic.script import ScriptDirectory

            scripts = ScriptDirectory.from_config(config)
            for revision, message in (
                ("0004_harness_stop_reasons", "Harness stop records"),
                ("0005_loop_stop_reason", "Loop stop records"),
            ):
                with (
                    Operations.context(MigrationContext.configure(connection)),
                    pytest.raises(RuntimeError, match=message),
                ):
                    scripts.get_revision(revision).module.downgrade()
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == SCHEMA_REVISION
            )
            assert (
                connection.execute(
                    text(
                        "SELECT error_code, COUNT(*) FROM messages GROUP BY error_code"
                    )
                ).all()
                == before
            )
    finally:
        legacy.dispose()


@pytest.mark.parametrize("streaming", [False, True])
def test_private_context_continues_owned_public_history_without_shared_native_data(
    platform, monkeypatch, tmp_path, streaming
):
    from copy import deepcopy

    from app.db.schema import Agent, ModelConfig
    from app.harness import HarnessConfig
    from app.runtime import configured
    from nanobot.providers import factory
    from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage

    private = "A-PRIVATE-MEMORY-NOT-FOR-OTHER-USER"
    old_public = "OWNED-PUBLIC-LEGACY-CONVERSATION"
    raw = "UNOWNED-RAW-LEGACY-MEMORY"
    providers = []

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.inputs = []

        def get_default_model(self):
            return "controlled-model"

        async def chat(self, **kwargs):
            self.inputs.append(deepcopy(kwargs["messages"]))
            return LLMResponse(
                content="safe-answer",
                usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
            )

    def make(settings):
        provider = Provider()
        providers.append(provider)
        return provider

    monkeypatch.setattr(factory, "make_provider", make)
    original = configured.build_bot
    a_workspace = [None]

    def build(*args, **kwargs):
        bot = original(*args, **kwargs)
        if a_workspace[0] is None:
            a_workspace[0] = bot.runtime.workspace
            bot.memory.write(private)
        return bot

    monkeypatch.setattr(configured, "build_bot", build)

    async def scenario():
        async with platform() as (client, tokens, db_factory, tenant, _users):
            model, agent, a_session = await create_graph(client, tokens["owner"])
            # Represent an existing tenant-shared Agent/model, not a new public
            # API granting users permission to publish another user's secret.
            async with db_factory() as db:
                (await db.get(Agent, agent["id"])).owner_user_id = None
                (await db.get(ModelConfig, model["id"])).owner_user_id = None
                await db.commit()
            seeded = await client.post(
                "/api/v1/chat",
                headers=tokens["owner"],
                json={"session_id": a_session["id"], "message": old_public},
            )
            assert seeded.status_code == 200
            legacy = (
                tmp_path
                / "runtimes"
                / tenant
                / agent["id"]
                / "workspace/memory/MEMORY.md"
            )
            legacy.parent.mkdir(parents=True)
            legacy.write_text(raw)
            before = legacy.read_bytes(), legacy.stat().st_mtime_ns
            runtime = configured.ConfiguredNanobotRuntime(
                tmp_path, harness=HarnessConfig(enabled=True)
            )
            monkeypatch.setitem(main.app.state._state, "runtime", runtime)
            a = await client.post(
                "/api/v1/chat",
                headers=tokens["owner"],
                json={"session_id": a_session["id"], "message": "continue"},
            )
            assert a.status_code == 200
            assert old_public in str(providers[-1].inputs) and private in str(
                providers[-1].inputs
            )
            b_session = await client.post(
                "/api/v1/sessions",
                headers=tokens["member"],
                json={"agent_id": agent["id"]},
            )
            assert b_session.status_code == 201
            b_id = b_session.json()["id"]
            b = await client.post(
                "/api/v1/chat/stream" if streaming else "/api/v1/chat",
                headers=tokens["member"],
                json={"session_id": b_id, "message": "independent"},
            )
            assert b.status_code == 200
            if streaming:
                assert "event: run.completed" in b.text
            assert private not in str(providers[-1].inputs) and old_public not in str(
                providers[-1].inputs
            )
            assert raw not in str([provider.inputs for provider in providers])
            denied = await client.get(
                f"/api/v1/sessions/{a_session['id']}/messages", headers=tokens["member"]
            )
            assert denied.status_code == 404
            own = await client.get(
                f"/api/v1/sessions/{b_id}/messages", headers=tokens["member"]
            )
            assert (
                own.status_code == 200
                and private not in own.text
                and old_public not in own.text
            )
            assert (legacy.read_bytes(), legacy.stat().st_mtime_ns) == before
            assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())
