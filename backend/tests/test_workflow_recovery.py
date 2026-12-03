"""Verified-prefix recovery with real MySQL execution evidence."""

import os

import pytest
from app.auth import Identity
from app.db.task_schema import Task, TaskEvent, TaskOutbox, TaskRun
from app.db.task_workflow import TaskWorkflow, TaskWorkflowReservation, TaskWorkflowStep
from app.tasks.dispatch import RUN_JOB, Relay, queue_client
from app.tasks.recovery import TaskRecovery
from app.tasks.service import execution_request
from app.tasks.state import TaskConflict
from app.workflows import durable
from app.workflows.persistence import step_query
from app.workflows.recovery import recovery_prefix
from nanobot.providers import factory
from nanobot.providers.base import LLMResponse, LLMUsage, ToolCallRequest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from test_durable_workflows import controlled as _controlled
from test_durable_workflows import pytestmark as _mysql_marks
from test_durable_workflows import submitted
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_events import frames, read_events
from test_task_lifecycle_integration import assistant, executor_for
from test_task_recovery import expire_lease, kill_worker, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import configure_knowledge
from test_workflow_isolation import MULTI

database_factory = _database_factory
task_platform = _task_platform
controlled = _controlled
redis_process = _redis_process
pytestmark = _mysql_marks


async def interrupt_at(platform, monkeypatch, message, run_id, *, step_id, after=False):
    original = durable.change_step

    async def fault(repo, target, worker_id, step, **kwargs):
        if step == step_id and (kwargs.get("output_json") is not None) == after:
            raise OperationalError(
                "controlled missing acknowledgement", None, RuntimeError()
            )
        return await original(repo, target, worker_id, step, **kwargs)

    with monkeypatch.context() as monkey:
        monkey.setattr(durable, "change_step", fault)
        with pytest.raises(OperationalError):
            await executor_for(platform).execute(message)
    await expire_lease(platform, run_id)
    await relay_for(platform).expire()


@pytest.mark.parametrize(
    "corrupt",
    [None, "ciphertext", "input", "event", "start_event", "revision", "legacy"],
)
async def test_planner_validates_checkpoint_and_current_definition(
    task_platform, controlled, monkeypatch, corrupt
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="validate")
        assert len(controlled) == 1
        async with platform.sessions.begin() as db:
            task = await db.get(Task, task_id)
            run = await db.get(TaskRun, run_id)
            meta = await db.get(TaskWorkflow, (task.tenant_id, task.id))
            rows = (await db.scalars(step_query(run))).all()
            first, agent, last = rows
            assert [row.state for row in rows] == ["succeeded", "succeeded", "pending"]
            assert (
                first.input_digest
                and agent.output_digest
                and not last.output_ciphertext
            )
            if corrupt == "ciphertext":
                agent.output_ciphertext = first.output_ciphertext
            elif corrupt == "input":
                agent.input_digest = "a" * 64
            elif corrupt == "event":
                await db.execute(
                    delete(TaskEvent).where(
                        TaskEvent.task_id == task_id,
                        TaskEvent.seq == agent.checkpoint_event_seq,
                    )
                )
            elif corrupt == "start_event":
                await db.execute(
                    delete(TaskEvent).where(
                        TaskEvent.task_id == task_id,
                        TaskEvent.event_type == "task.step_started",
                        TaskEvent.payload["step_id"].as_string() == "analyze",
                    )
                )
            elif corrupt == "revision":
                await db.execute(
                    update(TaskWorkflowStep)
                    .where(TaskWorkflowStep.id == agent.id)
                    .values(executor_revision="changed")
                )
            elif corrupt == "legacy":
                meta.recovery_version = None
            await db.flush()
            request = await execution_request(
                db,
                run,
                settings=platform.settings,
                vault=platform.vault,
                signing_key=SIGNING_KEY,
            )
            if corrupt:
                with pytest.raises(TaskConflict):
                    await recovery_prefix(
                        db, task, run, meta, request, platform.vault, SIGNING_KEY
                    )
            else:
                prefix = await recovery_prefix(
                    db, task, run, meta, request, platform.vault, SIGNING_KEY
                )
                assert [step.original.id for step in prefix] == [first.id, agent.id]
                assert prefix[-1].output.content == "result [REDACTED]"


async def retry_workflow(platform, message, run_id, *, role="owner"):
    return await platform.client.post(
        f"/api/v1/tasks/{message.task_id}/retry",
        json={"generation": message.generation, "run_id": run_id},
        headers=platform.headers[role],
    )


