import asyncio
import json

import httpx
import pytest
from app.runtime.types import RuntimeConfig
from app.services import model_providers
from app.services.credentials import CredentialVault
from app.settings import Settings
from fastapi import HTTPException
from pydantic import SecretStr


def test_vault_encrypts_and_authenticates_owner_identity(tmp_path):
    settings = Settings(data_dir=tmp_path, credential_encryption_key="")
    vault = CredentialVault(settings)
    context = {"tenant": "tenant", "owner": "user", "credential": "id"}
    key = "private-key-123456"
    first = vault.encrypt(key, **context)
    assert key not in first
    assert first != vault.encrypt(key, **context)
    assert CredentialVault(settings).decrypt(first, **context) == key
    assert (tmp_path / "credential.key").stat().st_mode & 0o777 == 0o600
    for changed in (
        {**context, "owner": "other"},
        {**context, "tenant": "other"},
        {**context, "credential": "other"},
    ):
        with pytest.raises(RuntimeError, match="cannot be decrypted"):
            vault.decrypt(first, **changed)
    with pytest.raises(RuntimeError):
        vault.decrypt(first[:-8] + "wrongbad", **context)
    assert key not in repr(
        RuntimeConfig("tenant", "agent", "custom", "model", api_key=SecretStr(key))
    )


@pytest.mark.parametrize("encoded", ["bad!", "c2hvcnQ=", ""])
def test_invalid_encryption_setting_fails_without_exposing_value(tmp_path, encoded):
    if not encoded:
        (tmp_path / "credential.key").write_text("")
    with pytest.raises(RuntimeError, match="Invalid credential encryption key"):
        CredentialVault(Settings(data_dir=tmp_path, credential_encryption_key=encoded))


@pytest.mark.parametrize(
    "provider,path",
    [("custom", "/v1/models"), ("anthropic", "/v1/models"), ("ollama", "/v1/models")],
)
def test_model_discovery_uses_actual_sdk_parser_and_filters_fields(
    monkeypatch, provider, path
):
    async def scenario():
        requests = []

        async def destination(_):
            pass

        monkeypatch.setattr(model_providers, "validate_destination", destination)

        async def handler(request):
            requests.append(request)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "model-a",
                            "display_name": "metadata-private-secret",
                            "secret": "raw",
                        },
                        {"id": "private-key-123456"},
                    ]
                },
            )

        client_class = httpx.AsyncClient
        monkeypatch.setattr(
            model_providers.httpx,
            "AsyncClient",
            lambda **kwargs: client_class(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        )
        base = (
            "https://example.test"
            if provider == "anthropic"
            else "https://example.test/v1"
        )
        result = await model_providers.discover(
            RuntimeConfig(
                "tenant",
                "agent",
                provider,
                "",
                base,
                api_key=SecretStr("private-key-123456"),
            )
        )
        assert requests[0].url.path == path
        assert requests[0].headers["Authorization"] == "Bearer private-key-123456"
        assert result["models"] == [{"id": "model-a", "label": "model-a"}]
        assert "private-key" not in json.dumps(
            result
        ) and "metadata-private-secret" not in json.dumps(result)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "credential_rejected"),
        (403, "credential_rejected"),
        (404, "model_not_found"),
        (429, "provider_rate_limited"),
        (302, "provider_unavailable"),
        (500, "provider_unavailable"),
    ],
)
def test_provider_error_bodies_are_never_returned(monkeypatch, status, code):
    async def scenario():
        async def destination(_):
            pass

        monkeypatch.setattr(model_providers, "validate_destination", destination)
        original = httpx.AsyncClient
        monkeypatch.setattr(
            model_providers.httpx,
            "AsyncClient",
            lambda **kwargs: original(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        status, text="private-api-key traceback"
                    )
                ),
                **kwargs,
            ),
        )
        with pytest.raises(HTTPException) as caught:
            await model_providers.discover(
                RuntimeConfig(
                    "t",
                    "a",
                    "custom",
                    "",
                    "https://example.test/v1",
                    api_key=SecretStr("key"),
                )
            )
        assert caught.value.detail == {"code": code}
        assert "private-api-key" not in str(caught.value)

    asyncio.run(scenario())


def test_model_endpoint_blocks_link_local_metadata(monkeypatch):
    async def scenario():
        monkeypatch.setattr(
            model_providers.socket,
            "getaddrinfo",
            lambda *_args, **_kwargs: [
                (None, None, None, None, ("169.254.169.254", 80))
            ],
        )
        with pytest.raises(HTTPException, match="not allowed"):
            await model_providers.validate_destination("http://example.test/v1")

    asyncio.run(scenario())
