"""Multiple Agent Steps, actual worker delivery and interruption evidence."""

import asyncio
import os
from uuid import UUID, uuid5

import pytest
from app.db.schema import Message
from app.harness import HarnessConfig, current_run_context
from app.runtime.storage import runtime_parts
from app.tasks.dispatch import RUN_JOB, Relay, queue_client
from app.tasks.inspection import storage_dry_run
from app.tasks.repository import TaskRepository
from app.tasks.state import TaskConflict
from app.workflows.persistence import change_step
from nanobot.providers import factory
from nanobot.providers.base import LLMResponse, ToolCallRequest
from nanobot.utils import helpers
from sqlalchemy import select
from test_durable_workflows import PRIVATE_TOPIC, WORKFLOW, submitted
from test_durable_workflows import controlled as _controlled
from test_durable_workflows import pytestmark as _mysql_marks
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_lifecycle_integration import cancel, executor_for
from test_task_recovery import expire_lease, kill_worker, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import configure_knowledge, receipts
from test_workflow_budget import USAGE, budget_rows

database_factory = _database_factory
task_platform = _task_platform
controlled = _controlled
redis_process = _redis_process
pytestmark = _mysql_marks
MULTI = {**WORKFLOW, "version": 2}


@pytest.mark.parametrize("mode", ["success", "models", "tools", "tokens"])
async def test_multiple_agent_steps_use_distinct_native_state_and_one_budget(
    task_platform, controlled, monkeypatch, mode
):
    policy = HarnessConfig(
        max_model_attempts=3 if mode == "models" else 4,
        max_tool_calls=1 if mode == "tools" else 2,
    )
    monkeypatch.setattr(helpers, "estimate_prompt_tokens_chain", lambda *args: (20, 20))
    async with task_platform(
        task_workflows_enabled=True,
        harness=policy,
        task_workflow_max_tokens=31 if mode == "tokens" else 512,
    ) as platform:
        configure_knowledge(platform)
        requests = []

        class Provider(FixtureProvider):
            async def chat(self, messages, tools=None, **kwargs):
                context = current_run_context()
                requests.append((context, str(messages)))
                if messages[-1]["role"] != "tool":
                    return LLMResponse(
                        content=None,
                        finish_reason="tool_calls",
                        usage=USAGE,
                        tool_calls=[
                            ToolCallRequest(
                                id="same-native-id",
                                name=tools[0]["function"]["name"],
                                arguments={"document_id": "harness-overview"},
                            )
                        ],
                    )
                return LLMResponse(content="controlled analysis", usage=USAGE)

        monkeypatch.setattr(
            factory, "make_provider", lambda settings: Provider(controlled)
        )
        task_id, run_id, message = await submitted(platform, workflow=MULTI)
        await executor_for(platform).execute(message)
        detail = await task_status(platform, task_id)
        assert detail["status"] == ("succeeded" if mode == "success" else "failed")
        first, second = [step for step in detail["steps"] if step["kind"] == "agent"]
        assert first["state"] == "succeeded"
        assert second["state"] == ("succeeded" if mode == "success" else "failed")
        assert (
            first["id"] != second["id"] and first["runtime_id"] != second["runtime_id"]
        )
        assert all(
            step["run_id"] == run_id and step["runtime_id"] != run_id
            for step in (first, second)
        )
        expected_calls = {
            "success": (4, 2),
            "models": (3, 2),
            "tools": (3, 1),
            "tokens": (2, 1),
        }
        attempted, invoked = expected_calls[mode]
        assert len(requests) == detail["budget"]["model_attempts"] == attempted
        assert detail["budget"]["tool_calls"] == invoked
        assert detail["budget"]["tokens_charged"] == USAGE.total_tokens * attempted

        entries = await receipts(platform, message)
        assert len(entries) == invoked
        expected = {
            str(uuid5(UUID(step["runtime_id"]), "same-native-id"))
            for step in (first, second)[:invoked]
        }
        assert {entry.invocation_id for entry in entries} == expected
        reservations = await budget_rows(platform)
        assert {row.id for row in reservations if row.kind == "tool"} == {
            entry.id for entry in entries
        }
        if attempted > 2:
            assert requests[0][0].session_id != requests[2][0].session_id
            assert (
                requests[0][0].run_id == first["runtime_id"]
                and requests[2][0].run_id == second["runtime_id"]
            )
            assert (
                PRIVATE_TOPIC in requests[0][1] and PRIVATE_TOPIC not in requests[2][1]
            )
            assert (
                "Review this analysis" in requests[2][1]
                and "controlled analysis" in requests[2][1]
            )

        bases = [
            platform.settings.data_dir.joinpath(
                *runtime_parts(
                    platform.graph["tenant_id"],
                    platform.graph["agent_id"],
                    platform.graph["user_id"],
                    task_id=task_id,
                    run_id=step["runtime_id"],
                )
            )
            for step in (first, second)
        ]
        assert bases[0] != bases[1] and all(
            list(base.glob("knowledge-*.json")) for base in bases
        )
        if mode == "success":
            assert all(list((base / "sessions").iterdir()) for base in bases)
        storage = await storage_dry_run(
            platform.sessions, platform.settings.data_dir, 30
        )
        assert storage["workflow_runtime_storage"]["retained_by_age"] == 2


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires private Redis"
)
async def test_workflow_redis_reuses_address_and_duplicate_delivery_has_one_result(
    task_platform, redis_process, controlled
):
    redis_process.start()
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        task_id, run_id, _ = await submitted(platform)
        redis = queue_client(platform.settings)
        try:
            await Relay(platform.sessions, redis, platform.settings).tick()
            [job] = await redis.queued_jobs(
                queue_name=platform.settings.task_queue_name
            )
            [address] = job.args
            assert address == {
                "version": 1,
                "tenant_id": platform.graph["tenant_id"],
                "task_id": task_id,
                "generation": 1,
            }
            await redis.enqueue_job(
                RUN_JOB,
                address,
                _job_id=new_id(),
                _queue_name=platform.settings.task_queue_name,
            )
            await asyncio.gather(
                *(run_burst(platform, executor_for(platform)) for _ in range(2))
            )
            detail = await task_status(platform, task_id)
            assert detail["status"] == "succeeded" and len(controlled) == 1
            async with platform.sessions() as db:
                answer = await db.scalar(
                    select(Message).where(
                        Message.run_id == run_id, Message.role == "assistant"
                    )
                )
                assert answer.status == "completed" and "[REDACTED]" in answer.content
        finally:
            await redis.aclose(close_connection_pool=True)