async def fault_final_result(platform, monkeypatch, message, run_id):
    from app.tasks import worker
    from app.tasks.state import TaskAction

    original = worker.project_action

    async def fail(db, target, action, **kwargs):
        result = await original(db, target, action, **kwargs)
        if action == TaskAction.SUCCEED:
            raise OperationalError(
                "controlled result projection rollback", None, RuntimeError()
            )
        return result

    with monkeypatch.context() as monkey:
        monkey.setattr(worker, "project_action", fail)
        with pytest.raises(OperationalError):
            await executor_for(platform).execute(message)
    await expire_lease(platform, run_id)
    await relay_for(platform).expire()


@pytest.mark.parametrize("all_committed", [False, True])
async def test_workflow_reuses_prefix_without_new_calls_and_projects_final_result(
    task_platform, controlled, monkeypatch, all_committed
):
    import asyncio

    from app.db.schema import Message
    from app.db.task_review import TaskReview
    from sqlalchemy import select
    from test_task_delivery_integration import task_status
    from test_task_events import frames, read_events

    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        if all_committed:
            await fault_final_result(platform, monkeypatch, message, run_id)
        else:
            await interrupt_at(
                platform, monkeypatch, message, run_id, step_id="validate"
            )
        assert len(controlled) == 1
        first, second = await asyncio.gather(
            retry_workflow(platform, message, run_id),
            retry_workflow(platform, message, run_id),
        )
        assert first.status_code == second.status_code == 202, (first.text, second.text)
        assert first.json() == second.json()
        successor = first.json()["run_id"]
        await executor_for(platform).execute(message)
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "succeeded" and detail["generation"] == 2
        assert detail["budget"]["model_attempts"] == len(controlled) == 1
        assert (
            detail["runs"][0]["run_deadline_at"] == detail["runs"][1]["run_deadline_at"]
        )
        async with platform.sessions() as db:
            new = await db.get(TaskRun, successor)
            old = await db.get(TaskRun, run_id)
            originals = (await db.scalars(step_query(old))).all()
            copies = (await db.scalars(step_query(new))).all()
            assert len((await db.scalars(select(TaskReview))).all()) == 1
            for original, copy in zip(originals[: 3 if all_committed else 2], copies):
                assert copy.source_step_id == original.id
                assert copy.output_ciphertext != original.output_ciphertext
                assert copy.runtime_id is copy.trace_id is copy.started_at is None
            result = await db.scalar(
                select(Message).where(
                    Message.run_id == run_id, Message.role == "assistant"
                )
            )
            assert (
                result.content == "result [REDACTED]" and result.status == "completed"
            )
        events = frames((await read_events(platform, task_id)).text)
        current = [event["type"] for event in events if event["generation"] == 2]
        assert current.count("task.step_reused") == (3 if all_committed else 2)
        assert current.count("task.step_started") == (0 if all_committed else 1)
        assert "task.workflow_budget_updated" not in current


