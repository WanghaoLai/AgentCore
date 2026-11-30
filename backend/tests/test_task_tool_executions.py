"""MySQL receipts, controlled remote effects and native MCP recovery."""

import asyncio
import json
import os
import signal
import sys
from datetime import timedelta

import pytest
from app.auth import Identity
from app.db.task_schema import Task, TaskCheckpoint, ToolExecution
from app.harness import HarnessConfig, current_run_context
from app.harness.managers import MCPManager, MCPServerSpec
from app.main import app
from app.runtime.configured import ConfiguredNanobotRuntime
from app.tasks.repository import TaskRepository
from app.tasks.service import _agent_config, project_action
from app.tasks.state import TaskAction, TaskConflict
from app.tasks.tool_executions import OperationIdentity, ToolLedger
from mcp import ClientSession
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted
from nanobot.agent.tools.subagent import SubagentTool
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from test_task_delivery_integration import FixtureProvider, task_status
from test_task_lifecycle_integration import (
    ROOT,
    event_names,
    executor_for,
    incoming,
    running,
)
from test_task_recovery import claim, expire_lease, relay_for
from test_task_submission_mysql import SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)

OID = "source-account-fixture"
ARGS = {"value": "private-argument-fixture"}
CAPABILITY = ("fixture:trusted_effect", "a" * 64)
RETENTION = timedelta(seconds=90)


def retry(platform, message, run_id, *, role="owner"):
    return platform.client.post(
        f"/api/v1/tasks/{message.task_id}/retry",
        headers=platform.headers[role],
        json={"generation": message.generation, "run_id": run_id},
    )


async def admit(platform, message, ensure_active=lambda: None):
    await claim(platform, message)
    async with platform.sessions.begin() as db:
        await TaskRepository(db).mark_external_start(
            message.target, worker_id="test-worker"
        )
    return ToolLedger(
        platform.sessions, message.target, "test-worker", SIGNING_KEY, ensure_active
    )


async def receipts(platform, message):
    async with platform.sessions() as db:
        return (
            await db.scalars(
                select(ToolExecution)
                .where(ToolExecution.task_id == str(message.task_id))
                .order_by(ToolExecution.started_at, ToolExecution.id)
            )
        ).all()


