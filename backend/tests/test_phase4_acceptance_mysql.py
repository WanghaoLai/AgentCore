"""Cross-module acceptance of authorization changes at real MySQL boundaries."""

import asyncio
import json
import os

import pytest
from app.db.schema import ChatSession, Membership, Message
from app.db.session_lifecycle import SessionDeletion
from app.db.task_schema import Task
from app.harness import HarnessConfig
from app.main import app
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.lifecycle_storage import ChatStorage
from app.runtime.types import RunEvent
from app.tasks.inspection import storage_dry_run
from app.tasks.state import TaskConflict
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from sqlalchemy import event, select, update
from test_task_delivery_integration import task_status
from test_task_events import frames, read_events
from test_task_lifecycle_integration import executor_for, incoming
from test_task_recovery import expire_lease, relay_for
from test_task_review_mysql import close_review, deliveries, pending_review
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import ARGS, CAPABILITY, receipts, retry

database_factory = _database_factory
task_platform = _task_platform
pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
        reason="Requires disposable MySQL",
    ),
    pytest.mark.asyncio,
]


async def set_member(platform, **values):
    async with platform.sessions.begin() as db:
        await db.execute(
            update(Membership)
            .where(
                Membership.tenant_id == platform.graph["tenant_id"],
                Membership.user_id == platform.graph["user_id"],
            )
            .values(**values)
        )


async def create_chat_session(platform):
    response = await platform.client.post(
        "/api/v1/sessions",
        headers=platform.headers["owner"],
        json={"agent_id": platform.graph["agent_id"]},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize("path", ["/api/v1/chat", "/api/v1/chat/stream"])
@pytest.mark.parametrize("revoke_at", ["queued", "before_tool", "before_next_model"])
async def test_chat_revocation_fences_queued_and_native_tool_work(
    task_platform, monkeypatch, path, revoke_at
):
    async with task_platform(harness=HarnessConfig(enabled=False)) as platform:
        session_id = await create_chat_session(platform)
        scope = ChatStorage(
            platform.settings.data_dir,
            platform.graph["tenant_id"],
            platform.graph["agent_id"],
            platform.graph["user_id"],
            session_id,
        )
        model_calls, tool_calls = [], []

        class Provider(LLMProvider):
            def get_default_model(self):
                return "fixture"

            async def chat(self, messages, tools=None, **kwargs):
                model_calls.append(1)
                assert any(tool["function"]["name"] == "message" for tool in tools)
                if revoke_at == "before_tool":
                    await set_member(platform, status="inactive")
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCallRequest(
                            id="fixture-chat",
                            name="message",
                            arguments={"content": "controlled no-op"},
                        )
                    ],
                )

        async def record_tool(self, **params):
            tool_calls.append(1)
            if revoke_at == "before_next_model":
                await set_member(platform, status="inactive")
            return "fixture"

        monkeypatch.setattr(MessageTool, "execute", record_tool)
        monkeypatch.setattr(
            factory, "make_provider", lambda *_: Provider(provider_name="openai")
        )
        monkeypatch.setitem(
            app.state._state,
            "runtime",
            ConfiguredNanobotRuntime(
                platform.settings.data_dir, harness=platform.settings.harness
            ),
        )
        post = platform.client.post(
            path,
            headers=platform.headers["owner"],
            json={"session_id": session_id, "message": "controlled input"},
        )
        if revoke_at == "queued":
            with scope.workspace_lock():
                pending = asyncio.create_task(post)
                try:
                    async with asyncio.timeout(5):
                        while True:
                            async with platform.sessions() as db:
                                streaming = await db.scalar(
                                    select(Message.id).where(
                                        Message.session_id == session_id,
                                        Message.status == "streaming",
                                    )
                                )
                            if streaming:
                                break
                            await asyncio.sleep(0.01)
                    await set_member(platform, status="inactive")
                except BaseException:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    raise
            response = await asyncio.wait_for(pending, timeout=5)
            assert not platform.settings.data_dir.joinpath(*scope.parts).exists()
        else:
            response = await post
        if path.endswith("/stream"):
            assert response.status_code == 200
            events = [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]
            assert events[-1]["type"] == "run.failed"
            assert events[-1]["data"]["code"] == "worker_unavailable"
            assert not any(event["type"] == "run.completed" for event in events)
        else:
            assert response.status_code == 502
        assert len(model_calls) == (revoke_at != "queued")
        assert len(tool_calls) == (revoke_at == "before_next_model")
        async with platform.sessions() as db:
            projection = await db.scalar(
                select(Message).where(
                    Message.session_id == session_id, Message.role == "assistant"
                )
            )
            assert (
                projection.status == "failed"
                and projection.error_code == "worker_unavailable"
            )