@pytest.mark.parametrize("blocker", ["ciphertext", "role"])
async def test_worker_rechecks_recovery_before_dispatch(
    task_platform, controlled, monkeypatch, blocker
):
    from app.db.schema import Membership
    from test_task_delivery_integration import task_status

    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="validate")
        response = await retry_workflow(platform, message, run_id)
        assert response.status_code == 202
        async with platform.sessions.begin() as db:
            if blocker == "ciphertext":
                await db.execute(
                    update(TaskWorkflowStep)
                    .where(
                        TaskWorkflowStep.run_id == run_id,
                        TaskWorkflowStep.step_id == "analyze",
                    )
                    .values(output_ciphertext="invalid")
                )
            else:
                await db.execute(
                    update(Membership)
                    .where(Membership.user_id == platform.graph["user_id"])
                    .values(role_code="viewer")
                )
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "needs_review" and detail["generation"] == 2
        assert detail["runs"][-1]["reason"] == "checkpoint_unavailable"
        assert len(controlled) == 1 and detail["steps"][-1]["state"] == "pending"


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires disposable Redis"
)
async def test_sigkill_recovery_vs_restart_control(
    task_platform, redis_process, controlled, monkeypatch
):
    redis_process.start()

    class Provider(FixtureProvider):
        async def chat(self, **kwargs):
            self.calls.append(1)
            return LLMResponse(
                content="child response",
                usage=LLMUsage.reported(input_tokens=2, output_tokens=3),
            )

    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider(controlled))
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        task_id, run_id, message = await submitted(platform, workflow=MULTI)
        await kill_worker(platform, message, "workflow_prefix")
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        before = await task_status(platform, task_id)
        assert before["generation"] == 1 and before["retry_available"]
        assert before["budget"]["model_attempts"] == 1
        accepted = await retry_workflow(platform, message, run_id)
        assert accepted.status_code == 202, accepted.text

        redis = queue_client(platform.settings)
        try:
            await Relay(platform.sessions, redis, platform.settings).tick()
            [job] = await redis.queued_jobs(
                queue_name=platform.settings.task_queue_name
            )
            [payload] = job.args
            assert payload == message.model_copy(update={"generation": 2}).model_dump(
                mode="json"
            )
            await redis.enqueue_job(
                RUN_JOB,
                payload,
                _job_id=new_id(),
                _queue_name=platform.settings.task_queue_name,
            )
            await executor_for(platform).execute(message)
            await run_burst(platform, executor_for(platform))
        finally:
            await redis.aclose(close_connection_pool=True)

        resumed = await task_status(platform, task_id)
        assert resumed["status"] == "succeeded"
        assert (
            resumed["budget"]["model_attempts"] == 2
            and resumed["budget"]["tokens_charged"] == 10
        )
        assert len(controlled) == 1
        reused = [step for step in resumed["steps"] if step["source"]]
        assert [step["step_id"] for step in reused] == [
            "prepare",
            "analyze",
            "prepare-review",
        ]
        assert all(
            step["source"]["generation"] == 1 and step["checkpoint_event_id"]
            for step in reused
        )
        events = frames((await read_events(platform, task_id)).text)
        queued = next(
            event
            for event in events
            if event["type"] == "task.workflow_recovery_queued"
        )
        resumed_events = frames(
            (await read_events(platform, task_id, cursor=queued["seq"])).text
        )
        assert (
            len(
                [
                    event
                    for event in resumed_events
                    if event["type"] == "task.step_reused"
                ]
            )
            == 3
        )

        controlled.clear()
        fresh_task, fresh_run, fresh_message = await submitted(platform, workflow=MULTI)
        await executor_for(platform).execute(fresh_message)
        fresh = await task_status(platform, fresh_task)
        assert fresh["status"] == "succeeded" and len(controlled) == 2
        assert fresh["budget"]["tokens_charged"] == 10
        assert (
            (await assistant(platform, run_id)).content
            == (await assistant(platform, fresh_run)).content
            == "child response"
        )


async def test_recovery_flattens_original_provenance_across_three_generations(
    task_platform, controlled, monkeypatch
):
    async with task_platform(task_workflows_enabled=True, task_max_runs=3) as platform:
        task_id, run_id, message = await submitted(platform, workflow=MULTI)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="review")
        second = await retry_workflow(platform, message, run_id)
        assert second.status_code == 202
        run2 = second.json()["run_id"]
        message2 = message.model_copy(update={"generation": 2})
        await interrupt_at(platform, monkeypatch, message2, run2, step_id="validate")
        third = await retry_workflow(platform, message2, run2)
        assert third.status_code == 202, third.text
        await executor_for(platform).execute(
            message2.model_copy(update={"generation": 3})
        )
        detail = await task_status(platform, task_id)
        assert (
            detail["status"] == "succeeded"
            and detail["budget"]["model_attempts"] == len(controlled) == 2
        )
        last = [step for step in detail["steps"] if step["generation"] == 3]
        assert [
            step["source"]["generation"] if step["source"] else None for step in last
        ] == [1, 1, 1, 2, None]
        assert all(step["runtime_id"] is None for step in last)


