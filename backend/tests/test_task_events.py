"""Task 3.4 persistence, authorization and browser reconnect acceptance."""

import asyncio
import json
import os
import socket
from contextlib import aclosing
from datetime import timedelta
from pathlib import Path
from time import time

import pytest
import uvicorn
from app import main
from app.auth import Identity
from app.db.schema import Membership
from app.db.task_schema import TaskCheckpoint, TaskEvent
from app.runtime.types import RunEvent
from app.tasks import events, worker
from app.tasks.dispatch import RunMessage
from app.tasks.repository import TEXT_EVENT_CHARS, RunTarget, TaskRepository
from app.tasks.service import project_action
from app.tasks.state import TaskAction, TaskConflict
from sqlalchemy import delete, select, update
from test_database_mysql import database_factory as _database_factory
from test_task_schema_mysql import new_id
from test_task_submission_mysql import MODEL_KEY, SIGNING_KEY, submit
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


def sse_path(task_id):
    return f"/api/v1/tasks/{task_id}/events"


def frames(body):
    result = []
    for frame in body.split("\n\n"):
        lines = frame.splitlines()
        if lines and lines[0].startswith("id: "):
            data = json.loads(lines[2].removeprefix("data: "))
            assert data["seq"] == lines[0].removeprefix("id: ")
            assert data["type"] == lines[1].removeprefix("event: ")
            result.append(data)
    return result


async def read_events(platform, task_id, *, cursor=None, role="owner"):
    headers = platform.headers[role].copy()
    if cursor is not None:
        headers["Last-Event-ID"] = cursor
    return await platform.client.get(sse_path(task_id), headers=headers)


async def claim(platform, task_id):
    target = RunTarget(platform.graph["tenant_id"], task_id, 1)
    worker_id = new_id()
    async with platform.sessions.begin() as db:
        repo = TaskRepository(db)
        run = await repo.claim(
            target,
            worker_id=worker_id,
            lease=timedelta(seconds=60),
            run_timeout=timedelta(seconds=50),
        )
        assert run is not None
    return target, worker_id


@pytest.mark.asyncio
async def test_cursor_authorization_and_pruned_prefix(task_platform):
    async with task_platform() as platform:
        accepted = (await submit(platform, new_id())).json()
        task_id = accepted["task_id"]
        target, worker_id = await claim(platform, task_id)
        async with platform.sessions.begin() as db:
            await project_action(db, target, TaskAction.SUCCEED, worker_id=worker_id)

        for role in ("peer", "stranger"):
            assert (
                await read_events(platform, task_id, role=role, cursor="invalid")
            ).status_code == 404
        anonymous = await platform.client.get(sse_path(task_id))
        assert anonymous.status_code == 401
        for cursor in ("-1", "bad", "", "4", "9" * 21, "18446744073709551616"):
            invalid = await read_events(platform, task_id, cursor=cursor)
            assert invalid.status_code == 422

        history = await read_events(platform, task_id)
        assert "no-store" in history.headers["cache-control"]
        assert history.headers["x-accel-buffering"] == "no"
        assert [event["seq"] for event in frames(history.text)] == ["1", "2", "3"]
        assert (await read_events(platform, task_id, cursor="3")).status_code == 204
        detail = (
            await platform.client.get(
                f"/api/v1/tasks/{task_id}", headers=platform.headers["owner"]
            )
        ).json()
        assert detail["last_event_seq"] == 3 and detail["last_event_id"] == "3"

        async with platform.sessions.begin() as db:
            await db.execute(
                delete(TaskCheckpoint).where(
                    TaskCheckpoint.task_id == task_id, TaskCheckpoint.event_seq == 1
                )
            )
            await db.execute(
                delete(TaskEvent).where(
                    TaskEvent.task_id == task_id, TaskEvent.seq == 1
                )
            )
        expired = await read_events(platform, task_id, cursor="0")
        assert expired.status_code == 410
        assert expired.json()["detail"] == {
            "code": "event_cursor_expired",
            "min_available_id": "2",
            "last_event_id": "3",
        }
        retained = await read_events(platform, task_id, cursor="1")
        assert [event["seq"] for event in frames(retained.text)] == ["2", "3"]


