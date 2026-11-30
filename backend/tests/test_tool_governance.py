"""Native execution control contracts and platform policy, without paid models."""

import asyncio
import hashlib
from contextlib import contextmanager
from dataclasses import asdict
from typing import ClassVar

import pytest
from app.harness import HarnessConfig, RunContext, RunController, RunState, StopReason
from app.harness.governance import (
    GovernanceUnavailable,
    NativeCommandDenied,
    ToolGovernance,
)
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.configured import ConfiguredNanobotRuntime, build_bot
from app.runtime.types import RunRequest, RuntimeConfig
from loguru import logger
from nanobot.agent.hook import AgentHook, AgentHookContext
from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.execution import execute_tool_calls
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted, ToolRegistry
from nanobot.command.builtin import register_core_commands
from nanobot.command.router import CommandRouter
from nanobot.goal.command import register_goal_command
from pydantic import SecretStr, ValidationError

PRIVATE = "PRIVATE-ARGUMENT-RESULT-ERROR"
logger.disable("nanobot")


@contextmanager
def admitted(*, policy=None, native=True):
    request = RunRequest(PRIVATE, "session", user_id="owner")
    controller = RunController(
        RunContext.from_request(request, policy or HarnessConfig(enabled=True))
    )
    controller.queue()
    controller.start()
    governance = ToolGovernance(controller)
    router = CommandRouter()
    register_core_commands(router)
    register_goal_command(router)
    governance.bind_commands(router.command_name)
    with controller.activate():
        if native:
            with request_context(
                RequestContext(
                    channel="cli",
                    chat_id="direct",
                    session_key="agentcore:session",
                    log_content=False,
                )
            ):
                yield request, controller, governance
        else:
            yield request, controller, governance


class Probe(Tool):
    name = "message"  # Deliberately collide with an allowed native tool.
    description = PRIVATE
    parameters: ClassVar = {"type": "object", "properties": {}}
    read_only = True

    def __init__(self):
        self.calls = 0
        self.validations = 0

    def validate_params(self, params):
        self.validations += 1
        return super().validate_params(params)

    async def execute(self, **params):
        self.calls += 1
        await asyncio.sleep(0)
        return PRIVATE


async def dispatch(registry, name, params=None, *, count=1):
    from nanobot.providers.base import ToolCallRequest

    results = []

    async def settled(items):
        results.extend(items)

    await execute_tool_calls(
        registry,
        [
            ToolCallRequest(id=f"private-{index}", name=name, arguments=params or {})
            for index in range(count)
        ],
        concurrent=True,
        external_lookup_counts={},
        workspace_violation_counts={},
        hook=AgentHook(),
        context=AgentHookContext(iteration=0, messages=[]),
        on_settled=settled,
    )
    return results


def file_state(directory):
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("path", ["registry", "dispatcher"])
def test_native_interceptor_is_single_boundary_without_duplicate_validation(path):
    async def scenario():
        calls = []

        async def execute(tool, params, call_id):
            calls.append((tool, params, call_id))
            return await tool.execute(**params)

        registry, tool = ToolRegistry(execution_interceptor=execute), Probe()
        registry.register(tool)
        schema = registry.get_definitions()
        assert registry.get("message") is tool and schema is registry.get_definitions()
        if path == "registry":
            assert await registry.execute("message", {}) == PRIVATE
        else:
            result = await dispatch(registry, "message")
            assert result[0].result == PRIVATE
        assert tool.calls == tool.validations == len(calls) == 1
        assert calls[0][0] is tool
        assert calls[0][2] == (None if path == "registry" else "private-0")
        assert registry.get_definitions() == schema

    asyncio.run(scenario())


