"""Cancellation, lease fencing and process failure against disposable MySQL."""

import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from app.db.schema import Message
from app.db.task_schema import TaskEvent, TaskRun
from app.harness import HarnessConfig
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.types import RunEvent
from app.tasks.dispatch import Relay, RunMessage, queue_client
from app.tasks.repository import TaskRepository
from app.tasks.service import project_action
from app.tasks.state import TaskAction, TaskConflict
from app.tasks.worker import TaskExecutor
from nanobot import Nanobot
from nanobot.providers import factory
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from test_database_mysql import database_factory as _database_factory
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    outbox_for,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_schema_mysql import new_id
from test_task_submission_mysql import SIGNING_KEY, submit
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
redis_process = _redis_process
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


async def incoming(platform):
    response = await submit(platform, new_id())
    assert response.status_code == 202, response.text
    data = response.json()
    details = await task_status(platform, data["task_id"])
    return RunMessage(
        version=1,
        tenant_id=platform.graph["tenant_id"],
        task_id=data["task_id"],
        generation=data["generation"],
    ), details["runs"][0]["id"]


def cancel(platform, message, run_id, *, generation=None, role="owner"):
    return platform.client.post(
        f"/api/v1/tasks/{message.task_id}/cancel",
        headers=platform.headers[role],
        json={
            "generation": message.generation if generation is None else generation,
            "run_id": run_id,
        },
    )


def executor_for(platform, runtime=None):
    native = runtime or ConfiguredNanobotRuntime(
        platform.settings.data_dir,
        harness=platform.settings.harness,
    )
    return TaskExecutor(
        platform.sessions, native, platform.settings, platform.vault, SIGNING_KEY
    )


async def event_names(platform, message):
    async with platform.sessions() as db:
        return (
            await db.scalars(
                select(TaskEvent.event_type)
                .where(TaskEvent.task_id == str(message.task_id))
                .order_by(TaskEvent.seq)
            )
        ).all()


async def assistant(platform, run_id):
    async with platform.sessions() as db:
        return await db.scalar(
            select(Message).where(Message.run_id == run_id, Message.role == "assistant")
        )


async def wait_for_task(platform, task_id, predicate):
    async with asyncio.timeout(6):
        while True:
            details = await task_status(platform, task_id)
            if predicate(details):
                return details
            await asyncio.sleep(0.025)


@asynccontextmanager
async def running(executor, message):
    task = asyncio.create_task(executor.execute(message))
    try:
        yield task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_queued_cancel_is_scoped_idempotent_and_closes_delivery(task_platform):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        assert (await cancel(platform, message, run_id, role="peer")).status_code == 404
        assert (
            await cancel(platform, message, run_id, role="stranger")
        ).status_code == 404
        assert (
            await cancel(platform, message, run_id, role="viewer")
        ).status_code == 403
        assert (
            await cancel(platform, message, run_id, generation=2)
        ).status_code == 409
        assert (await cancel(platform, message, new_id())).status_code == 409

        first = await cancel(platform, message, run_id)
        duplicate = await cancel(platform, message, run_id)
        assert first.status_code == duplicate.status_code == 200
        assert first.json() == duplicate.json()
        assert first.json()["status"] == "cancelled"
        assert first.json()["stop_intent"] == "user_cancelled"
        assert (await outbox_for(platform, str(message.task_id))).status == "closed"
        await executor_for(platform).execute(message)
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.cancelled",
        ]
        projected = await assistant(platform, run_id)
        assert (projected.status, projected.stop_reason, projected.error_code) == (
            "cancelled",
            "user_cancelled",
            None,
        )


@pytest.mark.asyncio
async def test_cancelling_after_queue_deadline_keeps_timeout_reason(task_platform):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(TaskRun)
                .where(TaskRun.id == run_id)
                .values(queue_deadline_at=func.utc_timestamp(6))
            )
        outcome = await cancel(platform, message, run_id)
        assert outcome.status_code == 200 and outcome.json()["status"] == "timed_out"
        assert outcome.json()["stop_intent"] == "queue_timeout"
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.timed_out",
        ]
        assert (await assistant(platform, run_id)).error_code == "queue_timeout"