@pytest.mark.asyncio
async def test_batch_bounds_pagination_and_fencing(task_platform, monkeypatch):
    monkeypatch.setattr(events, "_BATCH_SIZE", 2)
    async with task_platform() as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        target, worker_id = await claim(platform, task_id)
        async with platform.sessions.begin() as db:
            repo = TaskRepository(db)
            with pytest.raises(TaskConflict):
                await repo.append_text(target, worker_id=worker_id, delta="too early")
            await repo.mark_external_start(target, worker_id=worker_id)
            with pytest.raises(TaskConflict):
                await repo.append_text(target, worker_id=new_id(), delta="wrong worker")
            with pytest.raises(ValueError, match="bounds"):
                await repo.append_text(
                    target, worker_id=worker_id, delta="x" * (TEXT_EVENT_CHARS * 16 + 1)
                )

        text = "\r\nevent: fake\n你好🌍" * 1000
        writer = events.TaskTextWriter(
            platform.sessions, target, worker_id, frozenset()
        )
        await writer.push(text)
        await writer.finish(completed=True)
        async with platform.sessions.begin() as db:
            await project_action(db, target, TaskAction.SUCCEED, worker_id=worker_id)
        async with platform.sessions.begin() as db:
            with pytest.raises(TaskConflict):
                await TaskRepository(db).append_text(
                    target, worker_id=worker_id, delta="after terminal"
                )

        response = await read_events(platform, task_id, cursor="2")
        streamed = frames(response.text)
        chunks = [
            event["data"]["delta"]
            for event in streamed
            if event["type"] == "text.delta"
        ]
        assert "".join(chunks) == text
        assert len(chunks) > 2 and all(
            len(chunk) <= TEXT_EVENT_CHARS for chunk in chunks
        )
        assert [event["seq"] for event in streamed] == list(
            map(str, range(3, 4 + len(chunks)))
        )
        assert streamed[-1]["type"] == "task.succeeded"
        assert "\nevent: fake\n" not in response.text