@pytest.mark.parametrize("path", ["registry", "dispatcher"])
def test_native_control_exception_propagates_but_normal_errors_are_recoverable(path):
    async def scenario():
        async def aborted(*args):
            raise ToolExecutionAborted("safe-control")

        registry, tool = ToolRegistry(execution_interceptor=aborted), Probe()
        registry.register(tool)
        with pytest.raises(ToolExecutionAborted, match="safe-control"):
            if path == "registry":
                await registry.execute("message", {})
            else:
                await dispatch(registry, "message")
        assert tool.calls == 0

        class Broken(Probe):
            async def execute(self, **params):
                raise ValueError("recoverable")

        plain = ToolRegistry()
        plain.register(Broken())
        if path == "registry":
            assert (await plain.execute("message", {})).is_error
        else:
            assert (await dispatch(plain, "message"))[0].event["status"] == "error"

    asyncio.run(scenario())


@pytest.mark.parametrize("path", ["registry", "dispatcher"])
def test_dynamic_and_restricted_registries_keep_policy_and_native_identity(path):
    async def scenario():
        with admitted() as (_, run, governance):
            registry = governance.registry()
            registry.register(Probe())
            view = registry.restricted({"not-present"})
            assert view.get("message") is registry.get("message")
            late = Probe()
            view.register(late)
            if path == "registry":
                result = await view.execute("message", {})
            else:
                settled = await dispatch(view, "message", count=4)
                assert all(
                    item.event.get("error_code") == "policy_denied" for item in settled
                )
                result = settled[0].result
            assert "Tool is not available" in result
            if path == "registry":
                assert (
                    isinstance(result, ToolResult)
                    and result.error_code == "policy_denied"
                )
            assert late.calls == registry.get("message").calls == 0
            hidden = view.restricted({"message"})
            with pytest.raises(ToolExecutionAborted):
                await hidden.execute_prepared(late, {})
            assert "message" not in hidden.tool_names
            assert run.snapshot().state == RunState.RUNNING  # Denial is recoverable.

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "params",
    [
        {"content": PRIVATE, "chat_id": "other"},
        {"content": PRIVATE, "channel": "telegram"},
        {"content": PRIVATE, "media": ["/private/file"]},
    ],
)
def test_message_cross_target_and_attachments_are_denied_before_delivery(params):
    async def scenario():
        delivered = []

        async def send(message):
            delivered.append(message)

        with admitted() as (_, _, governance):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            result = await registry.execute("message", params)
            assert result.error_code == "policy_denied" and not delivered
            assert PRIVATE not in str(result)

    asyncio.run(scenario())


@pytest.mark.parametrize("deny", [False, True])
@pytest.mark.parametrize("path", ["registry", "dispatcher"])
def test_same_native_target_delivery_and_server_denials(path, deny):
    async def scenario():
        delivered = []

        async def send(message):
            delivered.append(message)

        policy = HarnessConfig(enabled=True, denied_tools=["message"] if deny else [])
        with admitted(policy=policy) as (_, _, governance):
            registry = governance.registry()
            tool = MessageTool(send_callback=send)
            registry.register(tool)
            if path == "registry":
                result = await registry.execute("message", {"content": PRIVATE})
            else:
                results = await dispatch(
                    registry, "message", {"content": PRIVATE}, count=3
                )
                result = results[0].result
            assert len(delivered) == (0 if deny else (1 if path == "registry" else 3))
            if deny:
                assert (
                    result.error_code
                    if path == "registry"
                    else results[0].event["error_code"]
                ) == "policy_denied"
            else:
                assert {(msg.channel, msg.chat_id) for msg in delivered} == {
                    ("cli", "direct")
                }
            assert registry.get("message") is tool and type(tool) is MessageTool

    asyncio.run(scenario())