@pytest.mark.asyncio
async def test_relay_records_run_timeout_intent_and_leaves_cleanup_to_worker(
    task_platform,
):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        worker_id = new_id()
        async with platform.sessions.begin() as db:
            repo = TaskRepository(db)
            run = await repo.claim(
                message.target,
                worker_id=worker_id,
                lease=timedelta(seconds=10),
                run_timeout=timedelta(microseconds=1),
            )
            assert run is not None
        await Relay(platform.sessions, None, platform.settings).expire()
        details = await task_status(platform, str(message.task_id))
        assert (
            details["status"] == "cancelling"
            and details["stop_intent"] == "deadline_exceeded"
        )
        assert (await assistant(platform, run_id)).status == "streaming"
        requested = await cancel(platform, message, run_id)
        assert (
            requested.status_code == 202
            and requested.json()["stop_intent"] == "deadline_exceeded"
        )
        async with platform.sessions.begin() as db:
            await project_action(
                db, message.target, TaskAction.STOPPED, worker_id=worker_id
            )
        assert (await assistant(platform, run_id)).error_code == "deadline_exceeded"


class StalledProvider(FixtureProvider):
    def __init__(self):
        super().__init__([])
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def chat(self, messages, **kwargs):
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.closed.set()


@pytest.mark.asyncio
async def test_native_stream_heartbeats_then_running_cancel_closes_it(
    task_platform, monkeypatch
):
    handles = []
    native_stream = Nanobot.run_streamed

    async def capture(bot, *args, **kwargs):
        handle = await native_stream(bot, *args, **kwargs)
        handles.append(handle)
        return handle

    provider = StalledProvider()
    monkeypatch.setattr(Nanobot, "run_streamed", capture)
    monkeypatch.setattr(factory, "make_provider", lambda *_: provider)
    async with task_platform(task_heartbeat_s=0.08, task_lease_s=0.8) as platform:
        message, run_id = await incoming(platform)
        executor = executor_for(platform)
        async with running(executor, message) as task:
            await asyncio.wait_for(provider.started.wait(), 4)
            snapshot = await task_status(platform, str(message.task_id))
            started = snapshot["runs"][0]
            updated = await wait_for_task(
                platform,
                str(message.task_id),
                lambda item: item["runs"][0]["heartbeat_at"] > started["heartbeat_at"],
            )
            assert updated["runs"][0]["lease_expires_at"] > started["lease_expires_at"]
            assert updated["runs"][0]["run_deadline_at"] == started["run_deadline_at"]

            requested = await cancel(platform, message, run_id)
            assert (
                requested.status_code == 202
                and requested.json()["status"] == "cancelling"
            )
            await asyncio.wait_for(task, 4)
        assert provider.closed.is_set() and len(handles) == 1 and handles[0].done
        assert not executor.quarantined
        assert (await task_status(platform, str(message.task_id)))[
            "status"
        ] == "cancelled"
        assert (await cancel(platform, message, run_id)).status_code == 200
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.claimed",
            "task.cancellation_requested",
            "task.cancelled",
        ]


