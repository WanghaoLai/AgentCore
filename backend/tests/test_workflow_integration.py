"""Workflow boundaries exercised with the existing MySQL and nanobot paths."""

import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from app.auth import Identity, require_current_writer
from app.db.schema import Agent, Membership
from app.harness import HarnessConfig
from app.harness.governance import BudgetExecutionError
from app.harness.managers import MCPManager, MCPServerSpec
from app.runtime.configured import ConfiguredNanobotRuntime
from app.services.resources import resource
from app.tasks.repository import TaskRepository
from app.tasks.service import execution_request
from app.tasks.supervision import RunSupervisor
from app.tasks.tool_executions import ToolLedger
from app.workflows.execution import WorkflowExecution, WorkflowScope, WorkflowStepError
from fastapi import HTTPException
from nanobot.agent.tools.mcp import MCPToolWrapper
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from sqlalchemy import update
from test_task_lifecycle_integration import incoming
from test_task_submission_mysql import SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import receipts
from test_workflows import REF, execution, runner_for
from test_workflows import sample as _sample

database_factory = _database_factory
task_platform = _task_platform
sample = _sample
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
        reason="Requires disposable MySQL",
    ),
]


def scope_for(platform):
    return WorkflowScope(
        **{key: platform.graph[key] for key in ("tenant_id", "user_id", "agent_id")}
    )


async def test_deterministic_admission_respects_current_identity_resource_and_grant(
    task_platform, sample
):
    async with task_platform() as platform:
        scope = scope_for(platform)
        grants = {"prepare", "analyze", "validate"}

        async def authorize(bound, ref, step):
            identity = Identity(bound.user_id, bound.tenant_id, "member")
            try:
                async with platform.sessions.begin() as db:
                    await require_current_writer(db, identity)
                    await resource(db, Agent, bound.agent_id, identity)
            except HTTPException:
                return False
            return ref == REF and step.executor_id in grants

        runner = runner_for(sample)
        result = await runner.run(
            REF, {"topic": "x"}, execution(authorize=authorize, scope=scope)
        )
        assert result["validate"].output.verified
        for key in ("tenant_id", "user_id", "agent_id"):
            sample[0].clear()
            foreign = scope.model_copy(update={key: str(uuid4())})
            with pytest.raises(WorkflowStepError, match="prepare: admission_denied"):
                await runner.run(
                    REF, {"topic": "x"}, execution(authorize=authorize, scope=foreign)
                )
            assert sample[0] == []

        grants.remove("analyze")
        with pytest.raises(WorkflowStepError, match="analyze: admission_denied"):
            await runner.run(
                REF, {"topic": "x"}, execution(authorize=authorize, scope=scope)
            )
        assert [step for step, _ in sample[0]] == ["prepare"]

        sample[0].clear()
        async with platform.sessions.begin() as db:
            await db.execute(
                update(Membership)
                .where(
                    Membership.tenant_id == scope.tenant_id,
                    Membership.user_id == scope.user_id,
                )
                .values(role_code="viewer")
            )
        with pytest.raises(WorkflowStepError, match="prepare: admission_denied"):
            await runner.run(
                REF, {"topic": "x"}, execution(authorize=authorize, scope=scope)
            )
        assert sample[0] == []