def test_missing_native_target_cannot_use_tool_fallback_routing():
    async def scenario():
        with admitted(native=False) as (_, _, governance):
            registry = governance.registry()
            registry.register(
                MessageTool(default_channel="cli", default_chat_id="other")
            )
            assert (
                await registry.execute("message", {"content": PRIVATE})
            ).error_code == "policy_denied"

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["binding", "stopped", "policy-error"])
@pytest.mark.parametrize("enabled", [False, True])
def test_required_policy_failure_aborts_without_side_effect_or_private_error(
    monkeypatch, failure, enabled
):
    async def scenario():
        with admitted(policy=HarnessConfig(enabled=enabled)) as (_, run, governance):
            registry = governance.registry()
            tool = Probe()
            registry.register(tool)
            if failure == "stopped":
                run.record_stop(StopReason.CANCELLED)
            elif failure == "policy-error":

                def broken(*args):
                    raise RuntimeError(PRIVATE)

                monkeypatch.setattr(governance, "_allowed", broken)
            if failure != "binding":
                with pytest.raises(GovernanceUnavailable) as error:
                    await registry.execute("message", {})
        if failure == "binding":
            with pytest.raises(GovernanceUnavailable) as error:
                await registry.execute("message", {})
        assert PRIVATE not in str(error.value) and tool.calls == 0
        assert run.snapshot().state == RunState.STOPPING
        assert run.finish().reason == (
            StopReason.CANCELLED
            if failure == "stopped"
            else StopReason.EXECUTION_FAILED
        )

    asyncio.run(scenario())


def test_denied_tools_settings_are_strict_and_immutable():
    assert HarnessConfig(denied_tools=["message"]).denied_tools == ("message",)
    for value in ("message", [1], {"message": True}):
        with pytest.raises(ValidationError):
            HarnessConfig(denied_tools=value)


def test_prepared_tool_replaced_after_validation_cannot_execute_stale_object():
    async def scenario():
        registry, original = ToolRegistry(), Probe()
        registry.register(original)
        tool, params, error = registry.prepare_call("message", {})
        assert error is None
        registry.register(Probe())
        with pytest.raises(ToolExecutionAborted):
            await registry.execute_prepared(tool, params)
        assert original.calls == registry.get("message").calls == 0

    asyncio.run(scenario())


COMMANDS = [
    "/compact",
    "/status",
    "/cancel_goal",
    "/help",
    "/stop",
    "/restart",
    "/new",
    "/model",
    "/trigger",
    "/dream",
    "/dream-log",
    "/dream-restore",
    "/dream-prompt",
    "/evaluator-prompt",
    "/skill",
    "/pairing",
    "/goal",
    "/__shell",
]


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("variant", ["plain", "transport", "malformed"])
@pytest.mark.parametrize("streaming", [False, True])
def test_real_sdk_command_admission_prevents_history_model_and_background_effects(
    tmp_path, command, variant, streaming
):
    async def scenario():
        with admitted() as (_, run, _governance):
            config = RuntimeConfig(
                "tenant",
                "agent",
                "custom",
                "model",
                base_url="http://127.0.0.1:9/v1",
                api_key=SecretStr("not-a-real-key"),
            )
            actual = ToolGovernance(run)
            bot = build_bot(
                config,
                tmp_path / "workspace",
                tmp_path / "config.json",
                governance=actual,
            )
            adapter = NanobotRuntimeAdapter(bot, controller=run, governance=actual)
            value = (
                command
                if variant == "plain"
                else (
                    f"  {command.upper()}@my_bot  "
                    if variant == "transport"
                    else command + "\tprivate-invalid-args"
                )
            )
            incoming = RunRequest(
                value, "session", run_id=run.context.run_id, user_id="owner"
            )
            before = file_state(tmp_path)

            async def forbidden(**kwargs):
                raise AssertionError("Command must not reach provider")

            bot._loop.provider.chat = forbidden
            try:
                if streaming:
                    events = [event async for event in adapter.stream(incoming)]
                    assert [
                        event.type
                        for event in events
                        if event.type
                        not in {"budget.updated", "harness.decision", "harness.warning"}
                    ] == [
                        "run.started",
                        "run.failed",
                    ]
                    assert events[-1].data["code"] == "command_not_available"
                else:
                    with pytest.raises(NativeCommandDenied):
                        await adapter.run(incoming)
                assert file_state(tmp_path) == before
                assert (
                    not bot._loop._background_tasks and not bot._loop.subagents._tasks
                )
                assert bot._loop.execution_policy is None
                assert run.snapshot().outcome is None
                assert run.snapshot().state == RunState.STOPPING
            finally:
                await bot.aclose()
            assert run.finish().reason == StopReason.POLICY_DENIED

    asyncio.run(scenario())


