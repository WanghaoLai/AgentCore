"""Exercise operator decisions against real MySQL locks and commit boundaries."""

import asyncio
import os
from datetime import timedelta

import pytest
from app.db.task_review import TaskReview
from app.db.task_schema import Task, TaskOutbox
from app.runtime.storage import runtime_parts
from app.services.resources import now
from app.tasks.inspection import storage_dry_run
from app.tasks.repository import TaskRepository
from app.tasks.service import project_action
from app.tasks.state import TaskAction, TaskReason
from nanobot.agent.tools.registry import ToolExecutionAborted
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_task_delivery_integration import task_status
from test_task_events import frames, read_events
from test_task_lifecycle_integration import assistant, event_names, incoming
from test_task_recovery import change_model, claim, expire_lease
from test_task_schema_mysql import new_id
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import ARGS, CAPABILITY, admit, receipts, retry

database_factory = _database_factory
task_platform = _task_platform
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)


def close_review(platform, message, run_id, *, role="owner", generation=None):
    return platform.client.post(
        f"/api/v1/tasks/{message.task_id}/review/close",
        headers=platform.headers[role],
        json={"generation": generation or message.generation, "run_id": run_id},
    )


async def pending_review(platform, *, stop=None):
    message, run_id = await incoming(platform)
    await claim(platform, message)
    await expire_lease(platform, run_id, deadline=stop == TaskAction.TIMEOUT)
    async with platform.sessions.begin() as db:
        if stop:
            await TaskRepository(db).transition(message.target, stop)
        await project_action(
            db,
            message.target,
            TaskAction.INTERRUPT,
            interrupt_reason=TaskReason.LEASE_EXPIRED,
        )
    return message, run_id


async def deliveries(platform, task_id):
    async with platform.sessions() as db:
        return (
            await db.execute(
                select(TaskOutbox.generation, TaskOutbox.status)
                .where(TaskOutbox.task_id == task_id)
                .order_by(TaskOutbox.generation)
            )
        ).all()


@pytest.mark.asyncio
async def test_close_is_scoped_and_replays_one_event_with_unknown_receipt(
    task_platform,
):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        task_id = str(message.task_id)
        assert (await close_review(platform, message, run_id)).status_code == 409
        ledger = await admit(platform, message)

        async def lost_response(_):
            raise TimeoutError("private transport detail")

        with pytest.raises(ToolExecutionAborted):
            await ledger.execute(CAPABILITY, ARGS, "fixture-call", lost_response)
        async with platform.sessions.begin() as db:
            await project_action(
                db, message.target, TaskAction.SUCCEED, worker_id="test-worker"
            )

        initial = await task_status(platform, task_id)
        assert initial["status"] == "needs_review" and initial["close_review_available"]
        assert not initial["retry_available"] and initial["reviews"] == []
        [receipt] = await receipts(platform, message)
        assert receipt.state == "unknown"
        assert (await retry(platform, message, run_id)).status_code == 409
        for role, code in (("peer", 404), ("stranger", 404), ("viewer", 403)):
            assert (
                await close_review(platform, message, run_id, role=role)
            ).status_code == code
        assert (await close_review(platform, message, new_id())).status_code == 409
        assert (
            await close_review(platform, message, run_id, generation=2)
        ).status_code == 409
        previous_message = await assistant(platform, run_id)
        assert previous_message.status == "failed"

        first, duplicate = await asyncio.gather(
            close_review(platform, message, run_id),
            close_review(platform, message, run_id),
        )
        assert first.status_code == duplicate.status_code == 200
        assert (
            first.json() == duplicate.json()
            and first.headers["cache-control"] == "no-store"
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "failed" and not detail["close_review_available"]
        assert (
            detail["deadline_at"] == initial["deadline_at"]
            and detail["max_runs"] == initial["max_runs"]
        )
        assert detail["runs"] == initial["runs"]
        [review] = detail["reviews"]
        assert review == {
            "run_id": run_id,
            "generation": 1,
            "actor_user_id": platform.graph["user_id"],
            "decision": "close",
            "result_status": "failed",
            "created_at": detail["finished_at"],
        }
        projection = await assistant(platform, run_id)
        assert (projection.status, projection.error_code, projection.updated_at) == (
            previous_message.status,
            previous_message.error_code,
            previous_message.updated_at,
        )
        assert await deliveries(platform, task_id) == [(1, "closed")]
        replay = await read_events(platform, task_id, cursor=initial["last_event_id"])
        [event] = frames(replay.text)
        assert (
            event["type"] == "task.review_closed"
            and event["seq"] == detail["last_event_id"]
        )
        assert event["run_id"] == run_id and event["data"]["task_status"] == "failed"
        assert "actor_user_id" not in replay.text and ARGS["value"] not in replay.text
        assert (
            await read_events(platform, task_id, cursor=event["seq"])
        ).status_code == 204
        assert (await retry(platform, message, run_id)).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", ["close", "retry"])
async def test_close_and_retry_serialize_on_task_lock(
    task_platform, monkeypatch, winner
):
    async with task_platform() as platform:
        message, run_id = await pending_review(platform)
        task_id = str(message.task_id)
        entered, release = asyncio.Event(), asyncio.Event()
        method = "transition" if winner == "close" else "retry"
        original = getattr(TaskRepository, method)

        async def hold(repo, *args, **kwargs):
            result = await original(repo, *args, **kwargs)
            entered.set()
            await release.wait()
            return result

        monkeypatch.setattr(TaskRepository, method, hold)
        actions = {"close": close_review, "retry": retry}
        first = asyncio.create_task(actions[winner](platform, message, run_id))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            other = "retry" if winner == "close" else "close"
            second = asyncio.ensure_future(actions[other](platform, message, run_id))
            await asyncio.sleep(0.05)
            assert not second.done()
        finally:
            release.set()
        accepted, rejected = await asyncio.wait_for(
            asyncio.gather(first, second), timeout=5
        )
        assert rejected.status_code == 409
        assert accepted.status_code == (200 if winner == "close" else 202)
        detail = await task_status(platform, task_id)
        [review] = detail["reviews"]
        assert review["decision"] == winner and review["run_id"] == run_id
        events = await event_names(platform, message)
        if winner == "close":
            assert (
                events[-1] == "task.review_closed" and "task.retry_queued" not in events
            )
            assert await deliveries(platform, task_id) == [(1, "closed")]
        else:
            assert (
                events[-1] == "task.retry_queued" and "task.review_closed" not in events
            )
            assert await deliveries(platform, task_id) == [
                (1, "closed"),
                (2, "pending"),
            ]
            assert (await assistant(platform, run_id)).status == "streaming"
            duplicate = await retry(platform, message, run_id)
            assert duplicate.json() == accepted.json()
            assert (await task_status(platform, task_id))["reviews"] == [review]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [close_review, retry], ids=["close", "retry"])
