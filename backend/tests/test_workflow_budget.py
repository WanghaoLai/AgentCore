"""Task-wide budget fences against real transactions and native call paths."""

import asyncio
from datetime import timedelta

import pytest
from app.db.task_workflow import TaskWorkflow, TaskWorkflowReservation
from app.harness import HarnessConfig
from app.harness.budget import BudgetLimitError
from app.harness.managers import MCPManager, MCPServerSpec
from app.runtime.configured import ConfiguredNanobotRuntime
from app.tasks.repository import TaskRepository
from app.workflows.budget import WorkflowBudget
from app.workflows.catalog import AnalysisInput
from app.workflows.execution import AgentInput
from app.workflows.persistence import change_step, step_query
from nanobot.agent.tools.mcp import MCPToolWrapper
from nanobot.providers import factory
from nanobot.providers.base import LLMResponse, LLMUsage, ToolCallRequest
from nanobot.utils import helpers
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from test_durable_workflows import controlled as _controlled
from test_durable_workflows import pytestmark as _mysql_marks
from test_durable_workflows import submitted
from test_task_delivery_integration import FixtureProvider, task_status
from test_task_lifecycle_integration import executor_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import receipts

database_factory = _database_factory
task_platform = _task_platform
controlled = _controlled
pytestmark = _mysql_marks

USAGE = LLMUsage.reported(input_tokens=4, output_tokens=2)


async def budget_rows(platform):
    async with platform.sessions() as db:
        return (await db.scalars(select(TaskWorkflowReservation))).all()


@pytest.mark.parametrize(
    "mode", ["success", "empty", "unknown", "reserve_error", "settle_error", "overrun"]
)
async def test_native_model_checks_persisted_reservation_and_frozen_token_cap(
    task_platform, controlled, monkeypatch, mode
):
    monkeypatch.setattr(helpers, "estimate_prompt_tokens_chain", lambda *args: (30, 30))
    async with task_platform(
        task_workflows_enabled=True,
        task_workflow_max_tokens=30 if mode == "empty" else 50,
    ) as platform:
        task_id, _, message = await submitted(platform)
        maximums = []

        class Provider(FixtureProvider):
            async def chat(self, **kwargs):
                maximums.append(kwargs["max_tokens"])
                [reservation] = await budget_rows(platform)
                assert (
                    reservation.state == "reserved"
                    and reservation.reserved_tokens == 50
                )
                usage = (
                    None
                    if mode == "unknown"
                    else LLMUsage.reported(input_tokens=50, output_tokens=1)
                    if mode == "overrun"
                    else USAGE
                )
                return LLMResponse(content="controlled reply", usage=usage)

        monkeypatch.setattr(
            factory, "make_provider", lambda settings: Provider(controlled)
        )
        failure = (
            "reserve"
            if mode == "reserve_error"
            else "settle"
            if mode == "settle_error"
            else None
        )
        if failure:
            original = getattr(WorkflowBudget, failure)

            async def fault(self, *args, **kwargs):
                await original(self, *args, **kwargs)
                raise OperationalError(
                    "controlled budget transaction rollback", None, RuntimeError()
                )

            monkeypatch.setattr(WorkflowBudget, failure, fault)

        worker = executor_for(platform)
        worker.settings = worker.settings.model_copy(
            update={"task_workflow_max_tokens": 10000}
        )
        await worker.execute(message)
        detail = await task_status(platform, task_id)
        if mode in {"empty", "reserve_error"}:
            assert maximums == [] and not await budget_rows(platform)
            assert detail["budget"]["tokens_charged"] == 0
        else:
            assert maximums == [20]
            [row] = await budget_rows(platform)
            assert row.state == (
                "unknown" if mode in {"unknown", "settle_error"} else "settled"
            )
            assert row.charged_tokens == {"success": 6, "overrun": 51}.get(mode, 50)
            assert detail["budget"]["tokens_charged"] == row.charged_tokens
        assert detail["budget"]["in_flight"] == 0
        assert detail["status"] == ("succeeded" if mode == "success" else "failed")
        assert detail["steps"][-1]["state"] == (
            "succeeded" if mode == "success" else "pending"
        )


