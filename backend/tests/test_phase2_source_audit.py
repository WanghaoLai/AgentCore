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
    assert len({item[0] for item in ANCHORS}) == len(ANCHORS) >= 80
    tasks = re.findall(r"^### Task (2\.\d+)：", DESIGN.read_text(), re.MULTILINE)
    assert tasks == [f"2.{number}" for number in range(1, 13)]


@pytest.mark.parametrize("document", [AUDIT, DESIGN], ids=lambda p: p.name)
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
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(program)],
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


def test_native_runner_dispatches_prepared_tool_directly():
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
        from app.runtime.configured import build_bot
        from app.runtime.types import RuntimeConfig

        async def scenario():
            with tempfile.TemporaryDirectory(prefix="agentcore-source-audit-") as tmp:
                root = Path(tmp)
                bot = build_bot(
                    RuntimeConfig(
                        "audit-tenant", "audit-agent", "custom", "audit-model",
                        base_url="http://127.0.0.1:9/v1",
                        api_key=SecretStr("audit-only-not-a-real-key"),
                    ),
                    root / "workspace", root / "config.json",
                )
                try:
                    loop = bot._loop  # Read-only audit, not a production extension.
                    assert set(loop.tools.tool_names) == {
                        "create_goal", "message", "read_session", "search_sessions",
                        "send_session_message", "subagent", "update_goal",
                    }
                    child_tools = loop.subagents._build_tools()
                    assert child_tools is not loop.tools
                    assert child_tools.tool_names == []
                    assert bot._mcp_provider is None
                    assert loop.max_iterations == 20
                finally:
                    await bot.aclose()
        asyncio.run(scenario())
        """
    )