@pytest.mark.asyncio
async def test_operation_contract_passes_stable_key_and_deduplicates_effects(
    task_platform,
):
    async with task_platform() as platform:
        message, _ = await incoming(platform)
        ledger = await admit(platform, message)
        op = OperationIdentity(OID, RETENTION)
        remote = {}
        requests = []
        applied = []
        entered, release = asyncio.Event(), asyncio.Event()

        async def issue(invocation):
            key = invocation.operation_key
            requests.append(key)
            entered.set()
            await release.wait()
            if not key or key not in remote:
                applied.append(key)
            return remote.setdefault(key, f"receipt-{len(applied)}")

        first = asyncio.create_task(
            ledger.execute(CAPABILITY, ARGS, "call-1", issue, operation=op)
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            with pytest.raises(ToolExecutionAborted, match="admission"):
                await ledger.execute(CAPABILITY, ARGS, "overlap", issue, operation=op)
        finally:
            release.set()
            original = await first
        with pytest.raises(ToolExecutionAborted, match="admission"):
            await ledger.execute(CAPABILITY, ARGS, "call-1", issue, operation=op)
        with pytest.raises(ToolExecutionAborted, match="admission"):
            await ledger.execute(
                CAPABILITY, {"value": "changed"}, "mismatch", issue, operation=op
            )
        with pytest.raises(ToolExecutionAborted, match="admission"):
            await ledger.execute(
                CAPABILITY,
                ARGS,
                "expired",
                issue,
                operation=OperationIdentity(OID, timedelta(microseconds=1)),
            )
        repeated = await ledger.execute(CAPABILITY, ARGS, "call-2", issue, operation=op)
        separate = await ledger.execute(
            CAPABILITY,
            ARGS,
            "call-3",
            issue,
            operation=OperationIdentity(OID + "-separate", RETENTION),
        )
        assert original == repeated != separate
        assert (
            requests[0] == requests[1]
            and requests[2] != requests[1]
            and len(applied) == 2
        )
        first_row, repeat_row, separate_row = await receipts(platform, message)
        assert repeat_row.operation_owner_id == first_row.id
        assert repeat_row.operation_key == first_row.operation_claim_key
        assert separate_row.operation_claim_key != first_row.operation_claim_key
        assert (
            len({row.arguments_hmac for row in (first_row, repeat_row, separate_row)})
            == 1
        )
        detail = await task_status(platform, str(message.task_id))
        body = json.dumps(detail)
        assert all(
            secret not in body
            for secret in [OID, ARGS["value"], requests[0], "call-1", original]
        )
        assert len(detail["runs"][0]["tool_executions"]) == 3
        async with platform.sessions.begin() as db:
            await db.execute(
                update(ToolExecution)
                .where(ToolExecution.id == first_row.id)
                .values(started_at=first_row.started_at - RETENTION)
            )
        with pytest.raises(ToolExecutionAborted, match="admission"):
            await ledger.execute(CAPABILITY, ARGS, "expired-owner", issue, operation=op)
        assert len(requests) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "effect", "review"),
    [
        ("before_receipt", 0, False),
        ("before_call", 0, True),
        ("response_lost", 1, True),
        ("before_settlement", 1, True),
        ("cancel_after_effect", 1, True),
    ],
)
async def test_fault_windows_gate_effects_and_block_unsafe_retries(
    task_platform, monkeypatch, phase, effect, review
):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        effects = []

        def ensure_active():
            if phase == "before_call":
                raise TaskConflict("local execution stopped")

        ledger = await admit(platform, message, ensure_active)

        async def issue(invocation):
            effects.append(invocation.operation_key)
            if phase == "response_lost":
                raise TimeoutError("private remote outcome")
            if phase == "cancel_after_effect":
                async with platform.sessions.begin() as db:
                    await TaskRepository(db).transition(
                        message.target, TaskAction.CANCEL
                    )
            return "response"

        async def before_start(*args):
            raise OperationalError("fixture MySQL failure", None, OSError())

        async def before_finish(*args):
            raise ToolExecutionAborted("fixture interruption before settlement")

        if phase == "before_receipt":
            monkeypatch.setattr(ledger, "_start", before_start)
        elif phase == "before_settlement":
            monkeypatch.setattr(ledger, "_finish", before_finish)
        with pytest.raises((ToolExecutionAborted, TaskConflict)):
            await ledger.execute(
                CAPABILITY,
                ARGS,
                "effect",
                issue,
                operation=OperationIdentity(OID, RETENTION),
            )
        assert len(effects) == effect
        if not review:
            assert await receipts(platform, message) == []
            assert not any(
                name.startswith("tool.")
                for name in await event_names(platform, message)
            )
            return
        if phase == "before_call":
            await expire_lease(platform, run_id)
            await relay_for(platform).expire()
        else:
            # Also guard a hypothetical completed native response with an unresolved receipt.
            async with platform.sessions.begin() as db:
                await project_action(
                    db,
                    message.target,
                    TaskAction.STOPPED
                    if phase == "cancel_after_effect"
                    else TaskAction.SUCCEED,
                    worker_id="test-worker",
                )
        [row] = await receipts(platform, message)
        assert row.state == "unknown" and row.finished_at is not None
        detail = await task_status(platform, str(message.task_id))
        assert detail["status"] == "needs_review"
        events = await event_names(platform, message)
        assert "tool.execution_started" in events
        assert events[-2:] == ["tool.execution_unknown", "task.needs_review"]
        if phase == "cancel_after_effect":
            assert detail["stop_intent"] == "user_cancelled"
        assert (await retry(platform, message, run_id)).status_code == 409
        assert len(effects) == effect