@pytest.mark.parametrize(
    "blocker",
    [
        None,
        "budget_unknown",
        "missing_model_event",
        "missing_tool_event",
        "stopped",
        "deadline",
    ],
)
async def test_workflow_review_validates_budget_read_only_receipts_and_stop_fences(
    task_platform, controlled, monkeypatch, blocker
):
    class Provider(FixtureProvider):
        async def chat(self, messages, tools=None, **kwargs):
            self.calls.append(1)
            usage = LLMUsage.reported(input_tokens=2, output_tokens=3)
            if messages[-1]["role"] != "tool":
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    usage=usage,
                    tool_calls=[
                        ToolCallRequest(
                            id="checkpoint-tool",
                            name=tools[0]["function"]["name"],
                            arguments={"document_id": "harness-overview"},
                        )
                    ],
                )
            return LLMResponse(content="tool result verified", usage=usage)

    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider(controlled))
    async with task_platform(task_workflows_enabled=True) as platform:
        configure_knowledge(platform)
        task_id, run_id, message = await submitted(platform)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="validate")
        assert len(controlled) == 2
        assert (
            await retry_workflow(platform, message, run_id, role="viewer")
        ).status_code == 403
        async with platform.sessions.begin() as db:
            if blocker == "budget_unknown":
                await db.execute(
                    update(TaskWorkflowReservation)
                    .where(
                        TaskWorkflowReservation.run_id == run_id,
                        TaskWorkflowReservation.kind == "model",
                    )
                    .values(state="unknown")
                )
            elif blocker == "missing_model_event":
                await db.execute(
                    delete(TaskEvent).where(
                        TaskEvent.task_id == task_id,
                        TaskEvent.event_type == "task.workflow_budget_updated",
                    )
                )
            elif blocker == "missing_tool_event":
                await db.execute(
                    update(TaskEvent)
                    .where(
                        TaskEvent.task_id == task_id,
                        TaskEvent.event_type == "tool.execution_started",
                    )
                    .values(event_type="tool.execution_succeeded")
                )
            elif blocker == "stopped":
                await db.execute(
                    update(Task)
                    .where(Task.id == task_id)
                    .values(stop_intent="user_cancelled")
                )
            elif blocker == "deadline":
                await db.execute(
                    update(TaskRun)
                    .where(TaskRun.id == run_id)
                    .values(run_deadline_at=func.utc_timestamp(6))
                )
        before = await task_status(platform, task_id)
        response = await retry_workflow(platform, message, run_id)
        assert response.status_code == (409 if blocker else 202), response.text
        if not blocker:
            await executor_for(platform).execute(
                message.model_copy(update={"generation": 2})
            )
        detail = await task_status(platform, task_id)
        assert detail["generation"] == (1 if blocker else 2)
        assert (
            detail["budget"]["tokens_charged"]
            == before["budget"]["tokens_charged"]
            == 10
        )
        assert detail["budget"]["tool_calls"] == 1 and len(controlled) == 2


async def test_review_projection_failure_rolls_back_entire_successor(
    task_platform, controlled, monkeypatch
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="validate")
        recovery = TaskRecovery(platform.settings, platform.vault, SIGNING_KEY)
        original = recovery._reopen_message

        async def broken(db, successor):
            await original(db, successor)
            raise OperationalError(
                "controlled retry transaction rollback", None, RuntimeError()
            )

        monkeypatch.setattr(recovery, "_reopen_message", broken)
        identity = Identity(
            platform.graph["user_id"], platform.graph["tenant_id"], "member"
        )
        async with platform.sessions.begin() as db:
            with pytest.raises(OperationalError):
                await recovery.request_retry(
                    db, identity, task_id, generation=1, run_id=run_id
                )
            await db.rollback()
        detail = await task_status(platform, task_id)
        assert (
            detail["status"] == "needs_review"
            and detail["generation"] == 1
            and not detail["reviews"]
        )
        async with platform.sessions() as db:
            assert len((await db.scalars(select(TaskOutbox))).all()) == 1
        assert (await assistant(platform, run_id)).status == "failed"


@pytest.mark.parametrize("cancel_after", [False, True])
async def test_zero_prefix_recovery_and_queued_cancellation(
    task_platform, controlled, monkeypatch, cancel_after
):
    from test_task_lifecycle_integration import cancel

    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await interrupt_at(
            platform, monkeypatch, message, run_id, step_id="prepare", after=True
        )
        assert not controlled
        accepted = await retry_workflow(platform, message, run_id)
        assert accepted.status_code == 202, accepted.text
        successor = message.model_copy(update={"generation": 2})
        if cancel_after:
            response = await cancel(platform, successor, accepted.json()["run_id"])
            assert response.status_code == 200
        await executor_for(platform).execute(successor)
        detail = await task_status(platform, task_id)
        assert detail["status"] == ("cancelled" if cancel_after else "succeeded")
        assert not any(step["source"] for step in detail["steps"])
        assert (
            detail["budget"]["model_attempts"]
            == len(controlled)
            == (0 if cancel_after else 1)
        )
