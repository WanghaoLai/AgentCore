"""Task center API and real browser acceptance."""

import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import uvicorn
from app import main
from app.auth import hash_password
from app.db.schema import User
from app.db.task_schema import Task
from app.runtime.types import RunEvent
from app.tasks import events
from app.tasks.dispatch import Relay, RunMessage, queue_client
from app.tasks.repository import TaskRepository
from app.tasks.service import project_action
from app.tasks.state import TaskAction, TaskReason
from sqlalchemy import update
from test_task_delivery_integration import config, run_burst, task_status
from test_task_delivery_integration import redis_process as _redis_process
from test_task_lifecycle_integration import ROOT, executor_for
from test_task_recovery import claim
from test_task_review_mysql import pending_review
from test_task_schema_mysql import new_id
from test_task_submission_mysql import MODEL_KEY, SIGNING_KEY, submit
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
redis_process = _redis_process
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


@asynccontextmanager
async def serving(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            lifespan="off",
            log_level="error",
            ws="none",
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
        yield url
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5)
        sock.close()


@pytest.mark.asyncio
async def test_task_list_pages_and_filters_only_the_authenticated_owner(task_platform):
    async with task_platform() as platform:
        ids = [
            (
                await submit(platform, new_id(), message=f"List record {n} {MODEL_KEY}")
            ).json()["task_id"]
            for n in range(4)
        ]
        async with platform.sessions.begin() as db:
            # Tie timestamps to exercise the secondary id order.
            await db.execute(
                update(Task).values(created_at=datetime(2026, 1, 1, tzinfo=UTC))
            )
        headers = platform.headers["owner"]
        first = await platform.client.get(
            "/api/v1/tasks", params={"limit": 2}, headers=headers
        )
        page = first.json()
        assert first.headers["cache-control"] == "no-store"
        assert MODEL_KEY not in first.text and "input_ciphertext" not in first.text
        assert [item["task_id"] for item in page["items"]] == sorted(ids, reverse=True)[
            :2
        ]
        second = (
            await platform.client.get(
                "/api/v1/tasks",
                params={"limit": 2, "cursor": page["next_cursor"]},
                headers=headers,
            )
        ).json()
        assert [item["task_id"] for item in second["items"]] == sorted(
            ids, reverse=True
        )[2:]
        assert second["next_cursor"] is None
        assert (
            await platform.client.get(
                "/api/v1/tasks", params={"status": "failed"}, headers=headers
            )
        ).json()["items"] == []
        for role in ("peer", "stranger", "viewer"):
            other = platform.headers[role]
            assert (await platform.client.get("/api/v1/tasks", headers=other)).json()[
                "items"
            ] == []
            assert (
                await platform.client.get(
                    "/api/v1/tasks",
                    params={"cursor": page["next_cursor"]},
                    headers=other,
                )
            ).status_code == 404


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_BROWSER_TEST") != "1"
    or os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires Chromium and private Redis",
)
async def test_task_center_browser_replays_controls_and_recovers_login(
    task_platform, monkeypatch, redis_process
):
    redis_process.start()
    result_ready = asyncio.Event()
    monkeypatch.setattr(events, "POLL_INTERVAL", 0.035)
    monkeypatch.setattr(events, "_FLUSH_INTERVAL", 0.035)
    password = "task browser example password 123!"

    class Runtime:
        secrets = frozenset()

        async def stream(self, request):
            def event(kind, payload):
                return RunEvent(kind, request.run_id, request.session_id, payload)

            yield event("run.started", {"trace_id": "a" * 32})

            async def read_fixture(_invocation):
                return "test knowledge result"

            await request.tool_execution(
                ("fixture:browser_read", "a" * 64),
                {},
                "browser-fixture-call",
                read_fixture,
                read_only=True,
            )
            yield event("text.delta", {"delta": "可重放的执行输出"})
            await result_ready.wait()
            yield event("run.completed", {"content": "MySQL 已提交的最终回答"})

    async with task_platform(**config(redis_process)) as platform:
        owner = platform.graph["user_id"]
        viewer = (
            await platform.client.get(
                "/api/v1/users/me", headers=platform.headers["viewer"]
            )
        ).json()["id"]
        password_hash = await hash_password(password)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(User)
                .where(User.id.in_((owner, viewer)))
                .values(password_hash=password_hash)
            )
        pending = (await submit(platform, new_id(), message="取消目标")).json()
        review, reviewed_run_id = await pending_review(platform)
        retry = (await submit(platform, new_id(), message="恢复目标")).json()
        message = RunMessage(
            version=1,
            tenant_id=platform.graph["tenant_id"],
            task_id=retry["task_id"],
            generation=1,
        )
        original = await claim(platform, message)
        async with platform.sessions.begin() as db:
            await TaskRepository(db).mark_external_start(
                message.target, worker_id="test-worker"
            )
            await project_action(
                db,
                message.target,
                TaskAction.INTERRUPT,
                worker_id="test-worker",
                interrupt_reason=TaskReason.WORKER_SHUTDOWN,
            )
        expired = jwt.encode(
            {
                "sub": owner,
                "tenant": platform.graph["tenant_id"],
                "iat": datetime.now(UTC) - timedelta(minutes=2),
                "exp": datetime.now(UTC) - timedelta(minutes=1),
                "iss": "agentcore",
                "aud": "agentcore-local",
            },
            SIGNING_KEY,
            algorithm="HS256",
        )

        redis = queue_client(platform.settings)
        process = worker = None
        try:
            async with serving(main.app) as url:
                process = await asyncio.create_subprocess_exec(
                    "node",
                    str(ROOT / "frontend/tests/task-browser.mjs"),
                    url,
                    f"{owner}@test.invalid",
                    f"{viewer}@test.invalid",
                    retry["task_id"],
                    platform.graph["agent_id"],
                    str(review.task_id),
                    env={
                        **os.environ,
                        "AGENTCORE_BROWSER_PASSWORD": password,
                        "AGENTCORE_EXPIRED_TOKEN": expired,
                    },
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                async with asyncio.timeout(35):
                    submitted = await process.stdout.readline()
                    assert submitted.startswith(b"SUBMITTED "), (
                        await process.stderr.read()
                    )
                    task_id = json.loads(submitted.split(b" ", 1)[1])
                    relay = Relay(platform.sessions, redis, platform.settings)
                    await relay.tick()
                    worker = asyncio.create_task(
                        run_burst(platform, executor_for(platform, Runtime()))
                    )
                    marker = await process.stdout.readline()
                    assert marker == b"REPLAYED\n", await process.stderr.read()
                    result_ready.set()
                    await worker
                    stdout, stderr = await process.communicate()
                    assert process.returncode == 0, (stdout + stderr).decode()
                assert (await task_status(platform, pending["task_id"]))[
                    "status"
                ] == "cancelled"
                recovered = await task_status(platform, retry["task_id"])
                assert recovered["generation"] == 2 and recovered["status"] == "queued"
                assert recovered["runs"][1]["retry_of_run_id"] == original.id
                closed = await task_status(platform, str(review.task_id))
                assert closed["status"] == "failed" and closed["generation"] == 1
                assert closed["reviews"][0]["run_id"] == reviewed_run_id
                completed = await task_status(platform, task_id)
                assert completed["status"] == "succeeded"
        finally:
            result_ready.set()
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            if worker is not None and not worker.done():
                await asyncio.gather(worker, return_exceptions=True)
            await redis.aclose(close_connection_pool=True)
