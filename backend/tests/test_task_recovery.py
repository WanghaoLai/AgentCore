"""Exercise MySQL recovery across pinned SDK and Worker commit boundaries."""

import asyncio
import json
import os
import signal
import sqlite3
import sys
from contextlib import closing
from datetime import timedelta

import pytest
from app.db.schema import ModelConfig
from app.db.task_schema import Task, TaskCheckpoint, TaskOutbox, TaskRun
from app.runtime.storage import runtime_location
from app.tasks.dispatch import Relay, queue_client
from app.tasks.recovery import TaskRecovery
from app.tasks.repository import TaskRepository
from app.tasks.service import execution_request
from app.tasks.state import TaskAction, TaskConflict
from nanobot.providers import factory
from nanobot.session.location import SessionLocation
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_lifecycle_integration import (
    ROOT,
    assistant,
    event_names,
    executor_for,
    incoming,
)
from test_task_submission_mysql import MODEL_KEY, SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
redis_process = _redis_process
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


def relay_for(platform, redis=None):
    recovery = TaskRecovery(platform.settings, platform.vault, SIGNING_KEY)
    return Relay(platform.sessions, redis, platform.settings, recovery=recovery)


def checkpoints(run):
    return [entry["kind"] for entry in run["checkpoints"]]


async def claim(platform, message):
    async with platform.sessions.begin() as db:
        return await TaskRepository(db).claim(
            message.target,
            worker_id="test-worker",
            lease=timedelta(seconds=30),
            run_timeout=timedelta(seconds=30),
        )


async def expire_lease(platform, run_id, *, deadline=False):
    values = {"lease_expires_at": func.utc_timestamp(6)}
    if deadline:
        values["run_deadline_at"] = func.utc_timestamp(6)
    async with platform.sessions.begin() as db:
        await db.execute(update(TaskRun).where(TaskRun.id == run_id).values(**values))


async def change_model(platform, db):
    await db.execute(
        update(ModelConfig)
        .where(ModelConfig.id == platform.graph["model_config_id"])
        .values(updated_at=func.utc_timestamp(6), model="changed")
    )


_WORKER_CHILD = """
import asyncio, os, sys
from pathlib import Path
from app.db.async_engine import create_engine, session_factory
from app.db.settings import DatabaseSettings
from app.runtime.configured import ConfiguredNanobotRuntime
from app.services.credentials import CredentialVault
from app.settings import Settings
from app.tasks.dispatch import RunMessage
from app.tasks.repository import TaskRepository
from app.tasks.worker import TaskExecutor
from app.workflows import durable
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage
from nanobot.session.state import SessionState

phase, schema, directory, key, payload = sys.argv[1:]
assert schema.startswith("agentcore_test_")

async def pause(*args, **kwargs):
    print("FAULT_WINDOW", flush=True)
    await asyncio.Event().wait()

class Provider(LLMProvider):
    def get_default_model(self):
        return "task-fixture"

    async def chat(self, messages, tools=None, **kwargs):
        assert not tools
        if phase == "workflow_model":
            await pause()
        return LLMResponse(
            content="child response",
            usage=LLMUsage.reported(input_tokens=2, output_tokens=3, total_tokens=5),
        )

async def main():
    if phase == "before":
        TaskRepository.mark_external_start = pause
    elif phase == "checkpoint":
        original = SessionState.checkpoint_view
        async def checkpoint(state, draft, record):
            await original(state, draft, record)
            assert record["phase"] == "final_response"
            await pause()
        SessionState.checkpoint_view = checkpoint
    elif phase == "result":
        TaskRepository.record_committed_result = pause
    elif phase in {"workflow_prefix", "workflow_artifacts", "workflow_research"}:
        original = durable.change_step
        stop_step = {"workflow_prefix": "review", "workflow_artifacts": "report", "workflow_research": "render-research-report"}[phase]
        async def before_step(repo, target, worker, step, **kwargs):
            if step == stop_step and kwargs.get("input_payload") is not None:
                await pause()
            return await original(repo, target, worker, step, **kwargs)
        durable.change_step = before_step
    factory.make_provider = lambda *_: Provider(api_key="fixture", provider_name="openai")
    if phase == "workflow_research":
        from test_knowledge_research import ResearchProvider
        factory.make_provider = lambda *_: ResearchProvider(os.environ["AGENTCORE_FIXTURE_RESEARCH_SOURCE"])
    settings = Settings(_env_file=None, data_dir=Path(directory))
    engine = create_engine(DatabaseSettings().model_copy(update={"database": schema}))
    try:
        executor = TaskExecutor(
            session_factory(engine), ConfiguredNanobotRuntime(settings.data_dir, harness=settings.harness),
            settings, CredentialVault(settings), key,
        )
        await executor.execute(RunMessage.model_validate_json(payload))
    finally:
        await engine.dispose()

asyncio.run(main())
"""