@pytest.mark.parametrize("loop_detection", [False, True])
def test_mcp_identity_reconnect_refresh_and_cleanup_survive_governed_registry(
    loop_detection,
):
    from mcp.types import Prompt, Resource
    from mcp.types import Tool as Definition
    from nanobot.agent.tools.mcp import (
        MCPPromptWrapper,
        MCPProvider,
        MCPResourceWrapper,
        MCPToolWrapper,
        _tool_belongs_to_server,
    )
    from nanobot.config.schema import MCPServerConfig

    async def scenario():
        with admitted(
            policy=HarnessConfig(enabled=True, loop_detection=loop_detection)
        ) as (_, _, governance):
            registry = governance.registry()
            server = "s" * 80
            raw = MCPToolWrapper(
                object(),
                server,
                Definition(
                    name="probe", inputSchema={"type": "object", "properties": {}}
                ),
            )
            resource = MCPResourceWrapper(
                object(), server, Resource(name="document", uri="file:///fixture")
            )
            prompt = MCPPromptWrapper(object(), server, Prompt(name="workflow"))
            for tool in (raw, resource, prompt):
                registry.register(tool)
                assert registry.get(tool.name) is None
                assert _tool_belongs_to_server(tool, tool.name, server)
                assert (await registry.execute(tool.name, {})).is_error
                with pytest.raises(ToolExecutionAborted):
                    await registry.execute_prepared(tool, {})
            # Native identity/reconnect stays intact without a platform grant;
            # the separate raw registry is not a platform execution endpoint.
            registry = ToolRegistry()
            for tool in (raw, resource, prompt):
                registry.register(tool)
                assert registry.get(tool.name) is tool
            provider = MCPProvider({server: MCPServerConfig()}, registry)
            provider._attach_reconnect_handlers([server])
            assert raw._reconnect is not None
            refreshed = MCPToolWrapper(
                object(),
                server,
                Definition(
                    name="probe", inputSchema={"type": "object", "properties": {}}
                ),
            )
            callbacks = []

            async def reconnect(server_name, tool_name, previous):
                callbacks.append((server_name, tool_name, previous))
                return refreshed

            raw.set_reconnect_handler(reconnect)
            from mcp.shared.exceptions import McpError
            from mcp.types import ErrorData

            assert await raw._refresh_session_after_termination(
                McpError(ErrorData(code=-32000, message="Session terminated")),
                False,
                "tool",
            )
            assert raw._session is refreshed._session and callbacks == [
                (server, raw.name, raw)
            ]
            assert registry.get(raw.name) is raw
            await provider.aclose()
            assert not registry.tool_names

    asyncio.run(scenario())


@pytest.mark.parametrize("method", ["spawn", "run_inline"])
@pytest.mark.parametrize("loop_detection", [False, True])
def test_native_child_registry_factory_is_governed_and_spawn_allocates_nothing(
    tmp_path, method, loop_detection
):
    async def scenario():
        with admitted(
            policy=HarnessConfig(enabled=True, loop_detection=loop_detection)
        ) as (_, run, _):
            governance = ToolGovernance(run)
            config = RuntimeConfig(
                "tenant",
                "agent",
                "custom",
                "model",
                base_url="http://127.0.0.1:9/v1",
                api_key=SecretStr("not-a-real-key"),
            )
            bot = build_bot(
                config,
                tmp_path / "workspace",
                tmp_path / "config.json",
                governance=governance,
            )
            try:
                manager = bot._loop.subagents
                delivered = []

                async def send(message):
                    delivered.append(message)

                with run.activate(run.context.child()):
                    child_tools = manager._build_tools()
                    child_tools.register(MessageTool(send_callback=send))
                    assert (
                        await child_tools.execute("message", {"content": PRIVATE})
                    ).error_code == "policy_denied"
                    assert not delivered
                before = file_state(tmp_path)
                with pytest.raises(GovernanceUnavailable, match="creation"):
                    await getattr(manager, method)(
                        "private-child-task", session_key="agentcore:session"
                    )
                assert not manager._tasks and not manager._running_tasks
                assert manager._admitting == 0
                assert file_state(tmp_path) == before
            finally:
                await bot.aclose()
            assert run.finish().reason == StopReason.POLICY_DENIED

    asyncio.run(scenario())


