"""Verify Task 2.1 evidence against the real pinned SDK, without an external LLM."""

import ast
import re
import subprocess
import sys
import textwrap
from functools import cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs/phase2-source-audit.md"
DESIGN = ROOT / "docs/phase2-harness-design.md"
ANCHORS = re.findall(
    r"\| ([ANLD]\d+) \| \[[^\]]+\]\(\.\./([^#)]+)#L(\d+)\) \| `([^`]+)` \|",
    AUDIT.read_text(),
)


@cache
def source_tree(path):
    return ast.parse((ROOT / path).read_text())


@pytest.mark.parametrize(
    "evidence,path,line,symbol", ANCHORS, ids=[a[0] for a in ANCHORS]
)
def test_audit_source_anchor_matches_symbol(evidence, path, line, symbol):
    node = source_tree(path)
    for part in symbol.split("."):
        node = next(
            child
            for child in node.body
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and child.name == part
        )
    assert node.lineno == int(line), f"Refresh {evidence}: {path}:{symbol}"


def test_audit_covers_all_sources_and_tasks():
    # Guard against a malformed evidence table silently collecting zero cases.
    assert {item[0][0] for item in ANCHORS} == {"A", "N", "L", "D"}
    assert len({item[0] for item in ANCHORS}) == len(ANCHORS) >= 107
    tasks = re.findall(r"^### Task (2\.\d+)：", DESIGN.read_text(), re.MULTILINE)
    assert tasks == [f"2.{number}" for number in range(1, 13)]
    for document in (AUDIT, DESIGN):
        risks = re.findall(r"^\| (F\d+) \|", document.read_text(), re.MULTILINE)
        assert risks == [f"F{number:02}" for number in range(1, 18)]


@pytest.mark.parametrize(
    "document",
    [
        AUDIT,
        DESIGN,
        ROOT / "docs/phase2-task2.2.md",
        ROOT / "docs/phase2-task2.3.md",
        ROOT / "docs/phase2-task2.4.md",
        ROOT / "docs/upstream-patches.md",
        ROOT / "docs/phase2-task2.5.md",
        ROOT / "docs/phase2-task2.6.md",
        ROOT / "docs/phase2-convergence.md",
        ROOT / "docs/phase2-task2.7.md",
        ROOT / "docs/phase2-task2.8.md",
        ROOT / "docs/phase2-task2.9.md",
        ROOT / "docs/phase2-task2.10.md",
        ROOT / "docs/phase2-task2.11.md",
        ROOT / "docs/phase2-acceptance.md",
    ],
    ids=lambda p: p.name,
)
def test_review_documents_have_resolvable_local_links(document):
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", document.read_text()):
        parts = urlsplit(target)
        if parts.scheme or not parts.path:
            continue
        path = (document.parent / unquote(parts.path)).resolve()
        assert path.is_relative_to(ROOT), target
        assert path.is_file(), f"Broken review reference: {target}"
        if re.fullmatch(r"L\d+", parts.fragment):
            assert 1 <= int(parts.fragment[1:]) <= len(path.read_text().splitlines())