async def kill_worker(platform, message, phase, *, research_source=None):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend")}
    if research_source is not None:
        env["PYTHONPATH"] += os.pathsep + str(ROOT / "backend/tests")
        env["AGENTCORE_FIXTURE_RESEARCH_SOURCE"] = research_source
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _WORKER_CHILD,
        phase,
        platform.db_name,
        str(platform.settings.data_dir),
        SIGNING_KEY,
        message.model_dump_json(),
        cwd=ROOT,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        ready = await asyncio.wait_for(
            child.stdout.readline(), timeout=16 if research_source else 8
        )
        assert ready == b"FAULT_WINDOW\n", (
            await child.stderr.read() if not ready else ready
        )
        child.kill()
        assert await asyncio.wait_for(child.wait(), timeout=5) == -signal.SIGKILL
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires private Redis"
)
async def test_killed_before_admission_recovers_once_with_an_isolated_run(
    task_platform, redis_process, monkeypatch
):
    redis_process.start()
    calls = []
    monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
    async with task_platform(**config(redis_process)) as platform:
        message, old_id = await incoming(platform)
        await kill_worker(platform, message, "before")
        await expire_lease(platform, old_id)
        redis = queue_client(platform.settings)
        try:
            relay = relay_for(platform, redis)
            await asyncio.gather(relay.expire(), relay_for(platform).expire())
            detail = await task_status(platform, str(message.task_id))
            old, new = detail["runs"]
            assert detail["status"] == "queued"
            assert old["status"] == "interrupted" and old["reason"] == "lease_expired"
            assert new["id"] != old_id and new["generation"] == 2
            assert checkpoints(old) == checkpoints(new) == ["input_ready"]
            projection = await assistant(platform, old_id)
            assert projection.status == "streaming" and projection.finished_at is None
            assert projection.error_code is None

            # Plant corrupt native state at the old Run address, including the
            # same logical session. Only the successor's storage may be opened.
            async with platform.sessions() as db:
                old_request = await execution_request(
                    db,
                    await db.get(TaskRun, old_id),
                    settings=platform.settings,
                    vault=platform.vault,
                    signing_key=SIGNING_KEY,
                )
                old_store = runtime_location(platform.settings.data_dir, old_request)
            old_sessions = SessionLocation(
                old_store.workspace, sessions_root=old_store.source.parent / "sessions"
            ).sessions_dir
            old_file = old_sessions / "sessions.sqlite3"
            old_file.write_bytes(b"previous-run-state")

            executor = executor_for(platform)
            await executor.execute(message)
            assert calls == []
            await relay.tick()
            await run_burst(platform, executor)
            assert len(calls) == 1 and old_file.read_bytes() == b"previous-run-state"
            detail = await task_status(platform, str(message.task_id))
            assert detail["status"] == "succeeded"
            assert checkpoints(detail["runs"][1]) == [
                "input_ready",
                "external_start_possible",
                "result_committed",
            ]
            async with platform.sessions() as db:
                rows = (
                    await db.scalars(select(TaskOutbox).order_by(TaskOutbox.generation))
                ).all()
                assert [(row.generation, row.status) for row in rows] == [
                    (1, "closed"),
                    (2, "closed"),
                ]
                run = await db.get(TaskRun, new["id"])
                assert run.retry_of_run_id == old_id
            projection = await assistant(platform, old_id)
            assert (
                projection.content == "result [REDACTED]"
                and projection.status == "completed"
            )
            assert await assistant(platform, new["id"]) is None
        finally:
            await redis.aclose(close_connection_pool=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "local_file"),
    [
        ("checkpoint", "present"),
        ("checkpoint", "missing"),
        ("result", "present"),
        ("result", "corrupt"),
    ],
)
async def test_killed_after_native_persistence_requires_review(
    task_platform, phase, local_file
):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        await kill_worker(platform, message, phase)
        [native] = platform.settings.data_dir.glob(
            "runtimes/durable-v1/*/sessions/*/sessions.sqlite3"
        )
        with closing(sqlite3.connect(native)) as db:
            records = [
                json.loads(row[0])
                for row in db.execute("SELECT record FROM checkpoints")
            ]
            assert [record["phase"] for record in records] == (
                ["final_response"] if phase == "checkpoint" else []
            )
            roles = [
                json.loads(row[0])["role"]
                for row in db.execute("SELECT record FROM messages")
            ]
            assert ("assistant" in roles) == (phase == "result")
        if local_file == "missing":
            native.unlink()
        elif local_file == "corrupt":
            native.write_bytes(b"truncated sqlite")

        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        detail = await task_status(platform, str(message.task_id))
        [run] = detail["runs"]
        assert detail["status"] == "needs_review"
        assert checkpoints(run) == ["input_ready", "external_start_possible"]
        events = await event_names(platform, message)
        assert ("task.native_turn_persisted" in events) == (phase == "result")
        assert events[-1] == "task.needs_review" and "task.succeeded" not in events
        projection = await assistant(platform, run_id)
        assert projection.status == "failed" and projection.content == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blocker",
    [
        "missing",
        "version",
        "anchor",
        "digest",
        "input",
        "config",
        "deadline",
        "budget",
        "stop_intent",
        "external_marker",
    ],
)
async def test_retry_requires_current_compatible_input_and_remaining_budget(
    task_platform, blocker
):
    async with task_platform(task_max_runs=1 if blocker == "budget" else 2) as platform:
        message, run_id = await incoming(platform)
        await claim(platform, message)
        async with platform.sessions.begin() as db:
            query = update(TaskCheckpoint).where(TaskCheckpoint.run_id == run_id)
            if blocker == "missing":
                await db.execute(
                    delete(TaskCheckpoint).where(TaskCheckpoint.run_id == run_id)
                )
            elif blocker == "version":
                await db.execute(query.values(schema_version=2))
            elif blocker == "anchor":
                await db.execute(query.values(ordinal=2, event_seq=2))
            elif blocker == "digest":
                await db.execute(query.values(config_digest="0" * 64))
            elif blocker == "input":
                await db.execute(
                    update(Task)
                    .where(Task.id == str(message.task_id))
                    .values(input_ciphertext="invalid")
                )
            elif blocker == "config":
                await change_model(platform, db)
            elif blocker == "stop_intent":
                await TaskRepository(db).transition(message.target, TaskAction.CANCEL)
            elif blocker == "external_marker":
                await TaskRepository(db).mark_external_start(
                    message.target, worker_id="test-worker"
                )
                await db.execute(
                    update(TaskRun)
                    .where(TaskRun.id == run_id)
                    .values(external_start_possible=False)
                )
        await expire_lease(platform, run_id, deadline=blocker == "deadline")
        await relay_for(platform).expire()
        detail = await task_status(platform, str(message.task_id))
        assert detail["generation"] == 1 and detail["status"] == "needs_review"
        assert (await assistant(platform, run_id)).status == "failed"
        assert "task.retry_queued" not in await event_names(platform, message)