async def test_cancel_wins_against_inflight_workflow_model(
    task_platform, controlled, monkeypatch
):
    entered = asyncio.Event()

    class AwaitProvider(FixtureProvider):
        async def chat(self, **kwargs):
            entered.set()
            await asyncio.Future()

    monkeypatch.setattr(
        factory, "make_provider", lambda settings: AwaitProvider(controlled)
    )
    async with task_platform(
        task_workflows_enabled=True, task_heartbeat_s=0.1, task_lease_s=2
    ) as platform:
        task_id, run_id, message = await submitted(platform)
        worker = executor_for(platform)
        running = asyncio.create_task(worker.execute(message))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            response = await cancel(platform, message, run_id)
            assert response.status_code == 202
            await asyncio.wait_for(running, 8)
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
        detail = await task_status(platform, task_id)
        assert detail["status"] == "cancelled"
        assert [step["state"] for step in detail["steps"]] == [
            "succeeded",
            "interrupted",
            "pending",
        ]
        [reservation] = await budget_rows(platform)
        assert (
            reservation.state == "unknown"
            and reservation.charged_tokens == reservation.reserved_tokens
        )
        async with platform.sessions.begin() as db:
            with pytest.raises(TaskConflict):
                await change_step(
                    TaskRepository(db),
                    message.target,
                    worker.worker_id,
                    "analyze",
                    key=worker.signing_key,
                    output_json="late",
                    vault=platform.vault,
                )


async def test_killed_workflow_retains_debit_and_cannot_be_replayed(
    task_platform, controlled
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform)
        await kill_worker(platform, message, "workflow_model")
        [reservation] = await budget_rows(platform)
        assert reservation.state == "reserved" and reservation.charged_tokens > 0
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        await executor_for(platform).execute(message)
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        detail = await task_status(platform, task_id)
        assert detail["status"] == "needs_review" and len(detail["runs"]) == 1
        assert detail["budget"]["tokens_charged"] == reservation.charged_tokens
        assert detail["budget"]["unknown"] == 1 and not controlled
        assert detail["steps"][1]["state"] == "interrupted"
        assert not detail["retry_available"]
