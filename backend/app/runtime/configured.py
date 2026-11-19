"""Project-owned configuration, native SDK execution and native session persistence."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import anyio

from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.privacy import credential_values
from app.runtime.types import RunEvent, RuntimeConfig


def safe_config(config: RuntimeConfig) -> dict:
    key = ""
    if config.credential_ref:
        if not config.credential_ref.startswith("env:"):
            raise ValueError("Only environment credential references are supported")
        name = config.credential_ref.removeprefix("env:")
        if not os.environ.get(name):
            raise ValueError("Model credential is not configured")
        key = "${" + name + "}"
    elif config.provider != "ollama":
        raise ValueError("Model credential reference is required")
    return {
        "agents": {
            "defaults": {
                "model": config.model,
                "provider": config.provider,
                "temperature": config.temperature,
                "max_tokens": config.max_tokens,
                "max_tool_iterations": 20,
            }
        },
        "providers": {config.provider: {"api_key": key, "api_base": config.base_url}},
        "tools": {
            "restrict_to_workspace": True,
            "exec": {"enable": False},
            "cli_apps": {"enable": False},
            "my": {"enable": False},
            "file": {"enable": False},
            "web": {"enable": False},
            "image_generation": {"enabled": False},
            "mcp_servers": {},
        },
        "channels": {"show_reasoning": False},
    }


class ConfiguredNanobotRuntime:
    """One worker, one admitted native run. No unbounded bot cache or global config inheritance."""

    def __init__(self, data_dir: Path, secrets=frozenset()):
        from loguru import logger

        # Upstream logs full prompts/replies. Keep those out of platform console logs.
        logger.disable("nanobot")
        self.data_dir = data_dir
        self.secrets = frozenset(secrets)
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def adapter(self, run):
        from nanobot import Nanobot

        if run.config is None:
            raise ValueError("Agent configuration is required")
        config = run.config
        async with self._lock:
            # These identifiers are server-selected database UUIDs, not file paths from clients.
            instance = self.data_dir / "runtimes" / config.tenant_id / config.agent_id
            workspace = instance / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            path = instance / "config.json"
            path.write_text(json.dumps(safe_config(config)), encoding="utf-8")
            path.chmod(0o600)
            # SOUL.md is the SDK's supported system-prompt bootstrap file.
            # Do not invent a system_prompt keyword or mutate SDK private fields.
            (workspace / "SOUL.md").write_text(config.system_prompt, encoding="utf-8")
            bot = Nanobot.from_config(config_path=path, workspace=workspace)
            try:
                key = (
                    os.environ.get(config.credential_ref.removeprefix("env:"), "")
                    if config.credential_ref
                    else ""
                )
                yield NanobotRuntimeAdapter(
                    bot,
                    secrets=self.secrets
                    | credential_values(dict(os.environ))
                    | ({key} if key else set()),
                )
            finally:
                with anyio.CancelScope(shield=True):
                    await bot.aclose()

    async def run(self, request):
        async with self.adapter(request) as adapter:
            return await adapter.run(request)

    async def stream(self, request):
        yield RunEvent("run.started", request.run_id, request.session_id)
        terminal = RunEvent.failed(request)
        try:
            async with self.adapter(request) as adapter:
                source = adapter.stream(request)
                try:
                    async for event in source:
                        if event.type in {"run.completed", "run.failed"}:
                            terminal = event
                        elif event.type != "run.started":
                            yield event
                finally:
                    with anyio.CancelScope(shield=True):
                        await source.aclose()
        except Exception:  # noqa: BLE001 - SDK setup exceptions must not leak credentials.
            terminal = RunEvent.failed(request)
        yield terminal