@pytest.mark.asyncio
async def test_admission_is_atomic_and_a_lost_ack_cannot_admit_again(task_platform):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        await claim(platform, message)
        async with platform.sessions.begin() as db:
            repo = TaskRepository(db)
            with pytest.raises(ValueError, match="rollback"):
                async with db.begin_nested():
                    await repo.mark_external_start(
                        message.target, worker_id="test-worker"
                    )
                    raise ValueError("rollback")
            assert not (await db.get(TaskRun, run_id)).external_start_possible
            await repo.mark_external_start(message.target, worker_id="test-worker")
        async with platform.sessions.begin() as db:
            with pytest.raises(TaskConflict, match="already been admitted"):
                await TaskRepository(db).mark_external_start(
                    message.target, worker_id="test-worker"
                )
        detail = await task_status(platform, str(message.task_id))
        assert checkpoints(detail["runs"][0]) == [
            "input_ready",
            "external_start_possible",
        ]
        assert all(
            set(checkpoint) == {"kind", "event_id", "schema_version", "created_at"}
            for checkpoint in detail["runs"][0]["checkpoints"]
        )
        assert MODEL_KEY not in json.dumps(detail)


@pytest.mark.asyncio
async def test_config_change_after_requeue_stops_successor_before_sdk(
    task_platform, monkeypatch
):
    calls = []
    monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        await claim(platform, message)
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        async with platform.sessions.begin() as db:
            await change_model(platform, db)
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, str(message.task_id))
        old, successor = detail["runs"]
        assert calls == []
        assert detail["status"] == "needs_review"
        assert old["status"] == successor["status"] == "interrupted"
        assert successor["reason"] == "checkpoint_unavailable"
        assert checkpoints(old) == checkpoints(successor) == ["input_ready"]


@pytest.mark.asyncio
async def test_recovery_transaction_can_retry_and_honors_total_generations(
    task_platform, monkeypatch
):
    async with task_platform(task_max_runs=3) as platform:
        message, first = await incoming(platform)
        task_id = str(message.task_id)
        await claim(platform, message)
        await expire_lease(platform, first)
        relay = relay_for(platform)

        async def fail_after_requeue(*args):
            raise OperationalError("fixture interruption", None, OSError())

        with monkeypatch.context() as patch:
            patch.setattr(TaskRecovery, "_reopen_message", fail_after_requeue)
            with pytest.raises(OperationalError):
                await relay.expire()

        detail = await task_status(platform, task_id)
        assert detail["status"] == "running" and detail["generation"] == 1
        assert await event_names(platform, message) == [
            "task.submitted",
            "task.claimed",
        ]
        assert (await assistant(platform, first)).status == "streaming"

        for generation in (2, 3):
            await relay.expire()
            detail = await task_status(platform, task_id)
            assert detail["status"] == "queued" and detail["generation"] == generation
            successor = message.model_copy(update={"generation": generation})
            run = await claim(platform, successor)
            assert run.id == detail["runs"][-1]["id"]
            assert run.retry_of_run_id == detail["runs"][-2]["id"]
            await expire_lease(platform, run.id)

        await relay.expire()
        detail = await task_status(platform, task_id)
        assert detail["status"] == "needs_review" and detail["generation"] == 3
        assert [run["status"] for run in detail["runs"]] == ["interrupted"] * 3
        assert (await event_names(platform, message)).count("task.retry_queued") == 2