async def test_commit_failure_rolls_back_review_and_side_effects(
    task_platform, monkeypatch, action
):
    async with task_platform() as platform:
        message, run_id = await pending_review(platform)
        task_id = str(message.task_id)
        initial = await task_status(platform, task_id)
        original = AsyncSession.commit

        async def fail_once(db):
            if any(isinstance(row, TaskReview) for row in db.new):
                await db.flush()
                raise RuntimeError("injected pre-commit failure")
            await original(db)

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", fail_once)
            with pytest.raises(RuntimeError, match="injected pre-commit failure"):
                await action(platform, message, run_id)
        assert await task_status(platform, task_id) == initial
        assert (await assistant(platform, run_id)).status == "failed"
        assert await deliveries(platform, task_id) == [(1, "closed")]
        assert (await action(platform, message, run_id)).status_code in (200, 202)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop", "outcome"),
    [(TaskAction.CANCEL, "cancelled"), (TaskAction.TIMEOUT, "timed_out")],
)
async def test_close_honors_existing_stop_intent(task_platform, stop, outcome):
    async with task_platform() as platform:
        message, run_id = await pending_review(platform, stop=stop)
        assert (await retry(platform, message, run_id)).status_code == 409
        response = await close_review(platform, message, run_id)
        assert response.status_code == 200 and response.json()["status"] == outcome
        detail = await task_status(platform, str(message.task_id))
        assert detail["reviews"][0]["result_status"] == outcome
        assert detail["runs"][0]["status"] == "interrupted"
        assert (await assistant(platform, run_id)).status == "failed"


@pytest.mark.asyncio
async def test_closed_review_keeps_failed_run_directory_after_retention(task_platform):
    async with task_platform() as platform:
        message, run_id = await incoming(platform)
        await claim(platform, message)
        async with platform.sessions.begin() as db:
            await project_action(
                db, message.target, TaskAction.REVIEW_FAILURE, worker_id="test-worker"
            )
            task = await db.get(Task, str(message.task_id))
            parts = runtime_parts(
                task.tenant_id,
                task.agent_id,
                task.user_id,
                task_id=task.id,
                run_id=run_id,
            )
        async with platform.sessions.begin() as db:
            await change_model(platform, db)
        assert (await retry(platform, message, run_id)).status_code == 409
        data_dir = platform.settings.data_dir
        path = data_dir.joinpath(*parts)
        path.mkdir(parents=True)
        evidence = path / "evidence.txt"
        evidence.write_text("preserve evidence")
        response = await close_review(platform, message, run_id)
        assert response.status_code == 200
        async with platform.sessions.begin() as db:
            task = await db.get(Task, str(message.task_id))
            task.finished_at = now() - timedelta(days=45)
        deleted = await platform.client.delete(
            f"/api/v1/sessions/{response.json()['session_id']}",
            headers=platform.headers["owner"],
        )
        assert deleted.status_code == 409
        report = await storage_dry_run(platform.sessions, data_dir, 30)
        assert report["run_storage"]["protected"] == 1
        assert report["run_storage"]["expired_present"] == 0
        assert evidence.read_text() == "preserve evidence"