_EFFECT_CHILD = """
import asyncio, os, sys
from datetime import timedelta
from pathlib import Path
from app.db.async_engine import create_engine, session_factory
from app.db.settings import DatabaseSettings
from app.tasks.dispatch import RunMessage
from app.tasks.tool_executions import OperationIdentity, ToolLedger

name, phase, effects, key, payload = sys.argv[1:]
assert name.startswith("agentcore_test_")

def hold():
    print("FAULT_WINDOW", flush=True)
    import signal
    signal.pause()

async def issue(invocation):
    with Path(effects).open("a") as stream:
        stream.write(invocation.operation_key + "\\n")
        stream.flush()
        os.fsync(stream.fileno())
    if phase == "before_response":
        hold()
    return "verified-remote-response"

async def before_settlement(*args):
    hold()

async def main():
    message = RunMessage.model_validate_json(payload)
    engine = create_engine(DatabaseSettings().model_copy(update={"database": name}))
    ledger = ToolLedger(session_factory(engine), message.target, "test-worker", key,
                        hold if phase == "before_call" else lambda: None)
    if phase == "before_settlement":
        ledger._finish = before_settlement
    try:
        await ledger.execute(("fixture:effect", "a" * 64), {}, "call", issue,
                             operation=OperationIdentity("external-id", timedelta(minutes=1)))
    finally:
        await engine.dispose()

asyncio.run(main())
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase", ["before_call", "before_response", "before_settlement"]
)
async def test_sigkill_with_started_receipt_never_replays_effect(task_platform, phase):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        ledger = await admit(platform, message)
        effects = platform.settings.data_dir / "fixture-remote-effects"
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _EFFECT_CHILD,
            platform.db_name,
            phase,
            str(effects),
            SIGNING_KEY,
            message.model_dump_json(),
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            marker = await asyncio.wait_for(child.stdout.readline(), timeout=8)
            assert marker == b"FAULT_WINDOW\n", (
                await child.stderr.read() if not marker else marker
            )
            [started] = await receipts(platform, message)
            assert started.state == "started"
            child.kill()
            assert await asyncio.wait_for(child.wait(), timeout=5) == -signal.SIGKILL
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        [unknown] = await receipts(platform, message)
        assert unknown.state == "unknown"
        with pytest.raises(ToolExecutionAborted, match="outcome"):
            await ledger._finish(unknown.id, "succeeded")
        assert (await retry(platform, message, run_id)).status_code == 409
        if phase == "before_call":
            assert not effects.exists()
        else:
            assert effects.read_text().splitlines() == [unknown.operation_key]


def configure_knowledge(platform):
    manager = MCPManager(platform.settings.data_dir)
    tenant, agent = platform.graph["tenant_id"], platform.graph["agent_id"]
    rev, source = manager.save(
        tenant,
        0,
        MCPServerSpec(
            name="knowledge",
            transport="knowledge",
            tools=["get_document"],
            prompts=["research"],
        ),
    )
    rev, remote = manager.save(
        tenant,
        rev,
        MCPServerSpec(
            name="unreviewed",
            transport="https",
            url="https://127.0.0.1:9/",
            tools=["get_document"],
        ),
    )
    manager.select(tenant, agent, rev, (remote.id, source.id))
    return source.id


class KnowledgeProvider(LLMProvider):
    def __init__(self, source_id, *, miss=False, before_answer=None):
        super().__init__(provider_name="custom")
        self.expected = f"mcp_{source_id}_get_document"
        self.calls = 0
        self.miss = miss
        self.before_answer = before_answer

    def get_default_model(self):
        return "task-fixture"

    async def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        assert [tool["function"]["name"] for tool in tools] == [self.expected]
        usage = LLMUsage.reported(input_tokens=8, output_tokens=3)
        if self.calls == 1:
            return LLMResponse(
                content=None,
                finish_reason="tool_calls",
                usage=usage,
                tool_calls=[
                    ToolCallRequest(
                        id="private-native-id",
                        name=self.expected,
                        arguments={
                            "document_id": "not-published"
                            if self.miss
                            else "harness-overview"
                        },
                    )
                ],
            )
        if not self.miss:
            assert "knowledge://" in str(messages[-1]["content"])
        if self.before_answer is not None:
            await self.before_answer()
        return LLMResponse(content="knowledge checked", usage=usage)


@pytest.mark.asyncio
@pytest.mark.parametrize("miss", [False, True])
async def test_real_bundled_knowledge_mcp_with_native_reconnect(
    task_platform, monkeypatch, miss
):
    async with task_platform() as platform:
        source = configure_knowledge(platform)
        attempts = []
        actual = ClientSession.call_tool

        async def lose_first_response(session, name, *args, **kwargs):
            response = await actual(session, name, *args, **kwargs)
            attempts.append(session)
            if len(attempts) == 1 and not miss:
                raise RuntimeError("session terminated")
            return response

        monkeypatch.setattr(ClientSession, "call_tool", lose_first_response)
        monkeypatch.setattr(
            factory, "make_provider", lambda *_: KnowledgeProvider(source, miss=miss)
        )
        message, _ = await incoming(platform)
        await executor_for(platform).execute(message)
        detail = await task_status(platform, str(message.task_id))
        assert detail["status"] == "succeeded", detail
        [row] = await receipts(platform, message)
        assert row.capability_id == f"knowledge:{source}:get_document"
        assert row.state == ("failed_known_no_effect" if miss else "succeeded")
        assert len(attempts) == (1 if miss else 2)
        if not miss:
            assert attempts[0] is not attempts[1]
        assert row.operation_key is None
        assert "private-native-id" not in json.dumps(detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["json", "sse", "task"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_platform_entries_share_execution_admission(
    task_platform, monkeypatch, entry, enabled
):
    side_effects, contexts = [], []

    async def record_effect(self, **params):
        side_effects.append(type(self).__name__)
        return "fixture should never run"

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.calls = 0

        def get_default_model(self):
            return "task-fixture"

        async def chat(self, messages, tools=None, **kwargs):
            self.calls += 1
            contexts.append(current_run_context())
            if entry == "task":
                assert not tools
            if self.calls == 1:
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCallRequest(
                            id="fixture-message",
                            name="message",
                            arguments={"content": ARGS["value"], "chat_id": "other"},
                        ),
                        ToolCallRequest(
                            id="fixture-child",
                            name="subagent",
                            arguments={"action": "create", "task": ARGS["value"]},
                        ),
                    ],
                )
            refusals = [m["content"] for m in messages if m["role"] == "tool"]
            assert len(refusals) == 2
            if entry != "task":
                assert all("Tool is not available for this run" in r for r in refusals)
            return LLMResponse(content="safe reply")

    monkeypatch.setattr(MessageTool, "execute", record_effect)
    monkeypatch.setattr(SubagentTool, "execute", record_effect)
    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider())
    async with task_platform(harness=HarnessConfig(enabled=enabled)) as platform:
        runtime = ConfiguredNanobotRuntime(
            platform.settings.data_dir, harness=platform.settings.harness
        )
        monkeypatch.setitem(app.state._state, "runtime", runtime)
        if entry == "task":
            message, run_id = await incoming(platform)
            await executor_for(platform, runtime).execute(message)
            detail = await task_status(platform, str(message.task_id))
            assert detail["status"] == "succeeded"
            assert not await receipts(platform, message)
            assert all(
                (ctx.task_id, ctx.task_generation, ctx.run_id)
                == (str(message.task_id), message.generation, run_id)
                for ctx in contexts
            )
        else:
            response = await platform.client.post(
                "/api/v1/chat/stream" if entry == "sse" else "/api/v1/chat",
                headers=platform.headers["owner"],
                json={"agent_id": platform.graph["agent_id"], "message": "fixture"},
            )
            assert response.status_code == 200 and "safe reply" in response.text
            assert ARGS["value"] not in response.text
            if entry == "sse":
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]
                assert (
                    sum(
                        event["type"] == "harness.decision"
                        and event["data"]["phase"] == "blocked"
                        and event["data"]["reason"] == "policy"
                        for event in events
                    )
                    == 2
                )
            assert all(
                ctx.task_id is None and ctx.task_generation is None for ctx in contexts
            )
        assert not side_effects and len(contexts) == 2
        assert contexts[0] is contexts[1]
        assert (contexts[0].tenant_id, contexts[0].user_id, contexts[0].agent_id) == (
            platform.graph["tenant_id"],
            platform.graph["user_id"],
            platform.graph["agent_id"],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_changed", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
async def test_explicit_retry_requires_pinned_catalog_and_authorization(
    task_platform, monkeypatch, catalog_changed, enabled
):
    async with task_platform(harness=HarnessConfig(enabled=enabled)) as platform:
        source = configure_knowledge(platform)
        reached = asyncio.Event()

        async def pause_final():
            reached.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(
            factory,
            "make_provider",
            lambda *_: KnowledgeProvider(source, before_answer=pause_final),
        )
        message, run_id = await incoming(platform)
        async with running(executor_for(platform), message):
            await asyncio.wait_for(reached.wait(), timeout=7)
        assert (await task_status(platform, str(message.task_id)))[
            "status"
        ] == "needs_review"
        assert (await retry(platform, message, run_id, role="peer")).status_code == 404
        assert (
            await retry(platform, message, run_id, role="stranger")
        ).status_code == 404
        assert (
            await retry(platform, message, run_id, role="viewer")
        ).status_code == 403
        if catalog_changed:
            catalog = MCPManager(platform.settings.data_dir).knowledge_path(
                platform.graph["tenant_id"], source
            )
            catalog.parent.mkdir(parents=True, exist_ok=True)
            catalog.write_text(
                json.dumps(
                    [
                        {
                            "id": "harness-overview",
                            "title": "Revised",
                            "content": "new revision",
                        }
                    ]
                )
            )
            assert (await retry(platform, message, run_id)).status_code == 409
            assert (await task_status(platform, str(message.task_id)))["reviews"] == []
            return
        first, duplicate = await asyncio.gather(
            retry(platform, message, run_id), retry(platform, message, run_id)
        )
        assert first.status_code == duplicate.status_code == 202
        assert first.json() == duplicate.json() and first.json()["generation"] == 2
        monkeypatch.setattr(
            factory, "make_provider", lambda *_: KnowledgeProvider(source)
        )
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, str(message.task_id))
        assert detail["status"] == "succeeded"
        [review] = detail["reviews"]
        assert (review["run_id"], review["decision"], review["result_status"]) == (
            run_id,
            "retry",
            "queued",
        )
        previous, current = await receipts(platform, message)
        assert previous.generation == 1 and current.generation == 2
        assert previous.state == current.state == "succeeded"


@pytest.mark.asyncio
async def test_queued_v1_tasks_keep_model_only_policy(task_platform, monkeypatch):
    async with task_platform() as platform:
        message, _ = await incoming(platform)
        configure_knowledge(platform)
        graph = platform.graph
        async with platform.sessions.begin() as db:
            _, _, _, digest, _ = await _agent_config(
                db,
                Identity(graph["user_id"], graph["tenant_id"], "member"),
                graph["agent_id"],
                platform.vault,
                SIGNING_KEY,
                platform.settings,
                version=1,
            )
            task = await db.get(Task, str(message.task_id))
            task.config_version = 1
            task.config_digest = digest
            await db.execute(
                update(TaskCheckpoint)
                .where(TaskCheckpoint.task_id == task.id)
                .values(config_digest=digest)
            )
        calls = []
        monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
        await executor_for(platform).execute(message)
        assert len(calls) == 1
        detail = await task_status(platform, str(message.task_id))
        assert detail["status"] == "succeeded"
        assert detail["runs"][0]["tool_executions"] == []