@pytest.mark.asyncio
async def test_run_deadline_stops_idle_provider_and_projects_timeout(
    task_platform, monkeypatch
):
    provider = StalledProvider()
    monkeypatch.setattr(factory, "make_provider", lambda *_: provider)
    async with task_platform(
        task_run_timeout_s=1, task_heartbeat_s=0.08, task_lease_s=0.8
    ) as platform:
        message, run_id = await incoming(platform)
        executor = executor_for(platform)
        await asyncio.wait_for(executor.execute(message), 5)
        assert provider.started.is_set() and provider.closed.is_set()
        details = await task_status(platform, str(message.task_id))
        assert (
            details["status"] == "timed_out"
            and details["stop_intent"] == "deadline_exceeded"
        )
        assert (await assistant(platform, run_id)).error_code == "deadline_exceeded"
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.claimed",
            "task.timeout_requested",
            "task.timed_out",
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("blackhole", [False, True])
async def test_broken_heartbeat_stops_work_and_expired_owner_cannot_reenter(
    task_platform, monkeypatch, blackhole
):
    failure_injected = asyncio.Event()
    provider = StalledProvider()

    async def lose_database(*args, **kwargs):
        failure_injected.set()
        if blackhole:
            await asyncio.Event().wait()
        raise OperationalError("heartbeat", None, RuntimeError("fixture outage"))

    monkeypatch.setattr(factory, "make_provider", lambda *_: provider)
    async with task_platform(task_heartbeat_s=0.15, task_lease_s=0.7) as platform:
        message, _ = await incoming(platform)
        executor = executor_for(platform)
        async with running(executor, message) as task:
            await asyncio.wait_for(provider.started.wait(), 4)
            with monkeypatch.context() as patch:
                patch.setattr(TaskRepository, "renew_lease", lose_database)
                await asyncio.wait_for(failure_injected.wait(), 4)
                await asyncio.wait_for(task, 4)
        assert provider.closed.is_set() and not executor.quarantined

        # Inspect the expired lease before scanning it, while its state still
        # says running. A returning worker must not renew that lease.
        async with asyncio.timeout(4):
            while True:
                async with platform.sessions() as db:
                    expired = await db.scalar(
                        select(TaskRun.lease_expires_at <= func.utc_timestamp(6)).where(
                            TaskRun.task_id == str(message.task_id)
                        )
                    )
                if expired:
                    break
                await asyncio.sleep(0.025)
        assert (await task_status(platform, str(message.task_id)))[
            "status"
        ] == "running"
        async with platform.sessions.begin() as db:
            with pytest.raises(TaskConflict, match="lease"):
                await TaskRepository(db).renew_lease(
                    message.target,
                    worker_id=executor.worker_id,
                    lease=timedelta(seconds=2),
                )
        await Relay(platform.sessions, None, platform.settings).expire()
        result = await task_status(platform, str(message.task_id))
        assert (
            result["status"] == "needs_review" and result["reason"] == "lease_expired"
        )
        async with platform.sessions.begin() as db:
            repository = TaskRepository(db)
            for write in (
                repository.renew_lease(
                    message.target,
                    worker_id=executor.worker_id,
                    lease=timedelta(seconds=2),
                ),
                repository.check_external_admission(
                    message.target, worker_id=executor.worker_id
                ),
                repository.append_text(
                    message.target, worker_id=executor.worker_id, delta="stale"
                ),
                repository.transition(
                    message.target, TaskAction.SUCCEED, worker_id=executor.worker_id
                ),
            ):
                with pytest.raises(TaskConflict):
                    await write
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.claimed",
            "task.needs_review",
        ]


@pytest.mark.asyncio
async def test_unavailable_model_admission_never_invokes_provider(
    task_platform, monkeypatch
):
    calls = []

    async def admission_unavailable(*args, **kwargs):
        raise OperationalError("admission", None, RuntimeError("fixture unavailable"))

    monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
    monkeypatch.setattr(
        TaskRepository, "check_external_admission", admission_unavailable
    )
    async with task_platform(task_heartbeat_s=0.08, task_lease_s=0.5) as platform:
        message, _ = await incoming(platform)
        await asyncio.wait_for(executor_for(platform).execute(message), 4)
        assert not calls
        assert "task.succeeded" not in await event_names(platform, message)


