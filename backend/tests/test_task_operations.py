"""Release gates for draining, lost Redis state and durable operator diagnostics."""

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest
from app import main
from app.db.task_schema import TaskOutbox, TaskRun
from app.tasks.dispatch import Relay, queue_client
from app.tasks.inspection import mysql_snapshot, redis_snapshot
from app.tasks.service import project_action
from app.tasks.state import TaskAction, TaskReason
from nanobot.providers import factory
from sqlalchemy import func, update
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    outbox_for,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_events import frames, read_events
from test_task_lifecycle_integration import cancel, executor_for, incoming
from test_task_recovery import claim, expire_lease, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import MODEL_KEY, submit
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import CAPABILITY, admit, retry

from scripts.task_runtime_faults import drill_environment, junit_totals

database_factory = _database_factory
task_platform = _task_platform
redis_process = _redis_process
mysql = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


def test_drill_environment_is_local_and_removes_selection_overrides():
    database = SimpleNamespace(host="remote.invalid", user="test-user", enabled=True)
    with pytest.raises(ValueError, match="local MySQL"):
        drill_environment(database, sys.executable, {})
    database.host = "localhost"
    env = drill_environment(
        database,
        sys.executable,
        {
            "PYTEST_ADDOPTS": "-k deselect",
            "VITE_DATA_MODE": "demo",
            "TASK_SUBMISSIONS_PAUSED": "true",
        },
    )
    assert "PYTEST_ADDOPTS" not in env
    assert "TASK_SUBMISSIONS_PAUSED" not in env
    assert env["VITE_DATA_MODE"] == "api" and env["VITE_API_BASE_URL"] == "/api/v1"
    assert all(
        env[f"AGENTCORE_{part}_TEST"] == "1" for part in ("MYSQL", "REDIS", "BROWSER")
    )


def test_drill_report_counts_failures_errors_and_skips(tmp_path):
    xml = tmp_path / "tests.xml"
    xml.write_text(
        '<testsuites><testsuite tests="8" failures="2" errors="0" skipped="1"/>'
        '<testsuite tests="3" failures="0" errors="1" skipped="0"/></testsuites>'
    )
    assert junit_totals(xml) == {"tests": 11, "failures": 2, "errors": 1, "skipped": 1}


def pause(platform, monkeypatch):
    platform.settings = platform.settings.model_copy(
        update={"task_submissions_paused": True}
    )
    monkeypatch.setitem(main.app.state._state, "settings", platform.settings)


async def interrupt_before_admission(platform):
    message, run_id = await incoming(platform)
    await claim(platform, message)
    async with platform.sessions.begin() as db:
        await project_action(
            db,
            message.target,
            TaskAction.INTERRUPT,
            worker_id="test-worker",
            interrupt_reason=TaskReason.WORKER_SHUTDOWN,
        )
    return message, run_id


@mysql
@pytest.mark.asyncio
async def test_drain_pause_preserves_idempotent_recovery_reads_and_cancellation(
    task_platform, monkeypatch
):
    async with task_platform() as platform:
        key = new_id()
        accepted = (await submit(platform, key)).json()
        queued = (await task_status(platform, accepted["task_id"]))["runs"][0]
        ready, ready_id = await interrupt_before_admission(platform)
        already, already_id = await interrupt_before_admission(platform)
        prior = await retry(platform, already, already_id)
        assert prior.status_code == 202
        assert (await task_status(platform, str(ready.task_id)))["retry_available"]

        pause(platform, monkeypatch)
        repeat = await submit(platform, key)
        assert repeat.status_code == 202 and repeat.json() == accepted
        assert (
            await submit(platform, key, message="changed content")
        ).status_code == 409
        assert (await submit(platform, new_id(), role="viewer")).status_code == 403
        closed = await submit(platform, new_id())
        assert closed.status_code == 503
        assert closed.json() == {"detail": {"code": "task_submissions_paused"}}
        assert closed.headers["cache-control"] == "no-store"
        rejected_retry = await retry(platform, ready, ready_id)
        assert (
            rejected_retry.status_code == 503 and rejected_retry.json() == closed.json()
        )
        assert (await retry(platform, already, already_id)).json() == prior.json()
        assert (await retry(platform, ready, ready_id, role="peer")).status_code == 404
        assert not (await task_status(platform, str(ready.task_id)))["retry_available"]

        listings = (
            await platform.client.get(
                "/api/v1/tasks", headers=platform.headers["owner"]
            )
        ).json()
        assert listings["submissions_paused"] and len(listings["items"]) == 3
        target = already.model_copy(
            update={"task_id": accepted["task_id"], "generation": 1}
        )
        stopped = await cancel(platform, target, queued["id"])
        assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
        stream = await read_events(platform, accepted["task_id"])
        assert [event["type"] for event in frames(stream.text)] == [
            "task.submitted",
            "task.cancelled",
        ]