@pytest.mark.parametrize("missing", ["governance", "classifier", "classifier-error"])
@pytest.mark.parametrize("streaming", [False, True])
def test_missing_or_broken_mandatory_admission_never_calls_sdk(missing, streaming):
    async def scenario():
        with admitted() as (incoming, run, _):

            class Bot:
                calls = 0

                async def run(self, *args, **kwargs):
                    self.calls += 1
                    raise AssertionError("must not call SDK")

                run_streamed = run

            bot = Bot()
            governance = None if missing == "governance" else ToolGovernance(run)
            if missing == "classifier-error":

                def broken(text):
                    raise RuntimeError(PRIVATE)

                governance.bind_commands(broken)
            adapter = NanobotRuntimeAdapter(bot, controller=run, governance=governance)
            if streaming:
                events = [event async for event in adapter.stream(incoming)]
                assert events[-1].type == "run.failed"
                assert PRIVATE not in str([asdict(event) for event in events])
            else:
                with pytest.raises(GovernanceUnavailable) as error:
                    await adapter.run(incoming)
                assert PRIVATE not in str(error.value)
            assert bot.calls == 0 and not adapter._lock.locked()
            assert run.finish().state == RunState.FAILED

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "text", ["/tmp/a.py", "/unknown-command", "ordinary prompt", "/", ""]
)
def test_native_router_keeps_unknown_slash_paths_as_chat(text):
    with admitted() as (_, run, governance):
        governance.check_input(text)
        assert run.snapshot().state == RunState.RUNNING


@pytest.mark.parametrize("enabled", [False, True])
def test_configured_runtime_commands_close_resources_and_release_lock(
    monkeypatch, tmp_path, enabled
):
    from nanobot.providers import factory
    from nanobot.providers.base import LLMProvider, LLMResponse

    async def scenario():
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
                return LLMResponse(content="safe-answer")

            async def aclose(self):
                self.closed = True

        def make(settings):
            instance = Provider()
            providers.append(instance)
            return instance

        monkeypatch.setattr(factory, "make_provider", make)
        runtime = ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=enabled)
        )
        config = RuntimeConfig(
            "tenant",
            "agent",
            "custom",
            "controlled-model",
            api_key=SecretStr("synthetic"),
        )
        for streaming in (False, True):
            request = RunRequest(
                "/DREAM@bot", "session", config=config, user_id="owner"
            )
            if streaming:
                events = [event async for event in runtime.stream(request)]
                assert [
                    event.type
                    for event in events
                    if event.type
                    not in {"budget.updated", "harness.decision", "harness.warning"}
                ] == ["run.started", "run.failed"]
                assert events[-1].data["code"] == "command_not_available"
            else:
                with pytest.raises(NativeCommandDenied):
                    await runtime.run(request)
            assert providers[-1].closed and providers[-1].calls == 0
            assert not runtime._lock.locked()
        normal = RunRequest("/tmp/a.py", "session", config=config, user_id="owner")
        assert (await runtime.run(normal)).content == "safe-answer"
        assert providers[-1].closed and providers[-1].calls == 1

    asyncio.run(scenario())


def test_other_root_context_cannot_use_an_existing_governed_registry():
    async def scenario():
        with admitted() as (_, owner, governance):
            registry = governance.registry()
            tool = Probe()
            registry.register(tool)
            with admitted() as (_, other, _):
                with pytest.raises(GovernanceUnavailable):
                    await registry.execute("message", {})
                assert other.snapshot().state == RunState.RUNNING
            assert owner.snapshot().state == RunState.STOPPING and tool.calls == 0

    asyncio.run(scenario())