@pytest.mark.asyncio
async def test_idle_stream_heartbeat_session_close_and_revocation(
    task_platform, monkeypatch
):
    monkeypatch.setattr(events, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(events, "HEARTBEAT_INTERVAL", 0.02)
    monkeypatch.setattr(events, "CONNECTION_LIMIT", 0.3)
    async with task_platform() as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        idle = await read_events(platform, task_id, cursor="1")
        assert idle.status_code == 200 and idle.text.startswith(": ping\n\n")
        assert "id:" not in idle.text
        identity = Identity(
            platform.graph["user_id"], platform.graph["tenant_id"], "member"
        )
        async with aclosing(
            events.task_event_stream(
                platform.sessions, identity, task_id, 0, expires_at=int(time()) - 1
            )
        ) as expired:
            assert [event async for event in expired] == []
        async with aclosing(
            events.task_event_stream(
                platform.sessions, identity, task_id, 0, expires_at=int(time()) + 60
            )
        ) as stream:
            assert (await anext(stream)).startswith("id: 1\n")
            assert platform.sessions.kw["bind"].pool.checkedout() == 0
            async with platform.sessions.begin() as db:
                await db.execute(
                    update(Membership)
                    .where(
                        Membership.user_id == identity.user_id,
                        Membership.tenant_id == identity.tenant_id,
                    )
                    .values(status="inactive")
                )
            assert [event async for event in stream] == []
        assert (await read_events(platform, task_id)).status_code == 401


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_BROWSER_TEST") != "1",
    reason="Requires Playwright Chromium",
)
async def test_browser_disconnect_replays_and_worker_commits_independently(
    task_platform, monkeypatch
):
    monkeypatch.setattr(events, "POLL_INTERVAL", 0.015)
    monkeypatch.setattr(events, "_FLUSH_INTERVAL", 0.025)
    allow_replay = asyncio.Event()
    allow_final = asyncio.Event()
    terminal_staged = asyncio.Event()
    allow_commit = asyncio.Event()

    class Runtime:
        secrets = frozenset()

        async def stream(self, request):
            def event(kind, data=None):
                return RunEvent(kind, request.run_id, request.session_id, data or {})

            yield event("run.started")
            yield event(
                "text.delta",
                {
                    "delta": "前缀🌍\r\n" + MODEL_KEY[:10],
                    "metadata": "private-metadata",
                },
            )
            await allow_replay.wait()
            yield event("reasoning.delta", {"delta": "private-reasoning"})
            yield event("tool.started", {"arguments": "private-tool-arguments"})
            yield event("text.delta", {"delta": MODEL_KEY[10:] + "第二段"})
            await allow_final.wait()
            yield event("text.delta", {"delta": "尾段"})
            yield event("run.completed", {"content": "最终回答 " + MODEL_KEY})

    original = worker.project_action

    async def pause_commit(db, target, action, **kwargs):
        result = await original(db, target, action, **kwargs)
        if action == TaskAction.SUCCEED:
            terminal_staged.set()
            await allow_commit.wait()
        return result

    async with task_platform() as platform:
        monkeypatch.setattr(worker, "project_action", pause_commit)
        accepted = (await submit(platform, new_id())).json()
        task_id = accepted["task_id"]

        async def detail():
            response = await platform.client.get(
                f"/api/v1/tasks/{task_id}", headers=platform.headers["owner"]
            )
            assert response.status_code == 200
            return response.json()

        executor = worker.TaskExecutor(
            platform.sessions, Runtime(), platform.settings, platform.vault, SIGNING_KEY
        )
        running = asyncio.create_task(
            executor.execute(
                RunMessage(
                    version=1,
                    tenant_id=platform.graph["tenant_id"],
                    task_id=task_id,
                    generation=1,
                )
            )
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(main.app, lifespan="off", log_level="error", ws="none")
        )
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        process = None
        try:
            async with asyncio.timeout(12):
                while not server.started:
                    if serving.done():
                        await serving
                    await asyncio.sleep(0.01)
                process = await asyncio.create_subprocess_exec(
                    "node",
                    str(ROOT / "frontend/tests/task-events-browser.mjs"),
                    f"http://127.0.0.1:{port}",
                    task_id,
                    platform.headers["owner"]["Authorization"],
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                first_line = await process.stdout.readline()
                assert first_line == b"DISCONNECTED\n", (
                    await process.stderr.read() if not first_line else first_line
                )
                assert not running.done() and (await detail())["status"] == "running"
                allow_replay.set()
                while (await detail())["last_event_id"] != "4":
                    await asyncio.sleep(0.01)
                process.stdin.write(b"resume\n")
                await process.stdin.drain()
                assert await process.stdout.readline() == b"REPLAYED\n"
                allow_final.set()
                await terminal_staged.wait()
                assert (await detail())["last_event_id"] == "5" and (await detail())[
                    "status"
                ] == "running"
                allow_commit.set()
                stdout, stderr = await process.communicate()
                assert process.returncode == 0 and b"DONE" in stdout, stderr.decode()
                await running
            replay = await read_events(platform, task_id)
            assert [event["seq"] for event in frames(replay.text)] == list(
                map(str, range(1, 7))
            )
            assert (await read_events(platform, task_id, cursor="6")).status_code == 204
            for secret in (
                MODEL_KEY,
                "private-reasoning",
                "private-tool-arguments",
                "private-metadata",
            ):
                assert secret not in replay.text
                async with platform.sessions() as db:
                    payloads = await db.scalars(
                        select(TaskEvent.payload).where(TaskEvent.task_id == task_id)
                    )
                    assert all(secret not in str(payload) for payload in payloads)
        finally:
            allow_commit.set()
            if not running.done():
                running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=5)
            sock.close()