async def test_concurrent_and_duplicate_reservations_cannot_reallocate_tokens(
    task_platform, controlled
):
    async with task_platform(
        task_workflows_enabled=True, task_workflow_max_tokens=40
    ) as platform:
        task_id, _, message = await submitted(platform)
        worker_id = new_id()
        target = message.target
        async with platform.sessions.begin() as db:
            repo = TaskRepository(db)
            run = await repo.claim(
                target,
                worker_id=worker_id,
                lease=timedelta(seconds=20),
                run_timeout=timedelta(seconds=20),
            )
            await repo.mark_external_start(target, worker_id=worker_id)
            await change_step(
                repo,
                target,
                worker_id,
                "prepare",
                key=SIGNING_KEY,
                input_payload=AnalysisInput(topic="fixture"),
            )
            await change_step(
                repo,
                target,
                worker_id,
                "prepare",
                key=SIGNING_KEY,
                output_json='{"message":"fixture"}',
                vault=platform.vault,
            )
            await change_step(
                repo,
                target,
                worker_id,
                "analyze",
                key=SIGNING_KEY,
                input_payload=AgentInput(message="fixture"),
            )
            _, agent, _ = (await db.scalars(step_query(run))).all()
        budget = WorkflowBudget(
            platform.sessions, target, worker_id, agent.id, lambda: None
        )

        async def reserve(operation_id):
            async with platform.sessions.begin() as db:
                repo = TaskRepository(db)
                task, run, _ = await repo.check_external_admission(
                    target, worker_id=worker_id
                )
                return await budget.reserve(
                    repo,
                    task,
                    run,
                    operation_id,
                    kind="model",
                    input_tokens=30,
                    output=10,
                )

        ids = (new_id(), new_id())
        outcomes = await asyncio.gather(
            *(reserve(key) for key in ids), return_exceptions=True
        )
        winner = ids[outcomes.index(10)]
        [denial] = [
            result for result in outcomes if isinstance(result, BudgetLimitError)
        ]
        assert denial.reason == "budget_exceeded"
        with pytest.raises(BudgetLimitError, match="configured limits"):
            await reserve(winner)

        async def settle(amount):
            async with platform.sessions.begin() as db:
                repo = TaskRepository(db)
                task, run, now = await repo.check_external_admission(
                    target, worker_id=worker_id
                )
                return await budget.settle(
                    repo, task, run, now, winner, kind="model", used=amount
                )

        assert await settle(6) is False
        assert await settle(6) is False
        with pytest.raises(BudgetLimitError):
            await settle(5)
        async with platform.sessions() as db:
            meta = await db.get(TaskWorkflow, (target.tenant_id, task_id))
            assert (meta.model_attempts, meta.tokens_charged) == (1, 6)


@pytest.mark.parametrize("mode", ["denied", "success", "unknown"])
async def test_native_tool_budget_and_tool_receipt_commit_together(
    task_platform, controlled, monkeypatch, mode
):
    frozen = HarnessConfig(max_tool_calls=0 if mode == "denied" else 1)
    async with task_platform(task_workflows_enabled=True, harness=frozen) as platform:
        manager = MCPManager(platform.settings.data_dir)
        revision, server = manager.save(
            platform.graph["tenant_id"],
            0,
            MCPServerSpec(
                name="knowledge", transport="knowledge", tools=["get_document"]
            ),
        )
        manager.select(
            platform.graph["tenant_id"],
            platform.graph["agent_id"],
            revision,
            (server.id,),
        )
        tool_name = f"mcp_{server.id}_get_document"
        tool_calls = []
        original = MCPToolWrapper.execute

        async def tool(self, **kwargs):
            tool_calls.append(1)
            [reserved] = [
                row for row in await budget_rows(platform) if row.kind == "tool"
            ]
            [receipt] = await receipts(platform, message)
            assert (
                reserved.id == receipt.id
                and reserved.state == "reserved"
                and receipt.state == "started"
            )
            if mode == "unknown":
                raise RuntimeError("controlled unknown tool")
            return await original(self, **kwargs)

        class Provider(FixtureProvider):
            async def chat(self, **kwargs):
                self.calls.append(1)
                if len(self.calls) == 1:
                    return LLMResponse(
                        content=None,
                        finish_reason="tool_calls",
                        usage=USAGE,
                        tool_calls=[
                            ToolCallRequest(
                                id="knowledge-fixture",
                                name=tool_name,
                                arguments={"document_id": "harness-overview"},
                            )
                        ],
                    )
                return LLMResponse(content="controlled evidence", usage=USAGE)

        monkeypatch.setattr(
            factory, "make_provider", lambda settings: Provider(controlled)
        )
        monkeypatch.setattr(MCPToolWrapper, "execute", tool)
        task_id, _, message = await submitted(platform)
        runtime = ConfiguredNanobotRuntime(
            platform.settings.data_dir, harness=HarnessConfig(max_tool_calls=10)
        )
        await executor_for(platform, runtime).execute(message)
        detail = await task_status(platform, task_id)
        budget = detail["budget"]
        assert budget["tool_calls"] == len(tool_calls) == (0 if mode == "denied" else 1)
        tool_rows = [row for row in await budget_rows(platform) if row.kind == "tool"]
        if mode == "denied":
            assert not tool_rows and not await receipts(platform, message)
            assert detail["status"] == "failed"
        else:
            [row] = tool_rows
            [receipt] = await receipts(platform, message)
            assert (row.state, receipt.state) == (
                ("settled", "succeeded")
                if mode == "success"
                else ("unknown", "unknown")
            )
            assert detail["status"] == (
                "succeeded" if mode == "success" else "needs_review"
            )