@mysql
@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires private Redis"
)
@pytest.mark.asyncio
async def test_drain_rebuilds_lost_redis_queue_from_mysql_without_manual_row_edits(
    task_platform, redis_process, monkeypatch
):
    calls = []
    monkeypatch.setattr(factory, "make_provider", lambda *_: FixtureProvider(calls))
    async with task_platform(**config(redis_process)) as platform:
        accepted = (await submit(platform, new_id())).json()
        task_id = accepted["task_id"]
        pause(platform, monkeypatch)
        redis = queue_client(platform.settings)
        relay = Relay(platform.sessions, redis, platform.settings)
        try:
            await relay.tick()
            mysql_state = await mysql_snapshot(platform.sessions)
            assert (
                mysql_state["tasks"]["queued"]
                == mysql_state["outbox_with_redis_error"]
                == 1
            )
            assert (
                mysql_state["oldest_open_outbox_seconds"] >= 0
                and not mysql_state["drained"]
            )
            assert await redis_snapshot(platform.settings) == {
                "reachable": False,
                "queued_addresses": None,
            }

            async def wait_for_delivery(sequence):
                async with asyncio.timeout(6):
                    while True:
                        await relay.tick()
                        record = await outbox_for(platform, task_id)
                        if (
                            record.status == "enqueued"
                            and record.dispatch_seq == sequence
                        ):
                            return
                        await asyncio.sleep(0.05)

            redis_process.start()
            await wait_for_delivery(1)
            assert (await redis_snapshot(platform.settings))["queued_addresses"] == 1
            redis_process.stop()
            redis_process.start()
            await redis.connection_pool.disconnect()
            assert (await redis_snapshot(platform.settings))["queued_addresses"] == 0
            await wait_for_delivery(2)
            assert (await mysql_snapshot(platform.sessions))["open_outbox"][
                "enqueued"
            ] == 1
            assert (await task_status(platform, task_id))["status"] == "queued"
            await run_burst(platform, executor_for(platform))
            assert len(calls) == 1
            assert (await task_status(platform, task_id))["status"] == "succeeded"
            final = await mysql_snapshot(platform.sessions)
            assert final["drained"] and final["tasks"]["succeeded"] == 1
            assert (
                final["outbox_with_redis_error"] == 0
                and final["oldest_open_outbox_seconds"] is None
            )
            assert (await redis_snapshot(platform.settings))["queued_addresses"] == 0
            assert MODEL_KEY not in str(final)
        finally:
            await redis.aclose(close_connection_pool=True)


@mysql
@pytest.mark.asyncio
async def test_inspection_counts_expired_work_and_keeps_review_visible_after_drain(
    task_platform, monkeypatch
):
    async with task_platform() as platform:
        running, run_id = await incoming(platform)
        ledger = await admit(platform, running)
        await ledger._start(CAPABILITY, {}, "unknown-test", None)
        waiting, waiting_id = await incoming(platform)
        await Relay(platform.sessions, None, platform.settings).claim()
        async with platform.sessions.begin() as db:
            await db.execute(
                update(TaskRun)
                .where(TaskRun.id == waiting_id)
                .values(queue_deadline_at=func.utc_timestamp(6))
            )
            await db.execute(
                update(TaskOutbox)
                .where(TaskOutbox.run_id == waiting_id)
                .values(claim_expires_at=func.utc_timestamp(6))
            )
        await expire_lease(platform, run_id, deadline=True)
        snapshot = await mysql_snapshot(platform.sessions)
        assert (snapshot["expired_run_leases"], snapshot["overdue_active_runs"]) == (
            1,
            1,
        )
        assert (snapshot["expired_outbox_claims"], snapshot["overdue_queued_runs"]) == (
            1,
            1,
        )
        assert snapshot["unknown_tool_executions"] == 0 and not snapshot["drained"]
        pause(platform, monkeypatch)
        await relay_for(platform).expire()
        final = await mysql_snapshot(platform.sessions)
        assert final["drained"] and final["unknown_tool_executions"] == 1
        assert final["tasks"]["needs_review"] == final["tasks"]["timed_out"] == 1
        assert str(waiting.task_id) not in str(final) and run_id not in str(final)
