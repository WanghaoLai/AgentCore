"""Fault injection with real Redis, MySQL, ARQ and the pinned SDK."""

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from app.db.schema import Membership, Message
from app.db.task_schema import Task, TaskEvent, TaskOutbox, TaskRun
from app.runtime.configured import ConfiguredNanobotRuntime
from app.tasks.dispatch import RUN_JOB, Relay, queue_client
from app.tasks.worker import TaskExecutor, build_worker
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage
from pydantic import SecretStr
from sqlalchemy import func, select, update
from test_database_mysql import database_factory as _database_factory
from test_task_schema_mysql import new_id
from test_task_submission_mysql import MODEL_KEY, SIGNING_KEY, submit
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1"
    or os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires disposable MySQL and a Redis test executable",
)
ROOT = Path(__file__).resolve().parents[2]


class RedisProcess:
    def __init__(self, executable, path):
        self.executable = executable
        self.path = Path(path)
        self.socket = self.path / "redis.sock"
        self.url = SecretStr(f"unix://{self.socket}")
        self.process = None

    def start(self):
        self.socket.unlink(missing_ok=True)
        self.process = subprocess.Popen(
            [
                self.executable,
                "--port",
                "0",
                "--unixsocket",
                str(self.socket),
                "--unixsocketperm",
                "700",
                "--save",
                "",
                "--appendonly",
                "no",
                "--dir",
                str(self.path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5
        while not self.socket.exists() and time.monotonic() < deadline:
            if self.process.poll() is not None:
                pytest.fail("Redis test process could not start")
            time.sleep(0.01)
        assert self.socket.exists()

    def stop(self):
        if self.process is not None:
            self.process.kill()
            self.process.wait(timeout=5)
            self.process = None
        self.socket.unlink(missing_ok=True)


@pytest.fixture
def redis_process():
    executable = os.environ.get("AGENTCORE_REDIS_SERVER") or shutil.which(
        "redis-server"
    )
    if not executable:
        pytest.fail("AGENTCORE_REDIS_TEST requires a Redis executable")
    with tempfile.TemporaryDirectory(prefix="ac-redis-", dir="/tmp") as directory:
        instance = RedisProcess(executable, directory)
        try:
            yield instance
        finally:
            instance.stop()


def config(redis_process, **settings):
    return {
        "task_redis_url": redis_process.url,
        "task_queue_name": f"test:{new_id()}",
        "task_redelivery_s": 1,
        **settings,
    }


async def due_now(platform):
    async with platform.sessions.begin() as db:
        await db.execute(
            update(TaskOutbox)
            .where(
                TaskOutbox.task_id.in_(
                    select(Task.id).where(Task.user_id == platform.graph["user_id"])
                )
            )
            .values(available_at=func.utc_timestamp(6))
        )
        await db.execute(
            update(TaskOutbox)
            .where(TaskOutbox.status == "claimed")
            .values(claim_expires_at=func.utc_timestamp(6))
        )


async def outbox_for(platform, task_id):
    async with platform.sessions() as db:
        return await db.scalar(select(TaskOutbox).where(TaskOutbox.task_id == task_id))


async def task_status(platform, task_id):
    response = await platform.client.get(
        f"/api/v1/tasks/{task_id}", headers=platform.headers["owner"]
    )
    assert response.status_code == 200
    return response.json()


class FixtureProvider(LLMProvider):
    def __init__(self, calls):
        super().__init__(api_key=MODEL_KEY, provider_name="openai")
        self.calls = calls

    def get_default_model(self):
        return "task-fixture"

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append((messages, tools))
        assert not tools
        return LLMResponse(
            content=f"result {MODEL_KEY}",
            usage=LLMUsage.reported(input_tokens=2, output_tokens=3, total_tokens=5),
        )


async def run_burst(platform, executor):
    redis = queue_client(platform.settings)
    worker = build_worker(platform.settings, executor, redis=redis, burst=True)
    try:
        await asyncio.wait_for(worker.async_run(), timeout=10)
        assert worker.jobs_failed == 0
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_real_worker_with_duplicate_deliveries_only_runs_the_pinned_sdk_once(
    task_platform, redis_process, monkeypatch
):
    redis_process.start()
    calls = []
    monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
    async with task_platform(**config(redis_process)) as platform:
        accepted = (
            await submit(platform, new_id(), message=f"prompt {MODEL_KEY}")
        ).json()
        task_id = accepted["task_id"]
        redis = queue_client(platform.settings)
        runtime = ConfiguredNanobotRuntime(platform.settings.data_dir)
        try:
            relay = Relay(platform.sessions, redis, platform.settings)
            await relay.tick()
            jobs = await redis.queued_jobs(queue_name=platform.settings.task_queue_name)
            [(payload,)] = [job.args for job in jobs]
            assert jobs[0].function == RUN_JOB
            assert payload == {
                "version": 1,
                "tenant_id": platform.graph["tenant_id"],
                "task_id": task_id,
                "generation": 1,
            }
            assert (await task_status(platform, task_id))["status"] == "queued"
            assert (await outbox_for(platform, task_id)).status == "enqueued"
            await redis.enqueue_job(RUN_JOB, payload, _job_id=new_id())
            executors = [
                TaskExecutor(
                    platform.sessions,
                    runtime,
                    platform.settings,
                    platform.vault,
                    SIGNING_KEY,
                )
                for _ in range(2)
            ]
            await asyncio.gather(
                *(run_burst(platform, executor) for executor in executors)
            )
            details = await task_status(platform, task_id)
            assert len(calls) == 1 and MODEL_KEY in str(calls[0][0]), details
            assert details["status"] == "succeeded"
            assert details["runs"][0]["total_tokens"] == 5
            async with platform.sessions() as db:
                run = await db.get(TaskRun, details["runs"][0]["id"])
                assert run.external_start_possible
                events = (
                    await db.scalars(
                        select(TaskEvent)
                        .where(TaskEvent.task_id == task_id)
                        .order_by(TaskEvent.seq)
                    )
                ).all()
                assert [event.event_type for event in events] == [
                    "task.submitted",
                    "task.claimed",
                    "task.native_turn_persisted",
                    "text.delta",
                    "task.succeeded",
                ]
                assert events[3].payload == {"delta": "result [REDACTED]"}
                assistant = await db.scalar(
                    select(Message).where(
                        Message.run_id == run.id, Message.role == "assistant"
                    )
                )
                assert (assistant.status, assistant.content) == (
                    "completed",
                    "result [REDACTED]",
                )
            assert (await outbox_for(platform, task_id)).status == "closed"
            assert (
                len(
                    list(
                        (platform.settings.data_dir / "runtimes/durable-v1").glob(
                            "*/sessions"
                        )
                    )
                )
                == 1
            )
        finally:
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
async def test_redis_outage_and_queue_loss_recheck_pending_mysql_rows(
    task_platform, redis_process
):
    async with task_platform(**config(redis_process)) as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        redis = queue_client(platform.settings)
        try:
            relay = Relay(platform.sessions, redis, platform.settings)
            await relay.tick()
            row = await outbox_for(platform, task_id)
            assert (row.status, row.dispatch_seq, row.last_error_code) == (
                "pending",
                1,
                "redis_unavailable",
            )
            redis_process.start()
            await due_now(platform)
            await relay.tick()
            row = await outbox_for(platform, task_id)
            assert (row.status, row.dispatch_seq) == ("enqueued", 1)
            redis_process.stop()
            redis_process.start()
            await redis.connection_pool.disconnect()
            assert await redis.zcard(platform.settings.task_queue_name) == 0
            await due_now(platform)
            await relay.tick()
            row = await outbox_for(platform, task_id)
            assert (row.status, row.dispatch_seq) == ("enqueued", 2)
            assert await redis.zcard(platform.settings.task_queue_name) == 1
            assert (await task_status(platform, task_id))["status"] == "queued"
        finally:
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("enqueue_first", [False, True])
async def test_relay_process_kill_reuses_transport_id_after_claim_expiry(
    task_platform, redis_process, enqueue_first
):
    redis_process.start()
    async with task_platform(**config(redis_process)) as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        redis = queue_client(platform.settings)
        script = """
import asyncio, os, signal, sys
from pydantic import SecretStr
from app.settings import Settings
from app.db.settings import DatabaseSettings
from app.db.async_engine import create_engine, session_factory
from app.tasks.dispatch import Relay, queue_client

async def main():
    db, socket, queue, send = sys.argv[1:]
    assert db.startswith("agentcore_test_")
    engine = create_engine(DatabaseSettings().model_copy(update={"database": db}))
    settings = Settings(task_redis_url=SecretStr(socket), task_queue_name=queue)
    relay = Relay(session_factory(engine), queue_client(settings), settings)
    [delivery] = await relay.claim()
    if send == "yes":
        await relay.enqueue(delivery)
    os.kill(os.getpid(), signal.SIGKILL)

asyncio.run(main())
"""
        try:
            child = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                script,
                platform.db_name,
                redis_process.url.get_secret_value(),
                platform.settings.task_queue_name,
                "yes" if enqueue_first else "no",
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
            )
            try:
                assert await asyncio.wait_for(child.wait(), timeout=10) == -9
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
            before = await outbox_for(platform, task_id)
            assert (before.status, before.dispatch_seq) == ("claimed", 1)
            await due_now(platform)
            await Relay(platform.sessions, redis, platform.settings).tick()
            after = await outbox_for(platform, task_id)
            assert (after.status, after.dispatch_seq, after.attempt_count) == (
                "enqueued",
                1,
                2,
            )
            assert await redis.zcard(platform.settings.task_queue_name) == 1
        finally:
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
async def test_worker_rechecks_owner_and_queue_deadline_without_redis(
    task_platform, redis_process
):
    async with task_platform(
        **config(redis_process, task_queue_timeout_s=1)
    ) as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        async with platform.sessions.begin() as db:
            await db.execute(
                update(TaskRun)
                .where(TaskRun.task_id == task_id)
                .values(queue_deadline_at=func.utc_timestamp(6))
            )
        redis = queue_client(platform.settings)
        runtime = ConfiguredNanobotRuntime(platform.settings.data_dir)
        try:
            relay = Relay(platform.sessions, redis, platform.settings)
            await relay.tick()
            assert (await task_status(platform, task_id))["status"] == "timed_out"
            redis_process.start()
            waiting = await submit(platform, new_id())
            revoked_task_id = waiting.json()["task_id"]
            await relay.tick()
            async with platform.sessions.begin() as db:
                await db.execute(
                    update(Membership)
                    .where(Membership.user_id == platform.graph["user_id"])
                    .values(status="inactive")
                )
            executor = TaskExecutor(
                platform.sessions,
                runtime,
                platform.settings,
                platform.vault,
                SIGNING_KEY,
            )
            await run_burst(platform, executor)
            async with platform.sessions() as db:
                run = await db.scalar(
                    select(TaskRun).where(TaskRun.task_id == revoked_task_id)
                )
                assert run.status == "failed" and not run.external_start_possible
            assert not (platform.settings.data_dir / "runtimes").exists()
        finally:
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
async def test_worker_process_reconnects_and_executes_after_redis_starts(
    task_platform, redis_process
):
    async with task_platform(**config(redis_process)) as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        script = """
import asyncio, sys
from contextlib import asynccontextmanager
from pathlib import Path
from pydantic import SecretStr
from sqlalchemy import text
from app.db.async_engine import create_engine, session_factory, verify_revision
from app.db.settings import DatabaseSettings
from app.settings import Settings
from app.tasks import worker
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage

class Provider(LLMProvider):
    def __init__(self):
        super().__init__(provider_name="openai", api_key="fixture")
    def get_default_model(self):
        return "task-fixture"
    async def chat(self, messages, tools=None, **kwargs):
        assert not tools
        return LLMResponse(content="separate worker", usage=LLMUsage.reported(input_tokens=1, output_tokens=1))

@asynccontextmanager
async def database():
    assert database_name.startswith("agentcore_test_")
    engine = create_engine(DatabaseSettings().model_copy(update={"database": database_name}))
    try:
        await verify_revision(engine)
        async with engine.connect() as con:
            assert await con.scalar(text("SELECT DATABASE()")) == database_name
        yield engine, session_factory(engine), frozenset()
    finally:
        await engine.dispose()

database_name, socket, queue, directory, signing_key = sys.argv[1:]
settings = Settings(
    _env_file=None, durable_tasks_enabled=True, task_redis_url=SecretStr(socket),
    task_queue_name=queue, auth_secret=SecretStr(signing_key), data_dir=Path(directory),
    observability_enabled=False,
)
factory.make_provider = lambda *_: Provider()
worker.Settings = lambda: settings
worker.database_resources = database
worker.logging.basicConfig(level=worker.logging.INFO)
asyncio.run(worker._main())
"""
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            platform.db_name,
            redis_process.url.get_secret_value(),
            platform.settings.task_queue_name,
            str(platform.settings.data_dir),
            SIGNING_KEY,
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        redis = queue_client(platform.settings)
        try:
            async with asyncio.timeout(8):
                while b"Task queue unavailable" not in await child.stderr.readline():
                    assert child.returncode is None
            redis_process.start()
            await Relay(platform.sessions, redis, platform.settings).tick()
            async with asyncio.timeout(8):
                while (await task_status(platform, task_id))["status"] != "succeeded":
                    assert child.returncode is None
                    await asyncio.sleep(0.1)
            child.terminate()
            assert await asyncio.wait_for(child.wait(), timeout=8) == 0
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
async def test_relay_classifies_expired_execution_without_replaying(
    task_platform, redis_process
):
    from datetime import timedelta

    from app.tasks.repository import RunTarget, TaskRepository

    async with task_platform(**config(redis_process)) as platform:
        task_id = (await submit(platform, new_id())).json()["task_id"]
        async with platform.sessions.begin() as db:
            claimed = await TaskRepository(db).claim(
                RunTarget(platform.graph["tenant_id"], task_id, 1),
                worker_id=new_id(),
                lease=timedelta(microseconds=1),
                run_timeout=timedelta(seconds=30),
            )
            assert claimed is not None
        redis = queue_client(platform.settings)
        try:
            await Relay(platform.sessions, redis, platform.settings).tick()
            details = await task_status(platform, task_id)
            assert details["status"] == "needs_review"
            assert details["runs"][0]["reason"] == "lease_expired"
            assert details["runs"][0]["status"] == "interrupted"
            assert (await outbox_for(platform, task_id)).status == "closed"
        finally:
            await redis.aclose(close_connection_pool=True)


def test_private_transport_rejects_non_json_and_unknown_payload(redis_process):
    from app.settings import Settings

    redis = queue_client(Settings(_env_file=None, **config(redis_process)))
    invalid = {"f": RUN_JOB, "a": [{"version": 1, "message": "sensitive"}], "k": {}}
    with pytest.raises(ValueError, match="Invalid queue address"):
        redis.job_deserializer(redis.job_serializer(invalid))
    with pytest.raises(ValueError):
        redis.job_deserializer(b"\x80\x04non-json")
