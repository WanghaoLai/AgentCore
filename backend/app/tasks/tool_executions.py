"""Persist tool admission and outcomes at the actual native execution boundary."""

import hmac
import json
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.registry import ToolExecutionAborted
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db.task_schema import ToolExecution
from app.tasks.repository import TaskRepository
from app.tasks.state import TaskConflict


def _scoped_digest(key, tenant_id, task_id, purpose, *values):
    payload = json.dumps(
        [purpose, tenant_id, task_id, *values],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode()
    if len(payload) > 65536:
        raise ValueError("Tool execution data exceeds its bounds")
    return hmac.digest(key, payload, "sha256").hex()


def tool_arguments_digest(
    key, tenant_id, task_id, capability, params, *, retention=None
):
    return _scoped_digest(
        key, tenant_id, task_id, "tool-arguments-v1", *capability, retention, params
    )


@dataclass(frozen=True, slots=True)
class OperationIdentity:
    """Supplied by an audited adapter with downstream key support and retention."""

    business_id: str = field(repr=False)
    retention: timedelta


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    execution_id: str
    operation_key: str | None = field(repr=False)


class ToolLedger:
    def __init__(
        self,
        sessions,
        target,
        worker_id,
        signing_key,
        ensure_active,
        *,
        runtime_id=None,
        workflow_budget=None,
    ):
        self.sessions = sessions
        self.target = target
        self.worker_id = worker_id
        self.signing_key = signing_key.encode()
        self.ensure_active = ensure_active
        self.runtime_id = runtime_id
        self.workflow_budget = workflow_budget

    async def execute(
        self, capability, params, call_id, invoke, *, operation=None, read_only=False
    ):
        try:
            if read_only and operation is not None:
                raise ValueError("Read-only tools do not declare business operations")
            execution = await self._start(capability, params, call_id, operation)
        except (ValueError, TypeError, TaskConflict, SQLAlchemyError, RecursionError):
            raise ToolExecutionAborted("Tool admission could not be recorded") from None
        self.ensure_active()
        try:
            result = await invoke(ToolInvocation(execution.id, execution.operation_key))
        except Exception:  # noqa: BLE001 - A tool exception cannot prove its effects.
            await self._finish(execution.id, "unknown")
            raise ToolExecutionAborted("Tool outcome needs review") from None
        if isinstance(result, ToolResult) and result.is_error:
            state = "failed_known_no_effect" if read_only else "unknown"
        else:
            state = "succeeded"
        await self._finish(execution.id, state)
        if state == "unknown":
            raise ToolExecutionAborted("Tool outcome needs review")
        return result

    async def _start(self, capability, params, call_id, operation):
        if not isinstance(call_id, str) or not 1 <= len(call_id) <= 512:
            raise ValueError("A bounded tool call identity is required")
        cap_id, revision = capability
        op_key = None
        retention = None
        if operation is not None:
            if not 1 <= len(
                operation.business_id
            ) <= 512 or operation.retention <= timedelta(0):
                raise ValueError("Invalid operation contract")
            op_key = _scoped_digest(
                self.signing_key,
                self.target.tenant_id,
                self.target.task_id,
                "tool-operation-v1",
                cap_id,
                operation.business_id,
            )
            retention = (
                operation.retention.days,
                operation.retention.seconds,
                operation.retention.microseconds,
            )
        arguments_hmac = tool_arguments_digest(
            self.signing_key,
            self.target.tenant_id,
            self.target.task_id,
            capability,
            params,
            retention=retention,
        )
        async with self.sessions.begin() as db:
            repo = TaskRepository(db)
            task, run, now = await repo.check_external_admission(
                self.target, worker_id=self.worker_id, for_new_work=True
            )
            invocation_id = str(uuid5(UUID(self.runtime_id or run.id), call_id))
            base = select(ToolExecution).where(
                ToolExecution.tenant_id == task.tenant_id
            )
            if (
                await db.scalar(
                    base.where(
                        ToolExecution.run_id == run.id,
                        ToolExecution.invocation_id == invocation_id,
                    ).with_for_update()
                )
                is not None
            ):
                raise TaskConflict("Tool call was already admitted")
            if (
                await db.scalar(
                    select(ToolExecution.id)
                    .where(
                        ToolExecution.tenant_id == task.tenant_id,
                        ToolExecution.task_id == task.id,
                        ToolExecution.state == "unknown",
                    )
                    .limit(1)
                    .with_for_update()
                )
                is not None
            ):
                raise TaskConflict("An earlier tool outcome needs review")
            owner = None
            if op_key is not None:
                owner = await db.scalar(
                    base.where(
                        ToolExecution.task_id == task.id,
                        ToolExecution.capability_id == cap_id,
                        ToolExecution.operation_claim_key == op_key,
                    ).with_for_update()
                )
                if owner is not None:
                    unresolved = await db.scalar(
                        select(ToolExecution.id)
                        .where(
                            ToolExecution.tenant_id == task.tenant_id,
                            ToolExecution.task_id == task.id,
                            ToolExecution.capability_id == cap_id,
                            ToolExecution.operation_key == op_key,
                            ToolExecution.state.in_(("started", "unknown")),
                        )
                        .limit(1)
                        .with_for_update()
                    )
                    if (
                        unresolved is not None
                        or owner.capability_revision != revision
                        or owner.arguments_hmac != arguments_hmac
                        or owner.started_at + operation.retention <= now
                    ):
                        raise TaskConflict("Operation cannot be safely repeated")
            execution = ToolExecution(
                id=str(uuid4()),
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                invocation_id=invocation_id,
                capability_id=cap_id,
                capability_revision=revision,
                arguments_hmac=arguments_hmac,
                operation_key=op_key,
                operation_claim_key=op_key if owner is None else None,
                operation_owner_id=owner.id if owner is not None else None,
                state="started",
                started_at=now,
            )
            if self.workflow_budget is not None:
                await self.workflow_budget.reserve(
                    repo, task, run, execution.id, kind="tool"
                )
            db.add(execution)
            await repo.record_tool_boundary(task, run, execution, now)
            return execution

    async def _finish(self, execution_id, state):
        try:
            async with self.sessions.begin() as db:
                repo = TaskRepository(db)
                task, run, now = await repo.check_external_admission(
                    self.target, worker_id=self.worker_id
                )
                execution = await db.scalar(
                    select(ToolExecution)
                    .where(
                        ToolExecution.id == execution_id,
                        ToolExecution.run_id == run.id,
                        ToolExecution.state == "started",
                    )
                    .with_for_update()
                )
                if execution is None:
                    raise TaskConflict("Tool execution is unavailable")
                if self.workflow_budget is not None:
                    await self.workflow_budget.settle(
                        repo,
                        task,
                        run,
                        now,
                        execution.id,
                        kind="tool",
                        used=0,
                        unknown=state == "unknown",
                    )
                execution.state = state
                execution.finished_at = now
                await repo.record_tool_boundary(task, run, execution, now)
        except (TaskConflict, SQLAlchemyError):
            raise ToolExecutionAborted("Tool outcome could not be recorded") from None