async def test_revoked_owned_run_settles_receipt_then_fences_new_work_and_preserves_review(
    task_platform,
):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        task_id = str(message.task_id)
        effects = []

        class Runtime:
            secrets = frozenset()

            async def stream(self, request):
                async def admitted(_):
                    effects.append("admitted")
                    await set_member(platform, role_code="viewer")
                    return "known read-only outcome"

                async def denied(_):
                    effects.append("denied")
                    return "fixture"

                await request.model_admission()
                assert (
                    await request.tool_execution(
                        CAPABILITY, ARGS, "before", admitted, read_only=True
                    )
                    == "known read-only outcome"
                )
                with pytest.raises(ToolExecutionAborted):
                    await request.tool_execution(
                        CAPABILITY, ARGS, "after", denied, read_only=True
                    )
                with pytest.raises(TaskConflict):
                    await request.model_admission()
                yield RunEvent.failed(request)

        await executor_for(platform, Runtime()).execute(message)
        [execution] = await receipts(platform, message)
        assert execution.state == "succeeded" and effects == ["admitted"]
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        detail = await task_status(platform, task_id)
        assert detail["status"] == "needs_review" and detail["reviews"] == []
        assert (await retry(platform, message, run_id)).status_code == 403
        assert (await close_review(platform, message, run_id)).status_code == 403
        await set_member(platform, role_code="member")
        assert (await retry(platform, message, run_id)).status_code == 409
        assert (await close_review(platform, message, run_id)).status_code == 200
        [closed] = frames(
            (await read_events(platform, task_id, cursor=detail["last_event_id"])).text
        )
        assert closed["type"] == "task.review_closed"
        report = await storage_dry_run(
            platform.sessions, platform.settings.data_dir, 30
        )
        assert report["run_storage"]["protected"] == 1
        assert await deliveries(platform, task_id) == [(1, "closed")]


@pytest.mark.parametrize("action", ["close", "retry", "delete"])
async def test_write_request_rechecks_role_after_waiting_for_row_lock(
    task_platform, action
):
    async with task_platform() as platform:
        if action == "delete":
            session_id = await create_chat_session(platform)
            row = ChatSession
            row_id = session_id
            request = platform.client.delete(
                f"/api/v1/sessions/{session_id}", headers=platform.headers["owner"]
            )
        else:
            message, run_id = await pending_review(platform)
            row = Task
            row_id = str(message.task_id)
            operation = close_review if action == "close" else retry
            request = operation(platform, message, run_id)
        about_to_lock = asyncio.Event()
        async with platform.sessions.begin() as lock_db:
            assert (await lock_db.get(row, row_id, with_for_update=True)) is not None
            engine = lock_db.bind.sync_engine

            def mark_lock_attempt(_conn, _cursor, statement, _params, _context, _many):
                if (
                    f"FROM {row.__table__.name} " in statement.replace("\n", " ")
                    and "FOR UPDATE" in statement
                ):
                    about_to_lock.set()

            event.listen(engine, "before_cursor_execute", mark_lock_attempt)
            pending = asyncio.create_task(request)
            try:
                await asyncio.wait_for(about_to_lock.wait(), timeout=5)
                await set_member(platform, role_code="viewer")
                assert not pending.done()
            except BaseException:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
                raise
            finally:
                event.remove(engine, "before_cursor_execute", mark_lock_attempt)
        response = await asyncio.wait_for(pending, timeout=5)
        assert response.status_code == 403
        if action == "delete":
            async with platform.sessions() as db:
                assert await db.get(ChatSession, session_id) is not None
                assert await db.get(SessionDeletion, session_id) is None
        else:
            detail = await task_status(platform, row_id)
            assert detail["status"] == "needs_review" and detail["reviews"] == []
            assert await deliveries(platform, row_id) == [(1, "closed")]