@pytest.mark.parametrize("mode", ["success", "budget", "unknown"])
async def test_agent_step_uses_configured_runtime_supervisor_and_tool_ledger(
    task_platform, sample, monkeypatch, mode
):
    policy = HarnessConfig(
        enabled=False, max_model_attempts=1 if mode == "budget" else 2
    )
    async with task_platform(harness=policy) as platform:
        scope = scope_for(platform)
        manager = MCPManager(platform.settings.data_dir)
        revision, server = manager.save(
            scope.tenant_id,
            0,
            MCPServerSpec(
                name="knowledge", transport="knowledge", tools=["get_document"]
            ),
        )
        manager.select(scope.tenant_id, scope.agent_id, revision, (server.id,))
        tool_name = f"mcp_{server.id}_get_document"
        model_calls = []

        class Provider(LLMProvider):
            def __init__(self):
                super().__init__(provider_name="custom")

            def get_default_model(self):
                return "task-fixture"

            async def chat(self, messages, tools=None, **kwargs):
                model_calls.append(
                    (
                        [tool["function"]["name"] for tool in tools or ()],
                        [
                            (message["role"], str(message.get("content")))
                            for message in messages
                        ],
                    )
                )
                if len(model_calls) == 1:
                    return LLMResponse(
                        content=None,
                        finish_reason="tool_calls",
                        tool_calls=[
                            ToolCallRequest(
                                id="fixture-knowledge",
                                name=tool_name,
                                arguments={"document_id": "harness-overview"},
                            ),
                            ToolCallRequest(
                                id="fixture-message",
                                name="message",
                                arguments={"content": "ungranted"},
                            ),
                        ],
                    )
                return LLMResponse(content="controlled evidence", finish_reason="stop")

        async def forbidden(*args, **kwargs):
            pytest.fail("The durable tool policy admitted an ungranted tool")

        async def uncertain(*args, **kwargs):
            raise RuntimeError("controlled uncertain result")

        monkeypatch.setattr(factory, "make_provider", lambda settings: Provider())
        monkeypatch.setattr(MessageTool, "execute", forbidden)
        if mode == "unknown":
            monkeypatch.setattr(MCPToolWrapper, "execute", uncertain)

        message, run_id = await incoming(platform)
        worker_id = str(uuid4())
        lease = timedelta(seconds=15)
        lease_started = asyncio.get_running_loop().time()
        async with platform.sessions.begin() as db:
            repo = TaskRepository(db)
            run = await repo.claim(
                message.target,
                worker_id=worker_id,
                lease=lease,
                run_timeout=timedelta(seconds=10),
            )
            assert run.id == run_id
            request = await execution_request(
                db,
                run,
                settings=platform.settings,
                vault=platform.vault,
                signing_key=SIGNING_KEY,
            )
            await repo.mark_external_start(message.target, worker_id=worker_id)

        control = RunSupervisor(
            platform.sessions,
            message.target,
            worker_id,
            lease=lease,
            heartbeat=2,
            cleanup_timeout=2,
            lease_started=lease_started,
            run_timeout=10,
        )
        ledger = ToolLedger(
            platform.sessions,
            message.target,
            worker_id,
            SIGNING_KEY,
            control.ensure_active,
        )
        request = replace(
            request, model_admission=control.admit, tool_execution=ledger.execute
        )

        async def authorize(bound, ref, step):
            await control.admit()
            return bound == scope and ref == REF

        runtime = ConfiguredNanobotRuntime(platform.settings.data_dir, harness=policy)
        runner = runner_for(sample, runtime=runtime, agent=True)
        operation = runner.run(
            REF,
            {"topic": "evidence"},
            WorkflowExecution(scope, control.deadline, authorize, request),
        )
        if mode == "success":
            result = await control.execute(operation)
            assert result["validate"].output.answer == "controlled evidence"
        elif mode == "budget":
            with pytest.raises(BudgetExecutionError) as error:
                await control.execute(operation)
            assert error.value.reason == "budget_exceeded"
        else:
            with pytest.raises(ToolExecutionAborted, match="Tool outcome needs review"):
                await control.execute(operation)

        assert len(model_calls) == (2 if mode == "success" else 1)
        assert all(tools == [tool_name] for tools, _ in model_calls)
        assert any(
            role == "user" and "Analyze evidence" in content
            for role, content in model_calls[0][1]
        )
        if mode == "success":
            assert any(
                role == "tool" and "knowledge://" in content
                for role, content in model_calls[1][1]
            )
        assert [step for step, _ in sample[0]] == (
            ["prepare", "validate"] if mode == "success" else ["prepare"]
        )
        rows = await receipts(platform, message)
        assert len(rows) == 1
        assert rows[0].capability_id == f"knowledge:{server.id}:get_document"
        assert rows[0].state == ("unknown" if mode == "unknown" else "succeeded")
