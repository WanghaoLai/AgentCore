"""Transactional task writes. The caller owns the transaction and authorization."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import active_writer
from app.db.task_schema import (
    Task,
    TaskCheckpoint,
    TaskEvent,
    TaskOutbox,
    TaskRun,
    ToolExecution,
)
from app.db.task_workflow import TaskWorkflow
from app.runtime.types import RunRequest
from app.tasks.state import (
    RUN_TERMINAL,
    TASK_TERMINAL,
    RunStatus,
    TaskAction,
    TaskConflict,
    TaskReason,
    TaskStatus,
    ToolOutcomeUnresolved,
    Transition,
    decide_transition,
)
from app.workflows.persistence import finish_workflow
from app.workflows.recovery import recovery_prefix, stage_successor

TEXT_EVENT_CHARS = 4096
CHECKPOINT_VERSION = 1


@dataclass(frozen=True, slots=True)
class TaskSubmission:
    task_id: str
    tenant_id: str
    user_id: str
    agent_id: str
    model_config_id: str
    session_id: str
    idempotency_key: str = field(repr=False)
    request_hmac: str = field(repr=False)
    input_ciphertext: str = field(repr=False)
    input_key_version: str
    config_version: int
    config_ref: str
    config_digest: str
    max_runs: int
    timeout: timedelta
    queue_timeout: timedelta


@dataclass(frozen=True, slots=True)
class RunTarget:
    tenant_id: str
    task_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class OwnedRun:
    status: RunStatus
    deadline_elapsed: bool


def _require_positive(*durations: timedelta):
    if any(duration <= timedelta(0) for duration in durations):
        raise ValueError("Task time limits must be positive")


class TaskRepository:
    """All existing-task writes acquire the Task row before the Run row."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def _now(self) -> datetime:
        return (await self.db.execute(select(func.utc_timestamp(6)))).scalar_one()

    async def create(self, submission: TaskSubmission) -> TaskRun:
        _require_positive(submission.timeout, submission.queue_timeout)
        if (
            not re.fullmatch(r"[!-~]{1,128}", submission.idempotency_key)
            or not re.fullmatch(r"[a-f0-9]{64}", submission.request_hmac)
            or not re.fullmatch(r"[a-f0-9]{64}", submission.config_digest)
            or not 1 <= submission.max_runs <= 2**32 - 1
        ):
            raise ValueError("Invalid task submission")
        now = await self._now()
        task = Task(
            id=submission.task_id,
            tenant_id=submission.tenant_id,
            user_id=submission.user_id,
            agent_id=submission.agent_id,
            model_config_id=submission.model_config_id,
            session_id=submission.session_id,
            idempotency_key=submission.idempotency_key,
            request_hmac=submission.request_hmac,
            input_ciphertext=submission.input_ciphertext,
            input_key_version=submission.input_key_version,
            config_version=submission.config_version,
            config_ref=submission.config_ref,
            config_digest=submission.config_digest,
            max_runs=submission.max_runs,
            status=TaskStatus.QUEUED,
            current_generation=1,
            next_event_seq=1,
            created_at=now,
            deadline_at=now + submission.timeout,
        )
        self.db.add(task)
        await self.db.flush()
        return await self._queue(task, now, submission.queue_timeout)

    async def claim(
        self,
        target: RunTarget,
        *,
        worker_id: str,
        lease: timedelta,
        run_timeout: timedelta,
    ) -> TaskRun | None:
        _require_positive(lease, run_timeout)
        if not worker_id:
            raise ValueError("Worker identity is required")
        task = await self._lock_task(target)
        if (
            task is None
            or task.current_generation != target.generation
            or task.status != TaskStatus.QUEUED
        ):
            return None
        run = await self._lock_run(task)
        now = await self._now()
        if self._deadline(task, run) <= now:
            return None
        decision = decide_transition(
            TaskStatus(task.status), RunStatus(run.status), TaskAction.CLAIM
        )
        run.worker_id = worker_id
        run.started_at = run.heartbeat_at = now
        run.lease_expires_at = now + lease
        run.run_deadline_at = min(task.deadline_at, now + run_timeout)
        if run.retry_of_run_id and await self.db.get(
            TaskWorkflow, (task.tenant_id, task.id)
        ):
            source = await self.db.get(
                TaskRun, run.retry_of_run_id, with_for_update=True
            )
            run.run_deadline_at = min(run.run_deadline_at, self._deadline(task, source))
            if run.run_deadline_at <= now:
                raise TaskConflict("Workflow execution deadline has elapsed")
        await self._apply(task, run, decision, now)
        await self._close_outbox(run)
        return run

    async def transition(
        self,
        target: RunTarget,
        action: TaskAction,
        *,
        worker_id: str | None = None,
        interrupt_reason: TaskReason | None = None,
    ) -> TaskRun:
        if action in {TaskAction.CLAIM, TaskAction.RETRY}:
            raise ValueError("Use claim or retry")
        task, run = await self._lock_current(target)
        now = await self._now()
        if action == TaskAction.CANCEL and self._deadline(task, run) <= now:
            action = TaskAction.TIMEOUT
        decision = decide_transition(
            TaskStatus(task.status),
            RunStatus(run.status),
            action,
            stop_intent=TaskReason(task.stop_intent) if task.stop_intent else None,
            interrupt_reason=interrupt_reason,
        )
        if action == TaskAction.TIMEOUT and self._deadline(task, run) > now:
            raise TaskConflict("Execution deadline has not elapsed")
        if action in {
            TaskAction.SUCCEED,
            TaskAction.FAIL,
            TaskAction.REVIEW_FAILURE,
            TaskAction.STOPPED,
        }:
            self._require_owner(run, worker_id, now)
            if action != TaskAction.STOPPED and self._deadline(task, run) <= now:
                raise TaskConflict("Execution deadline has elapsed")
            if await self._has_tool_execution(run, unresolved_only=True):
                raise ToolOutcomeUnresolved("Tool outcome needs review")
        if action == TaskAction.INTERRUPT:
            if interrupt_reason == TaskReason.LEASE_EXPIRED:
                if run.lease_expires_at > now:
                    raise TaskConflict("Execution lease is still active")
            else:
                self._require_owner(run, worker_id, now)
            started = await self.db.scalars(
                select(ToolExecution)
                .where(
                    ToolExecution.tenant_id == run.tenant_id,
                    ToolExecution.run_id == run.id,
                    ToolExecution.state == "started",
                )
                .order_by(ToolExecution.id)
                .with_for_update()
            )
            for execution in started:
                execution.state = "unknown"
                execution.finished_at = now
                await self.record_tool_boundary(task, run, execution, now)
        was_queued = run.status == RunStatus.QUEUED
        if decision.run in RUN_TERMINAL and run.status not in RUN_TERMINAL:
            await finish_workflow(self, task, run, target, decision, now)
        await self._apply(task, run, decision, now)
        if was_queued:
            await self._close_outbox(run)
        return run

    async def renew_lease(
        self, target: RunTarget, *, worker_id: str, lease: timedelta
    ) -> OwnedRun:
        _require_positive(lease)
        task, run = await self._lock_current(target)
        now = await self._now()
        self._require_owner(run, worker_id, now)
        view = self._owned_run(task, run, now)
        if view.status == RunStatus.RUNNING and not view.deadline_elapsed:
            run.heartbeat_at = now
            run.lease_expires_at = now + lease
            await self.db.flush()
        return view

    async def inspect_owned_run(self, target: RunTarget, *, worker_id: str) -> OwnedRun:
        task, run = await self._lock_current(target)
        now = await self._now()
        self._require_owner(run, worker_id, now)
        return self._owned_run(task, run, now)

    @classmethod
    def _owned_run(cls, task, run, now):
        status = RunStatus(run.status)
        if (
            status not in {RunStatus.RUNNING, RunStatus.CANCELLING}
            or task.status != status
        ):
            raise TaskConflict("Run does not accept execution control")
        return OwnedRun(status, cls._deadline(task, run) <= now)

    async def mark_external_start(self, target: RunTarget, *, worker_id: str) -> None:
        """Commit this boundary before starting external work."""
        task, run, now = await self._external_run(target, worker_id, for_new_work=True)
        if run.external_start_possible:
            raise TaskConflict("External work has already been admitted")
        run.external_start_possible = True
        await self._checkpoint(
            task, run, "external_start_possible", "task.claimed", now
        )

    async def check_external_admission(
        self, target: RunTarget, *, worker_id: str, for_new_work=False
    ):
        task, run, now = await self._external_run(
            target, worker_id, for_new_work=for_new_work
        )
        if not run.external_start_possible:
            raise TaskConflict("External work has not been admitted")
        return task, run, now

    async def record_tool_boundary(self, task, run, execution, now):
        event = f"tool.execution_{execution.state}"
        self._record_event(
            task,
            run,
            event,
            now,
            {
                "execution_id": execution.id,
                "capability_id": execution.capability_id,
                "state": execution.state,
            },
        )
        await self._checkpoint(task, run, "tool_boundary", event, now)

    async def record_native_turn(self, target: RunTarget, *, worker_id: str):
        task, run, now = await self._external_run(target, worker_id)
        if not run.external_start_possible:
            raise TaskConflict("External work has not been admitted")
        self._record_event(task, run, "task.native_turn_persisted", now)
        await self.db.flush()

    async def record_trace(self, target: RunTarget, *, worker_id: str, trace_id: str):
        if not isinstance(trace_id, str) or not re.fullmatch(r"[a-f0-9]{32}", trace_id):
            return
        _, run, _ = await self.check_external_admission(target, worker_id=worker_id)
        if run.trace_id is None:
            run.trace_id = trace_id
            await self.db.flush()

    async def _external_run(self, target, worker_id, *, for_new_work=False):
        task, run = await self._lock_current(target)
        if for_new_work and not await active_writer(
            self.db, task.tenant_id, task.user_id, lock=True
        ):
            raise TaskConflict("Task owner no longer has write permission")
        # A locking authorization read may wait behind a membership update.
        now = await self._now()
        self._require_owner(run, worker_id, now)
        view = self._owned_run(task, run, now)
        if view.status != RunStatus.RUNNING or view.deadline_elapsed:
            raise TaskConflict("External work may no longer start")
        return task, run, now

    async def append_text(
        self, target: RunTarget, *, worker_id: str, delta: str
    ) -> None:
        """Append bounded, already redacted text frames under the execution fence."""
        if not delta or len(delta) > TEXT_EVENT_CHARS * 16:
            raise ValueError("Task text batch is outside its bounds")
        task, run = await self._lock_current(target)
        now = await self._now()
        self._require_owner(run, worker_id, now)
        if (
            task.status != TaskStatus.RUNNING
            or run.status != RunStatus.RUNNING
            or not run.external_start_possible
            or self._deadline(task, run) <= now
        ):
            raise TaskConflict("Task text can no longer be appended")
        for start in range(0, len(delta), TEXT_EVENT_CHARS):
            self._record_event(
                task,
                run,
                "text.delta",
                now,
                {"delta": delta[start : start + TEXT_EVENT_CHARS]},
            )
        await self.db.flush()

    async def retry(
        self,
        target: RunTarget,
        *,
        queue_timeout: timedelta,
        validate_input: Callable[[AsyncSession, TaskRun], Awaitable[RunRequest | None]],
        allow_read_only: bool = False,
        workflow_credentials=None,
    ) -> TaskRun:
        """Create one successor for the target Run after checking replay evidence."""
        _require_positive(queue_timeout)
        task = await self._lock_task(target)
        if task is None:
            raise TaskConflict("Task is unavailable")
        workflow = await self.db.get(
            TaskWorkflow, (task.tenant_id, task.id), with_for_update=True
        )
        if workflow is not None and workflow_credentials is None:
            raise TaskConflict("Workflow step recovery is unavailable")
        if task.current_generation > target.generation:
            successor = await self.db.scalar(
                select(TaskRun)
                .where(
                    TaskRun.tenant_id == task.tenant_id,
                    TaskRun.task_id == task.id,
                    TaskRun.generation == target.generation + 1,
                    TaskRun.retry_of_run_id.is_not(None),
                )
                .with_for_update()
            )
            if successor is not None:
                return successor
        if task.current_generation != target.generation:
            raise TaskConflict("Task generation has changed")
        run = await self._lock_run(task)
        decision = decide_transition(
            TaskStatus(task.status),
            RunStatus(run.status),
            TaskAction.RETRY,
            stop_intent=TaskReason(task.stop_intent) if task.stop_intent else None,
        )
        now = await self._now()
        if task.current_generation >= task.max_runs or self._deadline(task, run) <= now:
            raise TaskConflict("Safe retry is unavailable")
        if workflow is not None:
            if not await active_writer(
                self.db, task.tenant_id, task.user_id, lock=True
            ):
                raise TaskConflict("Workflow owner no longer has write permission")
            request = await validate_input(self.db, run)
            vault, key = workflow_credentials
            prefix = await recovery_prefix(
                self.db, task, run, workflow, request, vault, key
            )
        elif run.external_start_possible:
            if (
                not allow_read_only
                or task.config_version != 2
                or run.reason
                not in {
                    TaskReason.LEASE_EXPIRED,
                    TaskReason.WORKER_SHUTDOWN,
                }
            ):
                raise TaskConflict("Safe retry is unavailable")
            request = await validate_input(self.db, run)
            if (
                request is None
                or request.task_knowledge is None
                or not await self._trusted_read_only_boundary(
                    task, run, request.task_knowledge.capabilities.values()
                )
            ):
                raise TaskConflict("Safe retry is unavailable")
        else:
            if await self._has_tool_execution(
                run
            ) or not await self._trusted_input_boundary(task, run):
                raise TaskConflict("Safe retry is unavailable")
            await validate_input(self.db, run)
        now = await self._now()
        if self._deadline(task, run) <= now:
            raise TaskConflict("Safe retry is unavailable")
        task.current_generation += 1
        task.status = decision.task
        task.reason = None
        successor = await self._queue(
            task,
            now,
            queue_timeout,
            previous=run,
            event=decision.event,
            deadline=self._deadline(task, run)
            if workflow is not None
            else task.deadline_at,
        )
        if workflow is not None:
            await stage_successor(
                self, task, run, successor, workflow, request, prefix, vault, key
            )
        return successor

    async def _checkpoints(self, run):
        return (
            await self.db.scalars(
                select(TaskCheckpoint)
                .where(
                    TaskCheckpoint.tenant_id == run.tenant_id,
                    TaskCheckpoint.run_id == run.id,
                )
                .with_for_update()
            )
        ).all()

    @staticmethod
    def _valid_checkpoint(task, checkpoint):
        return (
            checkpoint.schema_version == CHECKPOINT_VERSION
            and checkpoint.config_digest == task.config_digest
            and checkpoint.artifact_ref is None
            and checkpoint.artifact_digest is None
            and checkpoint.ordinal == checkpoint.event_seq
        )

    @staticmethod
    def _input_event(run):
        return "task.submitted" if run.generation == 1 else "task.retry_queued"

    async def _trusted_input_boundary(self, task, run):
        checkpoints = await self._checkpoints(run)
        if len(checkpoints) != 1:
            return False
        checkpoint = checkpoints[0]
        if checkpoint.kind != "input_ready" or not self._valid_checkpoint(
            task, checkpoint
        ):
            return False
        events = (
            await self.db.execute(
                select(TaskEvent.seq, TaskEvent.event_type)
                .where(
                    TaskEvent.tenant_id == run.tenant_id,
                    TaskEvent.task_id == task.id,
                    TaskEvent.run_id == run.id,
                )
                .order_by(TaskEvent.seq)
                .limit(4)
                .with_for_update()
            )
        ).all()
        return [event.event_type for event in events] == [
            self._input_event(run),
            "task.claimed",
            "task.needs_review",
        ] and events[0].seq == checkpoint.event_seq

    async def _trusted_read_only_boundary(self, task, run, capabilities):
        approved = set(capabilities)
        executions = (
            await self.db.scalars(
                select(ToolExecution)
                .where(
                    ToolExecution.tenant_id == run.tenant_id,
                    ToolExecution.run_id == run.id,
                )
                .with_for_update()
            )
        ).all()
        if any(
            execution.state not in {"succeeded", "failed_known_no_effect"}
            or execution.operation_key is not None
            or (execution.capability_id, execution.capability_revision) not in approved
            for execution in executions
        ):
            return False

        checkpoints = await self._checkpoints(run)
        if len(checkpoints) != 2 + 2 * len(executions) or not all(
            self._valid_checkpoint(task, checkpoint) for checkpoint in checkpoints
        ):
            return False
        anchors = {checkpoint.event_seq: checkpoint.kind for checkpoint in checkpoints}
        # Select only boundary and state events; text can have many pages.
        events = (
            await self.db.scalars(
                select(TaskEvent)
                .where(
                    TaskEvent.tenant_id == task.tenant_id,
                    TaskEvent.task_id == task.id,
                    TaskEvent.run_id == run.id,
                    TaskEvent.event_type.not_in(
                        ("text.delta", "task.native_turn_persisted")
                    ),
                )
                .order_by(TaskEvent.seq)
                .with_for_update()
            )
        ).all()
        if len(events) != len(checkpoints) + 1 or (
            [event.event_type for event in events[:2]]
            != [self._input_event(run), "task.claimed"]
            or events[-1].event_type != "task.needs_review"
            or anchors.get(events[0].seq) != "input_ready"
            or anchors.get(events[1].seq) != "external_start_possible"
        ):
            return False
        expected = {
            (execution.id, execution.capability_id, state)
            for execution in executions
            for state in ("started", execution.state)
        }
        for event in events[2:-1]:
            if not isinstance(event.payload, dict):
                return False
            fact = (
                event.payload.get("execution_id"),
                event.payload.get("capability_id"),
                event.payload.get("state"),
            )
            if (
                not all(isinstance(value, str) for value in fact)
                or anchors.get(event.seq) != "tool_boundary"
                or event.event_type != f"tool.execution_{fact[2]}"
                or fact not in expected
            ):
                return False
            expected.remove(fact)
        return not expected

    async def _lock_task(self, target):
        return await self.db.scalar(
            select(Task)
            .where(Task.tenant_id == target.tenant_id, Task.id == target.task_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def _lock_run(self, task):
        result = await self.db.execute(
            select(TaskRun)
            .where(
                TaskRun.tenant_id == task.tenant_id,
                TaskRun.task_id == task.id,
                TaskRun.generation == task.current_generation,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def _lock_current(self, target):
        task = await self._lock_task(target)
        if task is None or task.current_generation != target.generation:
            raise TaskConflict("Task generation is unavailable")
        return task, await self._lock_run(task)

    @staticmethod
    def _deadline(task, run):
        return min(task.deadline_at, run.run_deadline_at or run.queue_deadline_at)

    @staticmethod
    def _require_owner(run, worker_id, now):
        if (
            not worker_id
            or run.worker_id != worker_id
            or run.lease_expires_at is None
            or run.lease_expires_at <= now
        ):
            raise TaskConflict("Worker does not hold the current execution lease")

    async def _has_tool_execution(self, run, *, unresolved_only=False):
        query = select(ToolExecution.id).where(
            ToolExecution.tenant_id == run.tenant_id, ToolExecution.run_id == run.id
        )
        if unresolved_only:
            query = query.where(ToolExecution.state.in_(("started", "unknown")))
        return (await self.db.scalar(query.limit(1).with_for_update())) is not None

    async def _queue(
        self,
        task,
        now,
        timeout,
        *,
        previous=None,
        event="task.submitted",
        deadline=None,
    ):
        run = TaskRun(
            id=str(uuid4()),
            tenant_id=task.tenant_id,
            task_id=task.id,
            generation=task.current_generation,
            retry_of_run_id=previous.id if previous is not None else None,
            status=RunStatus.QUEUED,
            queue_deadline_at=min(deadline or task.deadline_at, now + timeout),
            created_at=now,
        )
        self.db.add(run)
        await self.db.flush()
        self.db.add(
            TaskOutbox(
                id=str(uuid4()),
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                status="pending",
                available_at=now,
                created_at=now,
            )
        )
        self._record_event(task, run, event, now)
        await self._checkpoint(task, run, "input_ready", event, now)
        return run

    async def record_committed_result(self, task, run):
        await self._checkpoint(
            task, run, "result_committed", "task.succeeded", run.finished_at
        )

    async def _checkpoint(self, task, run, kind, anchor, now):
        seq = task.next_event_seq - 1
        await self.db.flush()
        event = await self.db.get(TaskEvent, (task.tenant_id, task.id, seq))
        if event is None or event.event_type != anchor or event.run_id != run.id:
            raise TaskConflict("Task checkpoint event is unavailable")
        self.db.add(
            TaskCheckpoint(
                id=str(uuid4()),
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                ordinal=seq,
                kind=kind,
                schema_version=CHECKPOINT_VERSION,
                event_seq=seq,
                config_digest=task.config_digest,
                created_at=now,
            )
        )
        await self.db.flush()

    async def _apply(self, task, run, decision: Transition, now):
        task.status = decision.task
        task.stop_intent = decision.stop_intent
        if run.status not in RUN_TERMINAL:
            task.reason = decision.reason
            run.status = decision.run
            run.reason = decision.reason
            if decision.run in RUN_TERMINAL:
                run.finished_at = now
                run.lease_expires_at = None
        if decision.task in TASK_TERMINAL:
            task.finished_at = now
        self._record_event(task, run, decision.event, now)
        await self.db.flush()

    def _record_event(self, task, run, event, now, payload=None):
        if payload is None:
            payload = {
                "task_status": task.status,
                "run_status": run.status,
                "reason": task.reason,
            }
        self.db.add(
            TaskEvent(
                tenant_id=task.tenant_id,
                task_id=task.id,
                run_id=run.id,
                generation=run.generation,
                seq=task.next_event_seq,
                event_type=event,
                schema_version=1,
                created_at=now,
                payload=payload,
            )
        )
        task.next_event_seq += 1

    async def _close_outbox(self, run):
        await self.db.execute(
            update(TaskOutbox)
            .where(
                TaskOutbox.tenant_id == run.tenant_id,
                TaskOutbox.task_id == run.task_id,
                TaskOutbox.generation == run.generation,
            )
            .values(status="closed", claim_token=None, claim_expires_at=None)
        )
