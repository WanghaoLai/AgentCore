"""The workflow branch through the real API, MySQL and the existing Worker."""

import asyncio
import json
import os

import pytest
from app.db.task_schema import Task, TaskOutbox
from app.db.task_workflow import TaskWorkflowStep
from app.tasks.dispatch import RunMessage
from app.workflows import persistence
from nanobot.providers import factory
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_task_delivery_integration import FixtureProvider, task_status
from test_task_events import frames, read_events
from test_task_lifecycle_integration import executor_for
from test_task_recovery import expire_lease, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform

database_factory = _database_factory
task_platform = _task_platform
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
        reason="Requires disposable MySQL",
    ),
]
WORKFLOW = {"workflow_id": "prepare-analyze-validate", "version": 1}
PRIVATE_TOPIC = "private workflow topic fixture"


@pytest.fixture
def controlled(monkeypatch):
    calls = []
    monkeypatch.setattr(
        factory, "make_provider", lambda settings: FixtureProvider(calls)
    )
    return calls


async def submit_workflow(
    platform, key=None, *, workflow=WORKFLOW, topic=PRIVATE_TOPIC, role="owner"
):
    return await platform.client.post(
        "/api/v1/tasks",
        headers={**platform.headers[role], "Idempotency-Key": key or new_id()},
        json={
            "kind": "workflow",
            "agent_id": platform.graph["agent_id"],
            "workflow": workflow,
            "input": {"topic": topic},
        },
    )


async def submitted(platform, *, workflow=WORKFLOW):
    response = await submit_workflow(platform, workflow=workflow)
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    detail = await task_status(platform, task_id)
    return (
        task_id,
        detail["runs"][0]["id"],
        RunMessage(
            version=1,
            tenant_id=platform.graph["tenant_id"],
            task_id=task_id,
            generation=1,
        ),
    )


async def test_workflow_submission_requires_enablement_and_validated_input(
    task_platform, controlled
):
    async with task_platform() as platform:
        assert (await submit_workflow(platform)).status_code == 404
    async with task_platform(task_workflows_enabled=True) as platform:
        assert (await submit_workflow(platform, role="viewer")).status_code == 403
        assert (
            await submit_workflow(platform, workflow={**WORKFLOW, "version": 99})
        ).status_code == 404
        invalid = await submit_workflow(platform, topic={"secret": "canary"})
        assert invalid.status_code == 422 and "canary" not in invalid.text
        key = new_id()
        first, second = await asyncio.gather(
            submit_workflow(platform, key), submit_workflow(platform, key)
        )
        assert first.status_code == second.status_code == 202
        assert first.json() == second.json()
        assert (
            await submit_workflow(platform, key, topic="changed")
        ).status_code == 409
        task_id = first.json()["task_id"]
        async with platform.sessions() as db:
            task = await db.get(Task, task_id)
            assert PRIVATE_TOPIC not in task.input_ciphertext
            assert len((await db.scalars(select(TaskOutbox))).all()) == 1
        detail = await task_status(platform, task_id)
        assert detail["workflow"]["version"] == 1
        assert [step["state"] for step in detail["steps"]] == ["pending"] * 3
        assert PRIVATE_TOPIC not in json.dumps(detail)


async def test_workflow_worker_commits_each_step_and_replays_after_cursor(
    task_platform, controlled
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await asyncio.gather(
            executor_for(platform).execute(message),
            executor_for(platform).execute(message),
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "succeeded" and len(controlled) == 1
        assert [step["state"] for step in detail["steps"]] == ["succeeded"] * 3
        assert all(step["run_id"] == run_id for step in detail["steps"])
        async with platform.sessions() as db:
            sealed = [
                step.output_ciphertext
                for step in await db.scalars(select(TaskWorkflowStep))
            ]
        assert all(value and PRIVATE_TOPIC not in value for value in sealed)
        assert all("output_ciphertext" not in step for step in detail["steps"])
        events = frames((await read_events(platform, task_id)).text)
        transitions = [
            (event["type"], event["data"]["step_id"])
            for event in events
            if event["type"].startswith("task.step_")
        ]
        assert transitions == [
            (f"task.step_{phase}", step)
            for step in ("prepare", "analyze", "validate")
            for phase in ("started", "succeeded")
        ]
        cursor = next(
            event["seq"] for event in events if event["type"] == "task.step_started"
        )
        resumed = frames((await read_events(platform, task_id, cursor=cursor)).text)
        assert resumed == [event for event in events if int(event["seq"]) > int(cursor)]
        assert PRIVATE_TOPIC not in json.dumps(events)
        assert (await read_events(platform, task_id, role="peer")).status_code == 404


async def test_step_commit_failure_holds_successors_and_expiry_blocks_retry(
    task_platform, controlled, monkeypatch
):
    original = persistence.step_event

    def fault(repo, task, run, step, now, phase):
        original(repo, task, run, step, now, phase)
        if phase == "succeeded" and step.step_id == "prepare":
            raise OperationalError("fixture failed before commit", None, RuntimeError())

    monkeypatch.setattr(persistence, "step_event", fault)
    async with task_platform(task_workflows_enabled=True, task_max_runs=1) as platform:
        task_id, run_id, message = await submitted(platform)
        with pytest.raises(OperationalError):
            await executor_for(platform).execute(message)
        detail = await task_status(platform, task_id)
        assert [step["state"] for step in detail["steps"]] == [
            "running",
            "pending",
            "pending",
        ]
        assert not controlled
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        detail = await task_status(platform, task_id)
        assert detail["status"] == "needs_review" and detail["retry_available"] is False
        assert [step["state"] for step in detail["steps"]] == [
            "interrupted",
            "pending",
            "pending",
        ]
        retry = await platform.client.post(
            f"/api/v1/tasks/{task_id}/retry",
            headers=platform.headers["owner"],
            json={"generation": 1, "run_id": run_id},
        )
        assert retry.status_code == 409
        assert len(detail["runs"]) == 1
