"""Project-owned configuration, native SDK execution and native session persistence."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import anyio

from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.privacy import credential_values
from app.runtime.types import RunEvent, RuntimeConfig


def resolved_key(config: RuntimeConfig) -> str:
    if config.api_key is not None:
        key = config.api_key.get_secret_value().strip()
        if key:
            return key
    if config.credential_ref:
        if not config.credential_ref.startswith("env:"):
            raise ValueError("Only environment credential references are supported")
        key = os.environ.get(config.credential_ref.removeprefix("env:"), "")
        if key:
            return key
    if config.provider != "ollama":
        raise ValueError("Model credential is not configured")
    return ""


def _sdk_config_data(config: RuntimeConfig) -> dict:
    # This dictionary is private, in-memory SDK input. Never serialize or return it.
    key = resolved_key(config)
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


def sdk_config(config: RuntimeConfig, *, workspace=None, source=None):
    from loguru import logger
    from nanobot.config.schema import Config

    logger.disable("nanobot")
    result = Config.model_validate(_sdk_config_data(config))
    if workspace is not None:
        result.agents.defaults.workspace = str(workspace)
    if source is not None:
        # Bind native storage paths without writing a configuration file.
        result.bind_source_path(source)
    return result


def build_bot(config, workspace, source, *, trace=None):
    from nanobot import Nanobot
    from nanobot.agent.hooks import create_file_edit_activity_hook
    from nanobot.agent.loop import AgentLoop
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.goal.assembly import install_goal
    from nanobot.providers.factory import make_provider

    settings = sdk_config(config, workspace=workspace, source=source)
    provider = make_provider(settings)
    # OpenAI-compatible providers already use native Langfuse instrumentation.
    # The current Anthropic provider doesn't; use its payload-free native observer.
    if trace is not None and trace.span is not None and config.provider == "anthropic":
        provider.set_llm_call_observer(trace.generation)
    # Same native assembly as Nanobot.from_config; file/image/MCP are disabled above.
    loop = AgentLoop.from_config(
        settings,
        hook_factories=[create_file_edit_activity_hook],
        tool_registry=ToolRegistry(),
        builtin_assembly=install_goal,
        provider=provider,
    )
    return Nanobot(loop, config=settings)


class ConfiguredNanobotRuntime:
    """One worker, one admitted native run. No unbounded bot cache or global config inheritance."""

    def __init__(self, data_dir: Path, secrets=frozenset(), *, observability=None):
        from loguru import logger

        # Upstream logs full prompts/replies. Keep those out of platform console logs.
        logger.disable("nanobot")
        self.data_dir = data_dir
        self.secrets = frozenset(secrets)
        self._lock = asyncio.Lock()
        self.observability = observability

    @asynccontextmanager
    async def adapter(self, run, trace=None):
        if run.config is None:
            raise ValueError("Agent configuration is required")
        config = run.config
        async with self._lock:
            # These identifiers are server-selected database UUIDs, not file paths from clients.
            instance = self.data_dir / "runtimes" / config.tenant_id / config.agent_id
            workspace = instance / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            path = instance / "config.json"
            # Retire old generated files; only public model parameters can be present there.
            # SDK storage still uses the same bound path and workspace namespace.
            path.unlink(missing_ok=True)
            (workspace / "SOUL.md").write_text(config.system_prompt, encoding="utf-8")
            bot = build_bot(
                config, workspace, path, **({"trace": trace} if trace else {})
            )
            try:
                key = resolved_key(config)
                yield NanobotRuntimeAdapter(
                    bot,
                    secrets=self.secrets
                    | credential_values(dict(os.environ))
                    | ({key} if key else set()),
                    trace=trace,
                )
            finally:
                with anyio.CancelScope(shield=True):
                    await bot.aclose()

    async def run(self, request):
        trace = self.observability.start(request) if self.observability else None
        status, usage = "cancelled", None
        try:
            async with self.adapter(request, trace) as adapter:
                result = await adapter.run(request)
            status, usage = "completed", result.usage
            result.run_id = request.run_id
            result.trace_id = trace.trace_id if trace else None
            return result
        except Exception:
            status = "failed"
            raise
        finally:
            if trace:
                trace.finish(status, usage)

    async def stream(self, request):
        trace = self.observability.start(request) if self.observability else None
        status, usage = "cancelled", None
        terminal = RunEvent.failed(request)
        try:
            yield RunEvent(
                "run.started",
                request.run_id,
                request.session_id,
                {"trace_id": trace.trace_id} if trace and trace.trace_id else {},
            )
            async with self.adapter(request, trace) as adapter:
                source = adapter.stream(request)
                try:
                    async for event in source:
                        if event.type in {"run.completed", "run.failed"}:
                            terminal = event
                            status = (
                                "completed"
                                if event.type == "run.completed"
                                else "failed"
                            )
                            usage = event.data.get("usage")
                        elif event.type != "run.started":
                            yield event
                finally:
                    with anyio.CancelScope(shield=True):
                        await source.aclose()
        except Exception:  # noqa: BLE001 - SDK setup exceptions must not leak credentials.
            status = "failed"
            terminal = RunEvent.failed(request)
        finally:
            if trace:
                trace.finish(status, usage)
        yield terminal
