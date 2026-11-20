"""Managed MCP configuration and real native stdio execution; no paid models."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from app.harness import HarnessConfig, RunContext, RunController
from app.harness.governance import GovernanceUnavailable, ToolGovernance
from app.harness.managers import MCPConfigError, MCPManager, MCPServerSpec
from app.runtime import configured
from app.runtime.types import RunRequest, RuntimeConfig
from loguru import logger
from mcp.types import Tool as Definition
from mcp.types import ToolAnnotations
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.mcp import MCPProvider, MCPToolWrapper
from nanobot.agent.tools.registry import ToolExecutionAborted
from nanobot.config.network import NetworkConfig
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from pydantic import SecretStr, ValidationError

logger.disable("nanobot")
PRIVATE = "PRIVATE-MCP-TOKEN-ARGUMENT-ERROR"


def spec(**options):
    return MCPServerSpec(
        name="knowledge",
        transport="knowledge",
        tools=["search", "get_document"],
        resources=["knowledge://catalog"],
        prompts=["research"],
        **options,
    )


def setup_selection(directory, *, tenant="tenant", agent="agent", registration=None):
    manager = MCPManager(directory)
    revision, server = manager.save(tenant, 0, registration or spec())
    manager.select(tenant, agent, revision, (server.id,))
    return manager, server, manager.snapshot(tenant, agent)


@asynccontextmanager
async def connection(snapshot, **policy):
    incoming = RunRequest("controlled", "session")
    run = RunController(
        RunContext.from_request(incoming, HarnessConfig(enabled=True, **policy))
    )
    run.queue()
    run.start()
    configs, secrets = snapshot.native_configs()
    with (
        run.activate(),
        request_context(
            RequestContext(
                channel="cli", chat_id="direct", session_key="agentcore:session"
            )
        ),
    ):
        governance = ToolGovernance(run, mcp_grants=snapshot.grants)
        registry = governance.registry()
        provider = MCPProvider(
            configs, registry, server_loader=lambda: (configs, NetworkConfig())
        )
        governance.bind_mcp(provider, registry, secrets)
        try:
            await run.resources.execute(governance.prepare_mcp)
            yield run, registry, provider, governance
        finally:
            run.begin_cleanup()
            await run.resources.cleanup(provider.aclose)
            run.finish()


@pytest.mark.parametrize(
    "invalid",
    [
        {"transport": "stdio", "command": "sh"},
        {"transport": "https", "url": "http://127.0.0.1/mcp"},
        {"transport": "https", "url": "https://user:secret@example.test/mcp"},
        {"transport": "https", "url": "https://@example.test/mcp"},
        {"transport": "https", "url": "https://example.test:0/mcp"},
        {"transport": "https", "url": "https://example.test:65536/mcp"},
        {"transport": "https", "url": "https://example.test/mcp?key=secret"},
        {"tools": ["*"]},
        {"timeout_s": True},
        {"resources": [""]},
    ],
)
def test_registration_contract_has_no_arbitrary_process_or_implicit_all(invalid):
    values = {"name": "source", "transport": "knowledge", "tools": ["search"]}
    values.update(invalid)
    with pytest.raises(ValidationError):
        MCPServerSpec(**values)


def test_tenant_revisions_snapshot_freeze_and_deletion_cleanup(tmp_path):
    manager, server, snapshot = setup_selection(tmp_path)
    assert snapshot.grants == frozenset(
        [
            ("tool", server.id, "search"),
            ("tool", server.id, "get_document"),
            ("resource", server.id, "knowledge://catalog"),
            ("prompt", server.id, "research"),
        ]
    )
    assert not manager.read("other-tenant").servers
    assert not manager.snapshot("tenant", "other-agent").servers
    with pytest.raises(MCPConfigError) as conflict:
        manager.select("tenant", "agent", 0, ())
    assert conflict.value.code == "revision_conflict"
    revision, _ = manager.save("tenant", 2, spec(enabled=False), server.id)
    assert snapshot.servers[0].enabled
    with pytest.raises(MCPConfigError):
        manager.snapshot("tenant", "agent")
    manager.delete("tenant", revision, server.id)
    assert manager.snapshot("tenant", "agent").servers == ()
    assert manager._path("tenant").stat().st_mode & 0o777 == 0o600


def test_concurrent_revision_updates_cannot_overwrite_and_atomic_failure_preserves_file(
    tmp_path, monkeypatch
):
    manager, _, _ = setup_selection(tmp_path)

    def save(_):
        try:
            return manager.save("tenant", 2, spec())[0]
        except MCPConfigError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(save, range(2)))
    assert results.count(3) == results.count("revision_conflict") == 1
    before = manager._path("tenant").read_bytes()

    def broken(*args):
        raise OSError(PRIVATE)

    monkeypatch.setattr("app.harness.managers.os.replace", broken)
    with pytest.raises(OSError):
        manager.save("tenant", 3, spec())
    assert manager._path("tenant").read_bytes() == before
    assert not list(manager._path("tenant").parent.glob("*.tmp"))


@pytest.mark.parametrize("entry", ["registry", "file"])
def test_invalid_registry_symlinks_are_rejected(tmp_path, entry):
    manager, _, _ = setup_selection(tmp_path)
    path = (
        manager._path("tenant") if entry == "file" else manager._path("tenant").parent
    )
    target = tmp_path / "other"
    if entry == "file":
        target.write_text("{}")
        path.unlink()
    else:
        target.mkdir()
        for item in path.iterdir():
            item.unlink()
        path.rmdir()
    path.symlink_to(target, target_is_directory=entry == "registry")
    with pytest.raises(MCPConfigError):
        manager.read("tenant")


def test_credentials_are_scoped_references_and_never_serialized_values(
    tmp_path, monkeypatch
):
    manager = MCPManager(tmp_path)
    reference = "env:AGENTCORE_MCP_TENANT_SOURCE_TOKEN"
    specification = MCPServerSpec(
        name="remote",
        transport="https",
        url="https://mcp.example.test/mcp",
        tools=["read"],
        authorization_ref=reference,
    )
    revision, server = manager.save("tenant", 0, specification)
    manager.select("tenant", "agent", revision, (server.id,))
    snapshot = manager.snapshot("tenant", "agent")
    with pytest.raises(MCPConfigError):
        snapshot.native_configs()
    monkeypatch.setenv(reference[4:], PRIVATE)
    configurations, secrets = snapshot.native_configs()
    assert configurations[server.id].headers["Authorization"] == "Bearer " + PRIVATE
    assert PRIVATE in secrets and PRIVATE not in manager._path("tenant").read_text()
    assert PRIVATE not in repr(snapshot)
    with pytest.raises(MCPConfigError):
        manager.save("other", 0, specification)
    bad = json.loads(manager._path("tenant").read_text())
    bad["servers"][0]["authorization_ref"] = "env:DB_PASSWORD"
    manager._path("tenant").write_text(json.dumps(bad))
    with pytest.raises(MCPConfigError):
        manager.snapshot("tenant", "agent")


@pytest.mark.parametrize("loop_detection", [False, True])
def test_native_registration_filter_keeps_views_replacements_identity_and_read_contract(
    loop_detection,
):
    async def scenario():
        run = RunController(
            RunContext.from_request(
                RunRequest("controlled", "session"),
                HarnessConfig(enabled=True, loop_detection=loop_detection),
            )
        )
        run.queue()
        run.start()
        with run.activate():
            governance = ToolGovernance(
                run, mcp_grants={("tool", "server", "a.b"), ("tool", "server", "a_b")}
            )
            registry = governance.registry()
            first = MCPToolWrapper(
                object(),
                "server",
                Definition(
                    name="a.b",
                    inputSchema={},
                    annotations=ToolAnnotations(readOnlyHint=True),
                ),
            )
            assert first.mcp_identity == ("tool", "server", "a.b", True)
            assert not first.read_only  # Native concurrency classification unchanged.
            registry.register(first)
            view = registry.restricted(set())
            assert view.get(first.name) is first
            writable = MCPToolWrapper(
                object(),
                "server",
                Definition(
                    name="a.b",
                    inputSchema={},
                    annotations=ToolAnnotations(idempotentHint=True),
                ),
            )
            view.register(writable)
            assert view.get(first.name) is first
            collision = MCPToolWrapper(
                object(),
                "server",
                Definition(
                    name="a_b",
                    inputSchema={},
                    annotations=ToolAnnotations(readOnlyHint=True),
                ),
            )
            assert collision.name == first.name
            with pytest.raises(GovernanceUnavailable):
                view.register(collision)
            assert view.get(first.name) is first

    asyncio.run(scenario())


@pytest.mark.parametrize("loop_detection", [False, True])
def test_real_stdio_discovery_separate_capability_grants_and_close(
    tmp_path, loop_detection
):
    async def scenario():
        _, server, snapshot = setup_selection(tmp_path)
        async with connection(snapshot, loop_detection=loop_detection) as (
            run,
            registry,
            provider,
            _governance,
        ):
            assert len(registry.tool_names) == 4
            assert provider.runtime_status() == {server.id: "connected"}
            assert asdict(run.snapshot().mcp) == {
                "configured": 1,
                "connected": 1,
                "failed": 0,
            }
            for name in registry.tool_names:
                tool = registry.get(name)
                kind, _, raw, readonly = tool.mcp_identity
                assert readonly
                args = (
                    {"query": "Agent", "limit": 1}
                    if raw == "search"
                    else {"document_id": "harness-overview"}
                    if raw == "get_document"
                    else {"question": "Agent"}
                    if kind == "prompt"
                    else {}
                )
                result = await registry.execute(name, args)
                assert not getattr(result, "is_error", False)
                if kind != "prompt":
                    assert "knowledge://" in result
            assert run.snapshot().budget.tool_calls == 4
        assert not registry.tool_names and provider.connected_server_names == set()
        assert not run.resources.pending

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["tool", "resource", "prompt"])
def test_real_stdio_only_selected_capability_is_visible(tmp_path, kind):
    async def scenario():
        registration = MCPServerSpec(
            name="limited",
            transport="knowledge",
            tools=["get_document"] if kind == "tool" else [],
            resources=["knowledge://catalog"] if kind == "resource" else [],
            prompts=["research"] if kind == "prompt" else [],
        )
        _, _, snapshot = setup_selection(tmp_path, registration=registration)
        async with connection(snapshot) as (_, registry, _, _policy):
            assert len(registry.tool_names) == 1
            assert registry.get(registry.tool_names[0]).mcp_identity[0] == kind

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "mode", ["success", "budget", "loop", "failure_loop", "disabled"]
)
def test_real_sdk_business_mcp_uses_governance_limits_and_closes(
    tmp_path, monkeypatch, streaming, mode
):
    from app.harness.controller import current_run_controller
    from app.observability.service import Observability, RunTrace
    from app.settings import Settings
    from nanobot.providers import factory

    _manager, server, _ = setup_selection(
        tmp_path,
        registration=MCPServerSpec(
            name="source", transport="knowledge", tools=["get_document"]
        ),
    )
    created, executions, traces, spans, connections = [], [], [], [], []
    original = MCPToolWrapper.execute
    original_connect = MCPProvider.connect

    async def execute(self, **params):
        executions.append(self.mcp_identity)
        return await original(self, **params)

    monkeypatch.setattr(MCPToolWrapper, "execute", execute)

    async def connect(self):
        connections.append(True)
        return await original_connect(self)

    monkeypatch.setattr(MCPProvider, "connect", connect)

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.run = current_run_controller()
            self.requests = []
            self.closed = False

        def get_default_model(self):
            return "model"

        async def chat(self, **kwargs):
            self.requests.append(deepcopy(kwargs["messages"]))
            mcp = [
                t["function"]["name"]
                for t in kwargs.get("tools", [])
                if t["function"]["name"].startswith("mcp_")
            ]
            if mode == "disabled":
                assert mcp == []
                return LLMResponse(
                    content="no-mcp",
                    usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                )
            assert mcp == ["mcp_" + server.id + "_get_document"]
            if mode == "success" and len(self.requests) == 2:
                assert "knowledge://" in str(kwargs["messages"][-1]["content"])
                return LLMResponse(
                    content="cited: knowledge://"
                    + server.id
                    + "/documents/harness-overview",
                    usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                )
            return LLMResponse(
                content=None,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCallRequest(
                        id="private-" + str(len(self.requests)),
                        name=mcp[0],
                        arguments={
                            "document_id": "missing"
                            if mode == "failure_loop"
                            else "harness-overview"
                        },
                    )
                ],
                usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
            )

        async def aclose(self):
            self.closed = True

    def make(settings):
        provider = Provider()
        created.append(provider)
        provider.generation = settings.resolve_preset().to_generation_settings()
        return provider

    monkeypatch.setattr(factory, "make_provider", make)

    class Span:
        def __init__(self):
            self.metadata, self.ends = {}, 0

        def update(self, *, metadata, **kwargs):
            self.metadata.update(metadata)

        def end(self):
            self.ends += 1

    observation = Observability(
        Settings(_env_file=None, observability_enabled=False), key="test"
    )

    def start(request):
        trace = RunTrace(observation, request)
        trace.span = Span()
        traces.append(trace)

        def child(kind):
            assert kind == "tool"
            span = Span()
            spans.append(span)
            return span

        trace.child = child
        return trace

    observation.start = start

    async def scenario():
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path,
            observability=observation,
            harness=HarnessConfig(
                enabled=mode != "disabled",
                max_tool_calls=1 if mode == "budget" else 100,
            ),
        )
        request = RunRequest(
            "controlled",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        if streaming:
            events = [event async for event in runtime.stream(request)]
            assert events[-1].type == (
                "run.failed"
                if mode in {"budget", "loop", "failure_loop"}
                else "run.completed"
            )
            if mode in {"budget", "loop", "failure_loop"}:
                assert events[-1].data["code"] == (
                    "budget_exceeded" if mode == "budget" else "loop_detected"
                )
        elif mode in {"budget", "loop", "failure_loop"}:
            with pytest.raises(ToolExecutionAborted):
                await runtime.run(request)
        else:
            await runtime.run(request)
        assert (
            created[-1].closed
            and not runtime._lock.locked()
            and runtime._quarantine is None
        )
        assert len(spans) == len(executions) and all(span.ends == 1 for span in spans)
        assert traces[-1].finished and not traces[-1].tools
        assert traces[-1].span.ends == 1
        if mode == "disabled":
            assert executions == [] and connections == []
        else:
            status = created[-1].run.snapshot()
            assert status.budget.tool_calls == len(executions)
            assert (
                len(executions) == 1
                if mode in {"success", "budget"}
                else 5 <= len(executions) <= 8
            )
            assert status.mcp.connected == 1
            assert status.loops.pending_calls == 0
            assert traces[-1].mcp == {
                "mcp_configured": 1,
                "mcp_connected": 1,
                "mcp_failed": 0,
            }
            if mode == "failure_loop":
                assert all(span.metadata["status"] == "failed" for span in spans)
            if mode in {"budget", "loop", "failure_loop"}:
                assert (
                    traces[-1].tool_blocks[
                        "tool_blocked_" + ("budget" if mode == "budget" else "loop")
                    ]
                    >= 1
                )

    asyncio.run(scenario())


@pytest.mark.parametrize("recover", [False, True])
def test_real_http_protocol_uses_frozen_tenant_headers_without_cross_identity_mix(
    tmp_path, monkeypatch, recover
):
    import httpx
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
    from nanobot.agent.tools import mcp as native
    from nanobot.providers import factory

    async def scenario():
        server = FastMCP(
            "controlled-http",
            stateless_http=True,
            json_response=True,
            log_level="ERROR",
            transport_security=TransportSecuritySettings(allowed_hosts=["8.8.8.8"]),
        )

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
        def read() -> str:
            executions.append(True)
            return "controlled-http-result"

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
        def unapproved() -> str:
            raise AssertionError("Unselected capability must never execute")

        app = server.streamable_http_app()
        seen, executions, requests, failures = [], [], [], []

        async def endpoint(scope, receive, send):
            if scope["type"] == "http":
                seen.append(dict(scope["headers"]).get(b"authorization"))
                if scope["method"] == "POST":
                    from starlette.requests import Request
                    from starlette.responses import JSONResponse

                    incoming = Request(scope, receive)
                    body = await incoming.body()
                    payload = json.loads(body)
                    if payload.get("method") == "tools/call":
                        requests.append(True)
                        if failures:
                            failures.pop()
                            # Actual MCP HTTP error response, before the service
                            # body. Native ClientSession/wrapper reconnect and
                            # discovery run again; no fake session replacement.
                            await JSONResponse(
                                {
                                    "jsonrpc": "2.0",
                                    "id": payload["id"],
                                    "error": {
                                        "code": -32000,
                                        "message": "Session terminated",
                                    },
                                }
                            )(scope, receive, send)
                            return

                    async def replay():
                        return {
                            "type": "http.request",
                            "body": body,
                            "more_body": False,
                        }

                    receive = replay
            await app(scope, receive, send)

        original_client = httpx.AsyncClient

        def client(*args, **kwargs):
            # Local ASGI fixture replaces network/TLS only, retaining real MCP
            # HTTP protocol, sessions, discovery, wrapper and closing behavior.
            return original_client(
                transport=httpx.ASGITransport(app=endpoint),
                headers=kwargs.get("headers"),
                timeout=kwargs.get("timeout"),
            )

        async def reachable(*args, **kwargs):
            return True

        monkeypatch.setattr(native, "_probe_http_url", reachable)
        monkeypatch.setattr(native.httpx, "AsyncClient", client)
        async with app.router.lifespan_context(app):
            for tenant in ("first", "second"):
                reference = "env:AGENTCORE_MCP_" + tenant.upper() + "_SOURCE_TOKEN"
                monkeypatch.setenv(reference[4:], PRIVATE + tenant)
                _, registered, snapshot = setup_selection(
                    tmp_path,
                    tenant=tenant,
                    registration=MCPServerSpec(
                        name="remote",
                        transport="https",
                        url="https://8.8.8.8/mcp",
                        authorization_ref=reference,
                        tools=["read"],
                    ),
                )
                before = len(seen)
                prior_requests, prior_executions = len(requests), len(executions)
                if recover:
                    failures.append(True)
                async with connection(snapshot, max_tool_calls=1) as (
                    run,
                    registry,
                    _provider,
                    governance,
                ):
                    tool = registry.get("mcp_" + registered.id + "_read")
                    assert tool is not None
                    assert (
                        await registry.execute(tool.name, {})
                        == "controlled-http-result"
                    )
                    assert PRIVATE + tenant in governance.mcp_secrets
                    assert run.snapshot().budget.tool_calls == 1
                    assert len(requests) - prior_requests == (2 if recover else 1)
                    assert len(executions) - prior_executions == 1
                    assert registry.tool_names == [tool.name]
                    if recover:
                        assert registry.get(tool.name) is not tool
                    with pytest.raises(ToolExecutionAborted):
                        await registry.execute(tool.name, {})
                    assert len(requests) - prior_requests == (2 if recover else 1)
                assert not registry.tool_names and not _provider._connections
                assert seen[before:] and set(seen[before:]) == {
                    ("Bearer " + PRIVATE + tenant).encode()
                }

                class Provider(LLMProvider):
                    def __init__(self, tenant_id=tenant):
                        super().__init__(provider_name="custom")
                        self.content = "public " + PRIVATE + tenant_id

                    def get_default_model(self):
                        return "model"

                    async def chat(self, **kwargs):
                        return LLMResponse(
                            content=self.content,
                            usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                        )

                monkeypatch.setattr(
                    factory, "make_provider", lambda settings: Provider()
                )
                runtime = configured.ConfiguredNanobotRuntime(
                    tmp_path, harness=HarnessConfig(enabled=True)
                )
                request = RunRequest(
                    "controlled",
                    "session",
                    user_id="owner",
                    config=RuntimeConfig(
                        tenant,
                        "agent",
                        "custom",
                        "model",
                        api_key=SecretStr("synthetic"),
                    ),
                )
                result = await runtime.run(request)
                assert PRIVATE not in result.content and "[REDACTED]" in result.content
                events = [event async for event in runtime.stream(request)]
                assert events[-1].type == "run.completed"
                assert PRIVATE not in str(events) and "[REDACTED]" in str(events)
                assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())


def test_readonly_reconnect_uses_same_registration_filter_and_budget_slot(
    tmp_path, monkeypatch
):
    from mcp.shared.exceptions import McpError
    from mcp.types import CallToolResult, ErrorData, TextContent
    from nanobot.agent.tools import mcp as native

    async def scenario():
        run = RunController(
            RunContext.from_request(
                RunRequest("controlled", "session"), HarnessConfig(enabled=True)
            )
        )
        run.queue()
        run.start()
        calls, closed = [], []

        class Session:
            def __init__(self, failing):
                self.failing = failing

            async def call_tool(self, name, arguments):
                calls.append(name)
                if self.failing:
                    raise McpError(ErrorData(code=-32000, message="Session terminated"))
                return CallToolResult(
                    content=[TextContent(type="text", text="recovered")]
                )

        async def close():
            closed.append(True)

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            governance = ToolGovernance(run, mcp_grants={("tool", "server", "read")})
            registry = governance.registry()
            raw = MCPToolWrapper(
                Session(True),
                "server",
                Definition(
                    name="read",
                    inputSchema={},
                    annotations=ToolAnnotations(readOnlyHint=True),
                ),
            )
            registry.register(raw)
            from nanobot.config.schema import MCPServerConfig

            provider = MCPProvider({"server": MCPServerConfig()}, registry)
            provider._connections["server"] = SimpleNamespace(aclose=close)
            provider._attach_reconnect_handlers(["server"])

            async def connect(configs, target, **kwargs):
                for name in ("read", "unapproved"):
                    target.register(
                        MCPToolWrapper(
                            Session(False),
                            "server",
                            Definition(
                                name=name,
                                inputSchema={},
                                annotations=ToolAnnotations(readOnlyHint=True),
                            ),
                        )
                    )
                return {"server": SimpleNamespace(aclose=close)}

            monkeypatch.setattr(native, "connect_mcp_servers", connect)
            assert await registry.execute(raw.name, {}) == "recovered"
            assert calls == ["read", "read"]
            assert (
                registry.tool_names == [raw.name] and registry.get(raw.name) is not raw
            )
            assert run.snapshot().budget.tool_calls == 1
            await provider.aclose()
            assert len(closed) == 2 and not registry.tool_names

    asyncio.run(scenario())


@pytest.mark.parametrize("termination", ["cancel", "deadline"])
def test_cancelled_stdio_initialization_closes_owned_child_process(
    tmp_path, monkeypatch, termination
):
    import os
    import sys

    from app.harness.managers import MCPSnapshot
    from nanobot.config.schema import MCPServerConfig
    from nanobot.providers import factory

    # A deliberately silent test-only child, never accepted by the admin API.
    pidfile = tmp_path / "child.pid"
    program = tmp_path / "silent.py"
    program.write_text(
        "import os, pathlib, time\npathlib.Path("
        + repr(str(pidfile))
        + ").write_text(str(os.getpid()))\ntime.sleep(60)\n"
    )
    _, registered, _snapshot = setup_selection(tmp_path)

    def native_config(self):
        return {
            registered.id: MCPServerConfig(
                type="stdio", command=sys.executable, args=[str(program)]
            )
        }, frozenset()

    monkeypatch.setattr(MCPSnapshot, "native_configs", native_config)

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")

        async def chat(self, **kwargs):
            raise AssertionError("Initialization must not reach a model")

        def get_default_model(self):
            return "model"

    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider())

    async def scenario():
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path,
            harness=HarnessConfig(
                enabled=True,
                cleanup_timeout_s=5.0,
                execution_timeout_s=2.0 if termination == "deadline" else 120.0,
            ),
        )
        incoming = RunRequest(
            "controlled",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        task = asyncio.create_task(runtime.run(incoming))
        async with asyncio.timeout(5):
            while not pidfile.exists():
                await asyncio.sleep(0.01)
        pid = int(pidfile.read_text())
        if termination == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            from app.harness.budget import BudgetLimitError

            with pytest.raises(BudgetLimitError) as error:
                await task
            assert error.value.reason == "deadline_exceeded"
        async with asyncio.timeout(3):
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.02)
        assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
def test_selected_mcp_native_command_never_starts_a_transport(
    tmp_path, monkeypatch, streaming
):
    from app.harness.governance import NativeCommandDenied
    from nanobot.providers import factory

    setup_selection(tmp_path)
    connected, closed = [], []

    async def connect(self):
        connected.append(True)
        raise AssertionError("Rejected input must not start MCP")

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")

        def get_default_model(self):
            return "model"

        async def chat(self, **kwargs):
            raise AssertionError("Rejected command must not reach a model")

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(MCPProvider, "connect", connect)
    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider())

    async def scenario():
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=True)
        )
        request = RunRequest(
            "/DREAM@bot",
            "session",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        if streaming:
            events = [event async for event in runtime.stream(request)]
            assert events[-1].data["code"] == "command_not_available"
        else:
            with pytest.raises(NativeCommandDenied):
                await runtime.run(request)
        assert connected == [] and closed == [True]
        assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure", ["missing_capability", "invalid_catalog", "private_url"]
)
def test_unavailable_selection_fails_closed_and_releases_native_connection(
    tmp_path, failure
):
    registration = (
        MCPServerSpec(
            name="blocked",
            transport="https",
            url="https://127.0.0.1/mcp",
            tools=["read"],
        )
        if failure == "private_url"
        else MCPServerSpec(
            name="source",
            transport="knowledge",
            tools=["missing" if failure == "missing_capability" else "search"],
        )
    )
    manager, server, snapshot = setup_selection(tmp_path, registration=registration)
    if failure == "invalid_catalog":
        path = manager.knowledge_path("tenant", server.id)
        path.parent.mkdir(parents=True)
        path.write_text("[]")

    async def scenario():
        with pytest.raises(GovernanceUnavailable):
            async with connection(snapshot):
                raise AssertionError("Unavailable selection must not admit a run")

    asyncio.run(scenario())


def test_child_scope_cannot_register_or_execute_root_mcp(tmp_path):
    async def scenario():
        _, server, snapshot = setup_selection(tmp_path)
        async with connection(snapshot) as (run, registry, _, governance):
            name = "mcp_" + server.id + "_get_document"
            root_tool = registry.get(name)
            with run.activate(run.context.child()):
                result = await registry.execute(
                    name, {"document_id": "harness-overview"}
                )
                assert result.is_error and result.error_code == "policy_denied"
                child_registry = governance.registry()
                child_registry.register(root_tool)
                assert child_registry.tool_names == []
            assert run.snapshot().budget.tool_calls == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("entry", ["catalog", "directory"])
def test_knowledge_publication_cannot_follow_symlinks(tmp_path, entry):
    manager, server, snapshot = setup_selection(tmp_path)
    path = manager.knowledge_path("tenant", server.id)
    path.parent.mkdir(parents=True)
    target = tmp_path / "private"
    if entry == "catalog":
        target.write_text(PRIVATE)
        path.symlink_to(target)
    else:
        target.mkdir()
        path.parent.rmdir()
        path.parent.symlink_to(target, target_is_directory=True)
    with pytest.raises(MCPConfigError):
        snapshot.native_configs()


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [{"id": "../private", "title": "title", "content": "content"}],
        [{"id": "doc", "title": "title", "content": True}],
        [{"id": "doc", "title": "title", "content": "x" * 4097}],
        [{"id": "doc", "title": "title", "content": "content"}] * 2,
    ],
)
def test_business_catalog_contract_rejects_unbounded_or_invalid_documents(
    tmp_path, invalid
):
    from business_mcp.knowledge_server import load_catalog

    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(invalid))
    with pytest.raises(ValueError):
        load_catalog(path)
    path.write_bytes(b" " * 131073)
    with pytest.raises(ValueError, match="bounds"):
        load_catalog(path)


def test_real_paging_progress_and_data_snapshot_change_only_after_close(tmp_path):
    manager, server, snapshot = setup_selection(tmp_path)
    path = manager.knowledge_path("tenant", server.id)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            [
                {
                    "id": "doc-" + str(i),
                    "title": "published",
                    "content": "original " + str(i),
                }
                for i in range(4)
            ]
        )
    )

    async def scenario():
        async with connection(snapshot) as (run, registry, _, _):
            for offset in range(4):
                result = json.loads(
                    await registry.execute(
                        "mcp_" + server.id + "_search",
                        {"query": "published", "limit": 1, "offset": offset},
                    )
                )
                assert result["total"] == 4
                assert result["matches"][0]["id"] == "doc-" + str(offset)
                assert result["next_offset"] == (offset + 1 if offset < 3 else None)
            path.write_text(
                json.dumps(
                    [{"id": "doc-0", "title": "published", "content": "updated"}]
                )
            )
            current = json.loads(
                await registry.execute(
                    "mcp_" + server.id + "_get_document", {"document_id": "doc-0"}
                )
            )
            assert current["content"] == "original 0"
            assert run.snapshot().loops.warnings == 0
        async with connection(snapshot) as (_, registry, _, _):
            updated = json.loads(
                await registry.execute(
                    "mcp_" + server.id + "_get_document", {"document_id": "doc-0"}
                )
            )
            assert updated["content"] == "updated"

    asyncio.run(scenario())


def test_published_catalogs_stay_tenant_scoped_and_document_ids_never_read_paths(
    tmp_path,
):
    async def scenario():
        for tenant in ("first", "second"):
            manager, server, snapshot = setup_selection(tmp_path, tenant=tenant)
            path = manager.knowledge_path(tenant, server.id)
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps([{"id": "published", "title": tenant, "content": tenant}])
            )
            async with connection(snapshot) as (_, registry, _, _):
                name = "mcp_" + server.id + "_get_document"
                result = await registry.execute(name, {"document_id": "published"})
                assert json.loads(result)["content"] == tenant
                invalid = await registry.execute(
                    name, {"document_id": "../../private-memory"}
                )
                assert "Unknown published document" in invalid
                assert tenant not in invalid

    asyncio.run(scenario())
