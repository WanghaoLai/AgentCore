"""Recovery for expired leases with proof that execution never crossed admission."""

from datetime import timedelta
from functools import partial

from sqlalchemy import func, select, update

from app.db.schema import Message
from app.db.task_schema import Task, TaskRun
from app.tasks.repository import TaskRepository
from app.tasks.service import execution_request, project_action
from app.tasks.state import TaskAction, TaskConflict, TaskReason


class TaskRecovery:
    def __init__(self, settings, vault, signing_key):
        self.queue_timeout = timedelta(seconds=settings.task_queue_timeout_s)
        self.execution_request = partial(
            execution_request, settings=settings, vault=vault, signing_key=signing_key
        )

    async def expire(self, db, target):
        await project_action(
            db, target, TaskAction.INTERRUPT, interrupt_reason=TaskReason.LEASE_EXPIRED
        )
        try:
            async with db.begin_nested():
                successor = await TaskRepository(db).retry_before_external(
                    target,
                    queue_timeout=self.queue_timeout,
                    validate_input=self.execution_request,
                )
                await self._reopen_message(db, successor)
        except TaskConflict:
            # Preserve the interruption and failed projection for manual review.
            return

    async def _reopen_message(self, db, successor):
        task = await db.get(Task, successor.task_id)
        first_run_id = (
            select(TaskRun.id)
            .where(
                TaskRun.tenant_id == task.tenant_id,
                TaskRun.task_id == task.id,
                TaskRun.generation == 1,
            )
            .scalar_subquery()
        )
        result = await db.execute(
            update(Message)
            .where(
                Message.tenant_id == task.tenant_id,
                Message.session_id == task.session_id,
                Message.run_id == first_run_id,
                Message.role == "assistant",
                Message.status == "failed",
            )
            .values(
                status="streaming",
                content="",
                error_code=None,
                stop_reason=None,
                finished_at=None,
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
                updated_at=func.utc_timestamp(6),
            )
        )
        if result.rowcount != 1:
            raise TaskConflict("Task message projection is unavailable")
