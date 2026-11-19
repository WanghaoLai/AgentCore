"""Personal credentials and configuration ownership in a real, disposable MySQL database."""

import asyncio
import os

import httpx
import pytest
import test_platform_mysql as platform_tests
from app import main
from app.db.schema import ModelConfig, ModelCredential
from app.services import model_providers
from sqlalchemy import func, select

mysql_name = platform_tests.mysql_name
platform_setup = platform_tests.platform


pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
    reason="Requires disposable MySQL databases",
)

BODY = {
    "name": "私人模型",
    "provider": "custom",
    "model": "model-a",
    "base_url": "https://example.test/v1",
    "api_key": "private-key-abcdef",
    "temperature": 0,
    "max_tokens": 256,
    "is_enabled": True,
}


def test_private_model_encryption_rotation_clear_and_ownership(platform_setup):
    async def scenario():
        async with platform_setup() as (client, tokens, factory, _tenant, users):
            member, owner = tokens["member"], tokens["owner"]
            response = await client.post(
                "/api/v1/model-configs", headers=member, json=BODY
            )
            assert response.status_code == 201, response.text
            saved = response.json()
            model_id = saved["id"]
            assert saved["has_api_key"] and saved["key_hint"].endswith("cdef")
            assert (
                "private-key-abcdef" not in response.text
                and "ciphertext" not in response.text
                and "api_key" not in saved
            )
            assert saved["owner_user_id"] == users["member"]
            assert all(
                row["id"] != model_id
                for row in (
                    await client.get("/api/v1/model-configs", headers=owner)
                ).json()
            )
            for method, path, body in (
                ("PATCH", f"/model-configs/{model_id}", BODY),
                (
                    "POST",
                    f"/model-configs/{model_id}/discover",
                    {**BODY, "api_key": ""},
                ),
                ("POST", f"/model-configs/{model_id}/test", BODY),
                ("DELETE", f"/model-configs/{model_id}", None),
            ):
                assert (
                    await client.request(
                        method, "/api/v1" + path, headers=owner, json=body
                    )
                ).status_code == 404
            async with factory() as db:
                row = await db.get(ModelConfig, model_id)
                credential = await db.get(ModelCredential, row.credential_id)
                assert BODY["api_key"] not in credential.ciphertext
                assert (
                    main.app.state.credential_vault.decrypt(
                        credential.ciphertext,
                        tenant=credential.tenant_id,
                        owner=credential.owner_user_id,
                        credential=credential.id,
                    )
                    == BODY["api_key"]
                )
            public = {**BODY, "api_key": "", "temperature": 0.2}
            assert (
                await client.patch(
                    f"/api/v1/model-configs/{model_id}", headers=member, json=public
                )
            ).status_code == 200
            assert (
                await client.patch(
                    f"/api/v1/model-configs/{model_id}",
                    headers=member,
                    json={**public, "base_url": "https://other.example.test/v1"},
                )
            ).status_code == 409
            response = await client.post(
                "/api/v1/agents",
                headers=member,
                json={"name": "私人助手", "model_config_id": model_id},
            )
            assert response.status_code == 201, response.text
            agent_id = response.json()["id"]
            assert all(
                row["id"] != agent_id
                for row in (await client.get("/api/v1/agents", headers=owner)).json()
            )
            assert (
                await client.post(
                    "/api/v1/sessions", headers=owner, json={"agent_id": agent_id}
                )
            ).status_code == 404
            assert (
                await client.delete(f"/api/v1/model-configs/{model_id}", headers=member)
            ).status_code == 409
            response = await client.patch(
                f"/api/v1/model-configs/{model_id}",
                headers=member,
                json={**public, "api_key": "replacement-private-key-1234"},
            )
            assert response.status_code == 200 and response.json()["key_hint"].endswith(
                "1234"
            )
            response = await client.patch(
                f"/api/v1/model-configs/{model_id}",
                headers=member,
                json={**public, "clear_api_key": True},
            )
            assert (
                response.status_code == 200
                and not response.json()["has_api_key"]
                and not response.json()["is_enabled"]
            )
            async with factory() as db:
                assert (
                    await db.scalar(
                        select(func.count())
                        .select_from(ModelCredential)
                        .where(ModelCredential.owner_user_id == users["member"])
                    )
                    == 0
                )
            assert (
                await client.post(
                    "/api/v1/sessions", headers=member, json={"agent_id": agent_id}
                )
            ).status_code == 409

    asyncio.run(scenario())


def test_discovery_uses_saved_key_without_revealing_it_and_viewer_cannot_write(
    platform_setup, monkeypatch
):
    async def scenario():
        async with platform_setup() as (client, tokens, _factory, _tenant, _users):
            assert (
                await client.get("/api/v1/model-providers", headers=tokens["member"])
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/model-configs", headers=tokens["viewer"], json=BODY
                )
            ).status_code == 403
            response = await client.post(
                "/api/v1/model-configs", headers=tokens["member"], json=BODY
            )
            saved = response.json()
            model_id = saved["id"]
            calls = []

            async def destination(_):
                pass

            monkeypatch.setattr(model_providers, "validate_destination", destination)

            async def handler(request):
                calls.append(request)
                return httpx.Response(200, json={"data": [{"id": "model-a"}]})

            original = httpx.AsyncClient
            monkeypatch.setattr(
                model_providers.httpx,
                "AsyncClient",
                lambda **kwargs: original(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            )
            response = await client.post(
                f"/api/v1/model-configs/{model_id}/discover",
                headers=tokens["member"],
                json={**BODY, "api_key": ""},
            )
            assert response.status_code == 200, response.text
            assert calls[0].headers["Authorization"] == "Bearer " + BODY["api_key"]
            assert BODY["api_key"] not in response.text
            assert response.json()["models"][0]["id"] == "model-a"
            assert (
                await client.post(
                    f"/api/v1/model-configs/{model_id}/discover",
                    headers=tokens["member"],
                    json={
                        **BODY,
                        "api_key": "",
                        "base_url": "https://other.example.test/v1",
                    },
                )
            ).status_code == 409

    asyncio.run(scenario())
