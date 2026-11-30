"""Task-wide reserves at the actual provider and durable tool call boundaries."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db.task_workflow import TaskWorkflow, TaskWorkflowReservation, TaskWorkflowStep
from app.harness.budget import BudgetLimitError
from app.tasks.repository import TaskRepository
from app.tasks.state import TaskConflict

_MAX_REPORTED_TOKENS = 2**32 - 1


class WorkflowBudget:
    def __init__(
        self,
        sessions,
        target,
        worker_id,
        step_execution_id,
        ensure_active,
        *,
        runtime_id=None,
    ):
        self.sessions = sessions
        self.target = target
        self.worker_id = worker_id
        self.step_execution_id = step_execution_id
        self.ensure_active = ensure_active
        self.runtime_id = runtime_id

    async def _scope(self, db, task, run):
        step = await db.get(
            TaskWorkflowStep, self.step_execution_id, with_for_update=True
        )
        if (
            self.target.tenant_id != task.tenant_id
            or self.target.task_id != task.id
            or self.target.generation != run.generation
            or step is None
            or (step.tenant_id, step.task_id, step.run_id, step.generation)
            != (task.tenant_id, task.id, run.id, run.generation)
            or step.kind != "agent"
            or step.state != "running"
            or self.runtime_id is not None
            and step.runtime_id != self.runtime_id
        ):
            raise BudgetLimitError("worker_unavailable")
        limits = await db.get(
            TaskWorkflow, (task.tenant_id, task.id), with_for_update=True
        )
        if limits is None:
            raise BudgetLimitError("worker_unavailable")
        return limits

    async def reserve(
        self, repo, task, run, operation_id, *, kind, input_tokens=0, output=0
    ):
        """Reserve only once. An existing key never admits another external call."""
        limits = await self._scope(repo.db, task, run)
        if await repo.db.get(
            TaskWorkflowReservation, operation_id, with_for_update=True
        ):
            raise BudgetLimitError("worker_unavailable")
        if await repo.db.scalar(
            select(TaskWorkflowReservation.id)
            .where(
                TaskWorkflowReservation.tenant_id == task.tenant_id,
                TaskWorkflowReservation.task_id == task.id,
                TaskWorkflowReservation.state == "unknown",
            )
            .limit(1)
            .with_for_update()
        ):
            raise BudgetLimitError("usage_unavailable")
        now = await repo._now()
        repo._require_owner(run, self.worker_id, now)
        self.ensure_active()
        if repo._deadline(task, run) <= now:
            raise BudgetLimitError("deadline_exceeded")

        tokens = 0
        if kind == "model":
            if (
                type(input_tokens) is not int
                or input_tokens <= 0
                or type(output) is not int
                or output <= 0
            ):
                raise BudgetLimitError("usage_unavailable")
            output = min(
                output, limits.max_tokens - limits.tokens_charged - input_tokens
            )
            if output <= 0 or limits.model_attempts >= limits.max_model_attempts:
                raise BudgetLimitError("budget_exceeded")
            tokens = input_tokens + output
            limits.model_attempts += 1
            limits.tokens_charged += tokens
        elif kind == "tool":
            if limits.tool_calls >= limits.max_tool_calls:
                raise BudgetLimitError("budget_exceeded")
            limits.tool_calls += 1
        else:
            raise ValueError("Invalid workflow reservation kind")

        repo.db.add(
            TaskWorkflowReservation(
                id=operation_id,
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                step_execution_id=self.step_execution_id,
                kind=kind,
                state="reserved",
                reserved_tokens=tokens,
                charged_tokens=tokens,
                created_at=now,
            )
        )
        if kind == "model":
            self._record_event(repo, task, run, "reserved", now)
        return output

    async def settle(
        self, repo, task, run, now, operation_id, *, kind, used=None, unknown=False
    ):
        """An identical settlement is a no-op, including after a lost acknowledgement."""
        limits = await self._scope(repo.db, task, run)
        reservation = await repo.db.get(
            TaskWorkflowReservation, operation_id, with_for_update=True
        )
        if reservation is None or (
            reservation.tenant_id,
            reservation.task_id,
            reservation.run_id,
            reservation.generation,
            reservation.step_execution_id,
            reservation.kind,
        ) != (
            task.tenant_id,
            task.id,
            run.id,
            run.generation,
            self.step_execution_id,
            kind,
        ):
            raise BudgetLimitError("worker_unavailable")
        state = "unknown" if unknown else "settled"
        charge = reservation.reserved_tokens if unknown else used
        if (
            type(charge) is not int
            or not int(kind == "model") <= charge <= _MAX_REPORTED_TOKENS
        ):
            raise BudgetLimitError("usage_unavailable")
        overrun = charge > reservation.reserved_tokens
        if reservation.state == "reserved":
            limits.tokens_charged += charge - reservation.reserved_tokens
            reservation.state = state
            reservation.charged_tokens = charge
            reservation.settled_at = now
            if kind == "model":
                self._record_event(repo, task, run, state, now)
        elif (reservation.state, reservation.charged_tokens) != (state, charge):
            raise BudgetLimitError("worker_unavailable")
        return overrun

    async def execute_model(self, input_tokens, kwargs, invoke):
        operation_id = str(uuid4())
        try:
            self.ensure_active()
            async with self.sessions.begin() as db:
                repo = TaskRepository(db)
                task, run, _ = await repo.check_external_admission(
                    self.target, worker_id=self.worker_id, for_new_work=True
                )
                output = await self.reserve(
                    repo,
                    task,
                    run,
                    operation_id,
                    kind="model",
                    input_tokens=input_tokens,
                    output=kwargs.get("max_tokens", 0),
                )
            self.ensure_active()
        except (SQLAlchemyError, TaskConflict):
            raise BudgetLimitError("worker_unavailable") from None

        kwargs["max_tokens"] = output
        try:
            response = await invoke()
        except Exception:  # noqa: BLE001 - Provider failures cannot prove usage.
            await self._settle_model(operation_id, None)
            raise BudgetLimitError("usage_unavailable") from None
        usage = getattr(response, "usage", None)
        reported = getattr(usage, "reported_tokens", None)
        estimated = getattr(usage, "estimated_tokens", None)
        known = (
            type(reported) is int
            and 0 < reported <= _MAX_REPORTED_TOKENS
            and estimated == 0
        )
        overrun = await self._settle_model(operation_id, reported if known else None)
        if not known:
            raise BudgetLimitError("usage_unavailable")
        if overrun:
            raise BudgetLimitError("budget_exceeded")
        return response

    async def _settle_model(self, operation_id, used):
        try:
            async with self.sessions.begin() as db:
                repo = TaskRepository(db)
                task, run, now = await repo.check_external_admission(
                    self.target, worker_id=self.worker_id
                )
                return await self.settle(
                    repo,
                    task,
                    run,
                    now,
                    operation_id,
                    kind="model",
                    used=used,
                    unknown=used is None,
                )
        except (SQLAlchemyError, TaskConflict):
            raise BudgetLimitError("worker_unavailable") from None

    def _record_event(self, repo, task, run, state, now):
        repo._record_event(
            task,
            run,
            "task.workflow_budget_updated",
            now,
            {"step_execution_id": self.step_execution_id, "state": state},
        )