def real_sdk_probe(program):
    # Existing transport fixtures replace nanobot modules. A subprocess executes
    # the installed editable SDK and its real dispatcher, with no test stubs.
    preamble = (
        "from pathlib import Path\n"
        "import nanobot\n"
        "assert Path(nanobot.__file__).resolve() == "
        f"Path({str(ROOT / 'references/nanobot/nanobot/__init__.py')!r})\n"
    )
    # Compare Paths, so a different editable/PyPI install cannot silently make
    # these snapshot-specific audit claims appear verified.
    result = subprocess.run(
        [sys.executable, "-c", preamble + textwrap.dedent(program)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


TOOL_PROBE = """
import asyncio
from loguru import logger
from nanobot.agent.hook import AgentHook, AgentHookContext, CompositeHook
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.execution import execute_tool_calls
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.providers.base import ToolCallRequest

logger.disable("nanobot")

class ProbeTool(Tool):
    name = "audit_probe"
    description = "No external side effects"
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        return "ok"

class ProbeRegistry(ToolRegistry):
    def __init__(self):
        super().__init__()
        self.execute_calls = 0
        self.prepared_calls = 0

    async def execute_prepared(self, tool, params, *, call_id=None):
        self.prepared_calls += 1
        return await super().execute_prepared(tool, params, call_id=call_id)

    async def execute(self, name, params):
        self.execute_calls += 1
        return await super().execute(name, params)

async def dispatch(registry, hook):
    settled = []
    async def collect(results):
        settled.extend(results)
    await execute_tool_calls(
        registry,
        [ToolCallRequest(id="audit-call", name="audit_probe", arguments={})],
        concurrent=False,
        external_lookup_counts={},
        workspace_violation_counts={},
        hook=hook,
        context=AgentHookContext(iteration=0, messages=[]),
        on_settled=collect,
    )
    return settled
"""


def test_native_runner_prepared_path_uses_execution_boundary_not_execute_override():
    real_sdk_probe(
        TOOL_PROBE
        + """
async def scenario():
    registry = ProbeRegistry()
    tool = ProbeTool()
    registry.register(tool)
    settled = await dispatch(registry, AgentHook())
    assert tool.calls == 1
    assert registry.execute_calls == 0
    assert registry.prepared_calls == 1
    assert len(settled) == 1 and settled[0].result == "ok"
    assert settled[0].event["status"] == "ok"
asyncio.run(scenario())
"""
    )


def test_native_hook_isolation_and_explicit_reraise():
    real_sdk_probe(
        TOOL_PROBE
        + """
class StopHook(AgentHook):
    async def before_execute_tool(self, context, tool_call, tool, params):
        raise RuntimeError("audit-only stop")

async def scenario():
    for reraise in (False, True):
        registry = ProbeRegistry()
        tool = ProbeTool()
        registry.register(tool)
        hook = CompositeHook([StopHook(reraise=reraise)])
        if reraise:
            try:
                await dispatch(registry, hook)
            except RuntimeError as error:
                assert str(error) == "audit-only stop"
            else:
                raise AssertionError("reraise hook did not stop dispatch")
            assert tool.calls == 0
        else:
            settled = await dispatch(registry, hook)
            assert tool.calls == 1 and settled[0].event["status"] == "ok"
asyncio.run(scenario())
"""
    )


def test_actual_platform_tool_assembly_without_model_requests():
    real_sdk_probe(
        """
        import asyncio
        import sys
        import tempfile
        from pathlib import Path
        from pydantic import SecretStr
        sys.path.insert(0, str(Path.cwd() / "backend"))
        from app.runtime.configured import ConfiguredNanobotRuntime
        from app.runtime.types import RunRequest, RuntimeConfig

        async def scenario():
            with tempfile.TemporaryDirectory(prefix="agentcore-source-audit-") as tmp:
                root = Path(tmp)
                request = RunRequest(
                    "fixture", "fixture-session", user_id="fixture-owner",
                    config=RuntimeConfig(
                        "audit-tenant", "audit-agent", "custom", "audit-model",
                        base_url="http://127.0.0.1:9/v1",
                        api_key=SecretStr("audit-only-not-a-real-key"),
                    ),
                )
                async with ConfiguredNanobotRuntime(root).adapter(request) as adapter:
                    bot = adapter.bot
                    loop = bot._loop  # Read-only audit, not a production extension.
                    assert set(loop.tools.tool_names) == {
                        "message", "read_session", "search_sessions",
                        "send_session_message", "subagent",
                    }
                    assert adapter.governance is not None
                    assert bot._mcp_provider is None
                    assert loop.max_iterations == 20
        asyncio.run(scenario())
        """
    )


NATIVE_PROBE = """
import asyncio
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from pydantic import SecretStr
sys.path.insert(0, str(Path.cwd() / "backend"))
from app.runtime.configured import sdk_config
from app.runtime.types import RuntimeConfig
from nanobot import Nanobot
from nanobot.agent.loop import AgentLoop
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.goal.assembly import install_goal

@asynccontextmanager
async def native_bot():
    with tempfile.TemporaryDirectory(prefix="agentcore-followup-audit-") as tmp:
        root = Path(tmp)
        config = sdk_config(
            RuntimeConfig(
                "audit-tenant", "audit-agent", "custom", "audit-model",
                base_url="http://127.0.0.1:9/v1",
                api_key=SecretStr("audit-only-not-a-real-key"),
            ),
            workspace=root / "workspace", source=root / "config.json",
        )
        loop = AgentLoop.from_config(config, tool_registry=ToolRegistry(), builtin_assembly=install_goal)
        bot = Nanobot(loop, config=config)
        try:
            yield bot
        finally:
            await bot.aclose()
"""


def test_native_commands_bypass_runner_hooks_without_enabling_shell():
    real_sdk_probe(
        NATIVE_PROBE
        + """
from nanobot.agent.hook import AgentHook
from nanobot.triggers.local_store import LocalTriggerStore

class RejectRunnerHook(AgentHook):
    def __init__(self):
        super().__init__(reraise=True)
        self.calls = 0

    async def before_run(self, context):
        self.calls += 1
        raise RuntimeError("runner would reject this request")

async def scenario():
    async with native_bot() as bot:
        hook = RejectRunnerHook()
        for command, expected in [
            ("/help", "/trigger"),
            ("  /trigger@audit_bot audit-only  ", "Trigger created: audit-only"),
            ("/__shell echo audit-only", "trusted local client"),
        ]:
            result = await bot.run(command, session_key="agentcore:audit-command", hooks=[hook])
            assert not result.error and expected in result.content
        assert hook.calls == 0
        assert not bot._loop.tools.has("exec")
        triggers = LocalTriggerStore(bot._loop.workspace).list_triggers()
        assert len(triggers) == 1 and triggers[0].name == "audit-only"
        assert triggers[0].session_key == "agentcore:audit-command"
        # Direct SDK calls use non-priority dispatch; registration alone does
        # not establish that the restart handler is reachable through this API.
        assert bot._loop.commands.is_priority("/restart")
        assert "/restart" not in bot._loop.commands._exact
asyncio.run(scenario())
"""
    )


def test_dream_tools_are_independent_of_disabled_file_tools():
    real_sdk_probe(
        NATIVE_PROBE
        + """
async def scenario():
    async with native_bot() as bot:
        assert not bot._loop.tools.has("write_file")
        dream_tools = bot._loop.context.memory.build_dream_tools()
        assert dream_tools is not bot._loop.tools
        assert set(dream_tools.tool_names) == {
            "read_file", "edit_file", "write_file", "apply_patch",
        }
        # Only construct the real tools. Do not execute file writes or Dream.
asyncio.run(scenario())
"""
    )


def test_failed_hook_factory_and_ephemeral_defaults_skip_extra_hooks():
    real_sdk_probe(
        TOOL_PROBE
        + """
from nanobot.agent.turn_hooks import AgentTurnHookSpec, build_agent_turn_hook

class StopHook(AgentHook):
    async def before_execute_tool(self, context, tool_call, tool, params):
        raise RuntimeError("audit-only stop")

async def scenario():
    factories = []
    def failed_factory(context):
        factories.append(context.session_key)
        raise RuntimeError("factory construction failed")
    for spec in [
        AgentTurnHookSpec(session_key="audit", registered_hook_factories=[failed_factory]),
        AgentTurnHookSpec(ephemeral=True, registered_hooks=[StopHook(reraise=True)]),
    ]:
        registry, tool = ProbeRegistry(), ProbeTool()
        registry.register(tool)
        settled = await dispatch(registry, build_agent_turn_hook(spec))
        assert tool.calls == 1 and settled[0].event["status"] == "ok"
    assert factories == ["audit"]
    hook = build_agent_turn_hook(AgentTurnHookSpec(
        ephemeral=True, run_extra_hooks_for_ephemeral=True,
        registered_hooks=[StopHook(reraise=True)],
    ))
    registry, tool = ProbeRegistry(), ProbeTool()
    registry.register(tool)
    try:
        await dispatch(registry, hook)
    except RuntimeError as error:
        assert str(error) == "audit-only stop" and tool.calls == 0
    else:
        raise AssertionError("explicit ephemeral hooks were skipped")
asyncio.run(scenario())
"""
    )


def test_generic_tool_proxy_breaks_native_mcp_identity_and_cleanup():
    real_sdk_probe(
        TOOL_PROBE
        + """
from mcp.types import Tool as MCPDefinition
from nanobot.agent.tools.mcp import MCPProvider, MCPToolWrapper, _tool_belongs_to_server
from nanobot.config.schema import MCPServerConfig

class GenericProxy(Tool):
    def __init__(self, wrapped):
        self.wrapped = wrapped

    @property
    def name(self):
        return self.wrapped.name

    @property
    def description(self):
        return self.wrapped.description

    @property
    def parameters(self):
        return self.wrapped.parameters

    async def execute(self, **kwargs):
        return await self.wrapped.execute(**kwargs)

    def __getattr__(self, name):
        return getattr(self.wrapped, name)

async def scenario():
    server = "s" * 80
    raw = MCPToolWrapper(object(), server, MCPDefinition(
        name="probe", inputSchema={"type": "object", "properties": {}},
    ))
    registry = ToolRegistry()
    registry.register(raw)
    provider = MCPProvider({server: MCPServerConfig()}, registry)
    provider._attach_reconnect_handlers([server])
    assert raw._reconnect is not None
    assert _tool_belongs_to_server(raw, raw.name, server)
    raw._reconnect = None
    proxy = GenericProxy(raw)
    registry.register(proxy)
    provider._attach_reconnect_handlers([server])
    assert raw._reconnect is None
    assert not _tool_belongs_to_server(proxy, proxy.name, server)
    await provider.aclose()
    assert registry.has(proxy.name)  # Long names defeat prefix fallback cleanup.
    registry.unregister(proxy.name)
asyncio.run(scenario())
"""
    )


def test_native_history_visibility_does_not_enforce_platform_user_attributes():
    real_sdk_probe(
        """
        import asyncio
        import json
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        from nanobot.agent.tools.context import RequestContext, request_context
        from nanobot.agent.tools.sessions import ReadSessionTool, SearchSessionsTool
        from nanobot.session.manager import Session, SessionManager

        async def scenario():
            with tempfile.TemporaryDirectory(prefix="agentcore-history-audit-") as tmp:
                root = Path(tmp)
                sessions = SessionManager(root / "workspace", sessions_root=root / "sessions")
                caller_key = "agentcore:" + str(uuid4())
                other_key = "agentcore:" + str(uuid4())
                private_key = "private:" + str(uuid4())
                canary = "synthetic-cross-session-" + uuid4().hex
                other = Session(key=other_key, metadata={"platform_user_id": "user-b"})
                other.add_message("user", canary)
                sessions.save(other)
                hidden = Session(key=private_key, metadata={"session_type": "unknown-owner"})
                hidden.add_message("user", canary)
                sessions.save(hidden)
                try:
                    with request_context(RequestContext(
                        channel="cli", chat_id="audit", session_key=caller_key,
                        attributes={"user_id": "user-a", "tenant_id": "audit"},
                    )):
                        result = json.loads(await ReadSessionTool(sessions).execute(session_key=other_key))
                        assert canary in json.dumps(result)
                        matches = json.loads(await SearchSessionsTool(sessions).execute(query=canary))
                        assert {row["session_key"] for row in matches["results"]} == {other_key}
                        blocked = await ReadSessionTool(sessions).execute(session_key=private_key)
                        assert blocked.is_error
                finally:
                    await sessions.state.aclose()
        asyncio.run(scenario())
        """
    )


PROVIDER_PROBE = """
import asyncio
from loguru import logger
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage

logger.disable("nanobot")

class ProbeProvider(LLMProvider):
    def __init__(self):
        super().__init__(provider_name="audit-provider")
        self.calls = 0

    async def chat(self, **kwargs):
        self.calls += 1
        return LLMResponse(content="ok", usage=LLMUsage.reported(input_tokens=10, output_tokens=3))

    def get_default_model(self):
        return "audit-model"
"""


def test_llm_observer_failure_cannot_deny_or_undo_a_model_call():
    real_sdk_probe(
        PROVIDER_PROBE
        + """
async def scenario():
    provider = ProbeProvider()
    observations = []
    def rejecting_observer(record):
        observations.append(record)
        raise RuntimeError("observer cannot enforce this policy")
    provider.set_llm_call_observer(rejecting_observer)
    result = await provider.chat_with_retry(messages=[{"role": "user", "content": "audit"}])
    assert provider.calls == len(observations) == 1
    assert result.content == "ok" and result.finish_reason == "stop"
    assert result.usage.total_tokens == 13
    await provider.aclose()
asyncio.run(scenario())
"""
    )


def test_native_retry_is_more_than_one_runner_model_request():
    real_sdk_probe(
        PROVIDER_PROBE
        + """
from nanobot.agent.hook import AgentHook
from nanobot.agent.runner import AgentRunner, AgentRunSpec
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.utils.llm_runtime import LLMRuntime

class RetryProvider(ProbeProvider):
    _CHAT_RETRY_DELAYS = (0,)
    async def chat(self, **kwargs):
        if self.calls == 0:
            self.calls += 1
            return LLMResponse(content="temporarily unavailable", finish_reason="error",
                               error_kind="connection", error_should_retry=True)
        return await super().chat(**kwargs)

class RequestCounter(AgentHook):
    def __init__(self):
        super().__init__()
        self.calls = 0
    async def before_model_request(self):
        self.calls += 1

async def scenario():
    provider, hook, records = RetryProvider(), RequestCounter(), []
    provider.set_llm_call_observer(records.append)
    async def no_summary(*args, **kwargs):
        raise AssertionError("this small request must not need compaction")
    try:
        result = await AgentRunner().run(AgentRunSpec(
            initial_messages=[{"role": "user", "content": "audit"}],
            tools=ToolRegistry(),
            runtime=LLMRuntime.capture(provider, "audit-model", context_window_tokens=8192),
            max_iterations=1, max_tool_result_chars=1024, hook=hook,
            consolidate_history=no_summary,
        ))
        assert result.final_content == "ok"
        assert hook.calls == 1 and provider.calls == len(records) == 2
        assert [record.finish_reason for record in records] == ["error", "stop"]
    finally:
        await provider.aclose()
asyncio.run(scenario())
"""
    )


def test_provider_control_like_errors_are_converted_without_an_explicit_protocol():
    real_sdk_probe(
        PROVIDER_PROBE
        + """
from nanobot.providers.fallback_provider import FallbackProvider

class ControlLikeError(RuntimeError):
    pass

class RaisingProvider(ProbeProvider):
    async def chat(self, **kwargs):
        self.calls += 1
        raise ControlLikeError("audit-denied")

async def scenario():
    provider = RaisingProvider()
    result = await provider.chat_with_retry(messages=[{"role": "user", "content": "audit"}])
    assert provider.calls == 1 and result.finish_reason == "error"
    async def call(current, kwargs):
        raise ControlLikeError("audit-denied")
    result, error = await FallbackProvider._call_provider(call, provider, {})
    assert result.finish_reason == "error" and isinstance(error, ControlLikeError)
    await provider.aclose()
asyncio.run(scenario())
"""
    )


def test_dream_command_schedules_outside_loop_background_tracking():
    real_sdk_probe(
        """
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        from nanobot.bus.events import InboundMessage
        from nanobot.command.builtin import cmd_dream
        from nanobot.command.router import CommandContext

        async def scenario():
            loop = SimpleNamespace(_background_tasks=set())
            captured = []
            def capture(coro):
                captured.append(coro.cr_code.co_name)
                coro.close()  # Verify ownership without executing Dream or a model.
                return SimpleNamespace()
            ctx = CommandContext(
                msg=InboundMessage(channel="cli", sender_id="audit", chat_id="audit", content="/dream"),
                session=None, key="agentcore:audit", raw="/dream", loop=loop,
            )
            with patch("nanobot.command.builtin.asyncio.create_task", side_effect=capture):
                response = await cmd_dream(ctx)
            assert response.content == "Dreaming..."
            assert captured == ["_run_dream"] and not loop._background_tasks
        asyncio.run(scenario())
        """
    )


def test_bot_close_waits_for_tracked_background_work_without_its_own_deadline():
    real_sdk_probe(
        NATIVE_PROBE
        + """
async def scenario():
    async with native_bot() as bot:
        started, release = asyncio.Event(), asyncio.Event()
        async def background():
            started.set()
            await release.wait()
        bot._loop.schedule_background(background())
        await started.wait()
        closing = asyncio.create_task(bot.aclose())
        try:
            done, _ = await asyncio.wait({closing}, timeout=0.05)
            assert not done and bot._loop._background_tasks
        finally:
            release.set()
            await asyncio.wait_for(closing, timeout=3)
        assert not bot._loop._background_tasks
asyncio.run(scenario())
"""
    )


def test_sdk_tool_started_precedes_admission_and_does_not_prove_execution():
    real_sdk_probe(
        TOOL_PROBE
        + """
from nanobot.sdk.streaming import SDKStreamEmitter, SDKStreamingHook

async def scenario():
    queue = asyncio.Queue(maxsize=4)
    emitter = SDKStreamEmitter(queue)
    streaming = SDKStreamingHook(emitter)
    registry, tool = ProbeRegistry(), ProbeTool()
    registry.register(tool)
    context = AgentHookContext(iteration=0, messages=[], tool_calls=[
        ToolCallRequest(id="planned-call", name="audit_probe", arguments={}),
        ToolCallRequest(id="missing-call", name="not_registered", arguments={}),
    ])
    await streaming.before_execute_tools(context)
    planned, missing = queue.get_nowait(), queue.get_nowait()
    assert planned.type == missing.type == "tool.started"
    assert missing.name == "not_registered" and not registry.has(missing.name)
    assert tool.calls == 0 and registry.execute_calls == 0
    await emitter.close()
asyncio.run(scenario())
"""
    )