@pytest.mark.asyncio
async def test_unconfirmed_cleanup_needs_review_and_quarantines_worker(task_platform):
    activity = asyncio.Event()
    attempted_cleanup = asyncio.Event()
    release = asyncio.Event()
    cleaned = asyncio.Event()

    class UnresponsiveRuntime:
        secrets = frozenset()

        async def stream(self, request):
            yield RunEvent("run.started", request.run_id, request.session_id)
            activity.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                attempted_cleanup.set()
                await release.wait()
            finally:
                cleaned.set()

    async with task_platform(
        task_heartbeat_s=0.05,
        task_lease_s=1,
        harness=HarnessConfig(cleanup_timeout_s=0.12),
    ) as platform:
        message, run_id = await incoming(platform)
        executor = executor_for(platform, UnresponsiveRuntime())
        try:
            async with running(executor, message) as task:
                await asyncio.wait_for(activity.wait(), 4)
                assert (await cancel(platform, message, run_id)).status_code == 202
                await asyncio.wait_for(task, 4)
            assert attempted_cleanup.is_set() and not cleaned.is_set()
            assert executor.quarantined
            details = await task_status(platform, str(message.task_id))
            assert (
                details["status"] == "needs_review"
                and details["reason"] == "cleanup_timeout"
            )
            assert details["stop_intent"] == "user_cancelled"
            other, _ = await incoming(platform)
            await executor.execute(other)
            assert (await task_status(platform, str(other.task_id)))[
                "status"
            ] == "queued"
        finally:
            release.set()
            await asyncio.wait_for(cleaned.wait(), 4)


_WORKER_CHILD = """
import asyncio, sys
from pathlib import Path
from pydantic import SecretStr
from app.db.async_engine import create_engine, session_factory
from app.db.settings import DatabaseSettings
from app.runtime.types import RunEvent
from app.services.credentials import CredentialVault
from app.settings import Settings
from app.tasks.dispatch import stop_event
from app.tasks.worker import TaskExecutor, serve_worker

class Runtime:
    secrets = frozenset()
    async def stream(self, request):
        yield RunEvent("run.started", request.run_id, request.session_id)
        print("ACTIVE", flush=True)
        await asyncio.Event().wait()

async def main():
    schema, socket, queue, directory, key = sys.argv[1:]
    assert schema.startswith("agentcore_test_")
    settings = Settings(
        _env_file=None, durable_tasks_enabled=True,
        task_redis_url=SecretStr(socket), task_queue_name=queue,
        data_dir=Path(directory), task_heartbeat_s=0.08, task_lease_s=0.7
    )
    engine = create_engine(DatabaseSettings().model_copy(update={"database": schema}))
    try:
        executor = TaskExecutor(session_factory(engine), Runtime(), settings, CredentialVault(settings), key)
        await serve_worker(settings, executor, stop_event())
    finally:
        await engine.dispose()

asyncio.run(main())
"""


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires private Redis"
)
@pytest.mark.parametrize(
    ("sent_signal", "expected"),
    [(signal.SIGTERM, "worker_shutdown"), (signal.SIGKILL, "lease_expired")],
)
async def test_active_worker_process_signal_requires_review(
    task_platform, redis_process, sent_signal, expected
):
    redis_process.start()
    async with task_platform(**config(redis_process)) as platform:
        message, _ = await incoming(platform)
        redis = queue_client(platform.settings)
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _WORKER_CHILD,
            platform.db_name,
            redis_process.url.get_secret_value(),
            platform.settings.task_queue_name,
            str(platform.settings.data_dir),
            SIGNING_KEY,
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            relay = Relay(platform.sessions, redis, platform.settings)
            await relay.tick()
            active = await asyncio.wait_for(child.stdout.readline(), 8)
            assert active == b"ACTIVE\n", (
                await child.stderr.read() if not active else active
            )
            child.send_signal(sent_signal)
            code = await asyncio.wait_for(child.wait(), 8)
            assert code == (0 if sent_signal == signal.SIGTERM else -sent_signal)
            async with asyncio.timeout(4):
                while True:
                    await relay.expire()
                    details = await task_status(platform, str(message.task_id))
                    if details["status"] == "needs_review":
                        break
                    await asyncio.sleep(0.025)
            assert details["runs"][0]["reason"] == expected
            assert await event_names(platform, message) == [
                "task.submitted",
                "task.claimed",
                "task.needs_review",
            ]
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            await redis.aclose(close_connection_pool=True)