def test_native_session_disabled_tools_view_retains_real_execution_policy(
    monkeypatch, tmp_path
):
    from nanobot.providers import factory
    from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
    from nanobot.session.manager import SessionPolicy

    async def scenario():
        with admitted() as (_, run, _):

            class Provider(LLMProvider):
                def __init__(self):
                    super().__init__(provider_name="custom")
                    self.calls = 0

                def get_default_model(self):
                    return "model"

                async def chat(self, **kwargs):
                    self.calls += 1
                    if self.calls == 1:
                        return LLMResponse(
                            content=None,
                            tool_calls=[
                                ToolCallRequest(id="call", name="message", arguments={})
                            ],
                        )
                    assert "Tool is not available" in str(kwargs["messages"])
                    return LLMResponse(content="safe-answer")

            monkeypatch.setattr(factory, "make_provider", lambda settings: Provider())
            governance = ToolGovernance(run)
            config = RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            )
            bot = build_bot(
                config,
                tmp_path / "workspace",
                tmp_path / "config.json",
                governance=governance,
            )
            replacement = Probe()
            bot._loop.tools.register(replacement)
            await bot._loop.sessions.state.get("agentcore:session")
            await bot._loop.sessions.state.set_policy(
                "agentcore:session", SessionPolicy(disabled_tools={"read_session"})
            )
            try:
                adapter = NanobotRuntimeAdapter(
                    bot, controller=run, governance=governance
                )
                request = RunRequest(
                    "run", "session", run_id=run.context.run_id, user_id="owner"
                )
                assert (await adapter.run(request)).content == "safe-answer"
                assert replacement.calls == 0 and bot._loop.provider.calls == 2
            finally:
                await bot.aclose()
            assert run.finish().state == RunState.COMPLETED

    asyncio.run(scenario())


def test_command_matrix_covers_every_registered_native_command():
    router = CommandRouter()
    register_core_commands(router)
    register_goal_command(router)
    assert set(COMMANDS) == set(router._registered_commands().values())


@pytest.mark.parametrize("path", ["registry", "dispatcher"])
@pytest.mark.parametrize(
    "name,params",
    [
        ("read_session", {"session_key": "agentcore:other"}),
        ("search_sessions", {"query": PRIVATE}),
        (
            "send_session_message",
            {"to": "@other", "content": PRIVATE, "expect_reply": False},
        ),
        ("subagent", {"action": "create", "task": PRIVATE}),
        ("subagent", {"action": "send", "task_id": "other", "message": PRIVATE}),
        ("subagent", {"action": "check"}),
        ("subagent", {"action": "cancel", "task_id": "other"}),
        ("create_goal", {"objective": PRIVATE}),
        ("update_goal", {"action": "complete"}),
    ],
)
def test_real_native_sensitive_tools_are_denied_before_execution(
    monkeypatch, tmp_path, path, name, params
):
    from nanobot.goal.tools import CreateGoalTool, UpdateGoalTool

    async def scenario():
        with admitted() as (_, run, _):
            governance = ToolGovernance(run)
            config = RuntimeConfig(
                "tenant",
                "agent",
                "custom",
                "model",
                base_url="http://127.0.0.1:9/v1",
                api_key=SecretStr("synthetic"),
            )
            bot = build_bot(
                config,
                tmp_path / "workspace",
                tmp_path / "config.json",
                governance=governance,
            )
            try:
                registry = bot._loop.tools
                # Simulate dynamic reintroduction of Goal capabilities: policy
                # still denies them independently of assembly-time removal.
                for tool in (
                    CreateGoalTool.bind(bot._loop.sessions, bot._loop.bus),
                    UpdateGoalTool.bind(bot._loop.sessions, bot._loop.bus),
                ):
                    registry.register(tool)
                tool = registry.get(name)
                assert tool is not None
                assert tool.validate_params(params) == []
                executions = []

                async def forbidden(**kwargs):
                    executions.append(kwargs)
                    raise AssertionError("policy must deny before the actual body")

                monkeypatch.setattr(tool, "execute", forbidden)
                before = file_state(tmp_path)
                if path == "registry":
                    assert (
                        await registry.execute(name, params)
                    ).error_code == "policy_denied"
                else:
                    assert (await dispatch(registry, name, params))[0].event[
                        "error_code"
                    ] == "policy_denied"
                assert not executions and file_state(tmp_path) == before
                assert not bot._loop.subagents._tasks
            finally:
                await bot.aclose()

    asyncio.run(scenario())
