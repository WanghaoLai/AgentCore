"""Provider metadata comes from the inspected SDK; remote probing stays behind AgentCore auth."""

import asyncio
import ipaddress
import json
import socket
from dataclasses import replace
from functools import partial
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import HTTPException
from pydantic import SecretStr

from app.runtime.types import RuntimeConfig

PROVIDERS = (
    "openai",
    "anthropic",
    "deepseek",
    "dashscope",
    "openrouter",
    "ollama",
    "custom",
)


def catalog():
    from nanobot.providers.registry import find_by_name

    result = []
    for name in PROVIDERS:
        spec = find_by_name(name)
        base = spec.default_api_base or {
            "openai": "https://api.openai.com/v1",
            "anthropic": "https://api.anthropic.com",
        }.get(name, "")
        endpoints = [{"label": "默认服务地址", "url": base}] if base else []
        if name == "dashscope":
            endpoints[0]["label"] = "中国大陆（北京）"
            endpoints.append(
                {
                    "label": "国际（新加坡）",
                    "url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                }
            )
        result.append(
            {
                "id": name,
                "label": {
                    "dashscope": "Qwen / 百炼",
                    "custom": "OpenAI Compatible",
                }.get(name, spec.label),
                "default_base_url": base,
                "requires_api_key": name != "ollama",
                "endpoints": endpoints,
            }
        )
    return result


def base_url(provider, value):
    base = (
        value
        or next(row["default_base_url"] for row in catalog() if row["id"] == provider)
    ).rstrip("/")
    parts = urlsplit(base)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise HTTPException(422, "Invalid model base URL")
    return base


async def validate_destination(base):
    """Allow local models in this trusted local edition; reject metadata/link-local targets."""
    parts = urlsplit(base)
    try:
        with anyio.fail_after(5):
            addresses = await anyio.to_thread.run_sync(
                lambda: socket.getaddrinfo(
                    parts.hostname,
                    parts.port or (443 if parts.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                ),
                abandon_on_cancel=True,
            )
        for entry in addresses:
            address = ipaddress.ip_address(entry[4][0].split("%")[0])
            if getattr(address, "ipv4_mapped", None):
                address = address.ipv4_mapped
            if (
                address.is_link_local
                or address.is_multicast
                or address.is_unspecified
                or str(address) == "100.100.100.200"
            ):
                raise HTTPException(422, "Model endpoint is not allowed")
    except (OSError, TimeoutError, ValueError):
        raise HTTPException(422, "Model endpoint cannot be resolved") from None


def probe_error(status=None):
    code = (
        "credential_rejected"
        if status in {401, 403}
        else "model_not_found"
        if status == 404
        else "provider_rate_limited"
        if status == 429
        else "provider_unavailable"
    )
    return HTTPException(422, {"code": code})


async def discover(config: RuntimeConfig):
    from app.runtime.configured import resolved_key

    try:
        key = resolved_key(config)
    except ValueError:
        raise HTTPException(422, {"code": "api_key_required"}) from None
    base = base_url(config.provider, config.base_url)
    await validate_destination(base)
    anthropic = config.provider == "anthropic"
    url = base + ("/models" if not anthropic or base.endswith("/v1") else "/v1/models")
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    if not anthropic:
        # Reuse the checkout's transport-independent model-list implementation.
        # Inject our bounded async transport and never give the helper a real key to expand.
        from nanobot.webui.settings_models import provider_models_payload

        from app.runtime.configured import sdk_config

        settings = sdk_config(
            replace(
                config,
                api_key=SecretStr("agentcore-discovery-placeholder"),
                credential_ref=None,
            )
        )
        async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False
        ) as client:

            async def fetch(target):
                if target != url:
                    raise probe_error()
                try:
                    async with client.stream(
                        "GET", target, headers=headers
                    ) as response:
                        if response.status_code != 200:
                            raise probe_error(response.status_code)
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > 2_000_000:
                                raise probe_error()
                    return httpx.Response(
                        200, content=bytes(body), request=httpx.Request("GET", target)
                    )
                except httpx.HTTPError:
                    raise probe_error() from None

            def http_get(target, **_kwargs):
                return anyio.from_thread.run(fetch, target)

            result = await anyio.to_thread.run_sync(
                partial(
                    provider_models_payload,
                    settings,
                    {"provider": [config.provider]},
                    http_get=http_get,
                )
            )
        if result.get("status") != "available":
            raise probe_error()
        rows = result.get("models", [])
        models = []
        for row in rows[:1000]:
            model_id = row.get("id") if isinstance(row, dict) else None
            if (
                isinstance(model_id, str)
                and 1 <= len(model_id) <= 255
                and not (key and key in model_id)
            ):
                models.append({"id": model_id, "label": model_id})
        return {
            "models": models,
            "truncated": len(rows) > 1000,
            "message": "模型列表仅供选择，实际能力请测试连接；也可手动输入模型 ID。",
        }
    models = {}
    params = {"limit": 100}
    more = False
    try:
        async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False
        ) as client:
            # Follow only provider cursor parameters, never arbitrary next URLs from remote JSON.
            for _ in range(5):
                async with client.stream(
                    "GET", url, headers=headers, params=params
                ) as response:
                    if response.status_code != 200:
                        raise probe_error(response.status_code)
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 2_000_000:
                            raise probe_error()
                payload = json.loads(data)
                rows = payload.get("data", []) if isinstance(payload, dict) else []
                if not isinstance(rows, list):
                    raise probe_error()
                for row in rows[:1000]:
                    if not isinstance(row, dict):
                        continue
                    model_id = row.get("id")
                    if (
                        not isinstance(model_id, str)
                        or not 1 <= len(model_id) <= 255
                        or key
                        and key in model_id
                    ):
                        continue
                    # Advisory list; being listed does not prove chat/tool compatibility.
                    models[model_id] = {"id": model_id, "label": model_id}
                more = bool(payload.get("has_more"))
                if (
                    not anthropic
                    or not payload.get("has_more")
                    or not isinstance(payload.get("last_id"), str)
                ):
                    break
                params = {"after_id": payload["last_id"]}
    except (httpx.HTTPError, ValueError, TimeoutError):
        raise probe_error() from None
    return {
        "models": list(models.values()),
        "truncated": more or len(models) >= 1000,
        "message": "模型列表仅供选择，实际调用能力请测试连接；也可手动输入模型 ID。",
    }


async def test_connection(config: RuntimeConfig):
    from nanobot.providers.factory import make_provider

    from app.runtime.configured import sdk_config

    await validate_destination(base_url(config.provider, config.base_url))
    try:
        provider = make_provider(sdk_config(replace(config, max_tokens=32)))
    except Exception:  # noqa: BLE001 - Provider setup failures may contain credential values.
        raise probe_error() from None
    try:
        async with asyncio.timeout(20):
            result = await provider.chat(
                messages=[{"role": "user", "content": "Reply with OK."}],
                model=config.model,
                max_tokens=32,
                temperature=config.temperature,
            )
        if result.finish_reason in {"error", "cancelled"}:
            raise probe_error(result.error_status_code)
        return {"ok": True, "message": "模型请求成功。实际生成可能产生少量费用。"}
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - Never expose raw provider errors.
        raise probe_error() from None
    finally:
        with anyio.CancelScope(shield=True):
            await provider.aclose()
