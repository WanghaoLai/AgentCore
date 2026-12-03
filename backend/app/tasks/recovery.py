"""Recover expired leases and handle explicitly authorized read-only retries."""

from datetime import timedelta
from functools import partial

from fastapi import HTTPException
from sqlalchemy import func, select, update

from app.auth import require_write
from app.db.schema import Message
from app.db.task_review import TaskReview
from app.db.task_schema import Task, TaskRun
from app.tasks.repository import RunTarget, TaskRepository
from app.tasks.service import (
    execution_request,
    lock_run_address,
    owned_task,
    project_action,
    require_task_admission,
)
from app.tasks.state import TaskAction, TaskConflict, TaskReason


class TaskRecovery:
    def __init__(self, settings, vault, signing_key):
        self.queue_timeout = timedelta(seconds=settings.task_queue_timeout_s)
        self.submissions_paused = settings.task_submissions_paused
        self.workflow_credentials = (vault, signing_key)
        self.execution_request = partial(
            execution_request, settings=settings, vault=vault, signing_key=signing_key
        )

    async def expire(self, db, target):
        await project_action(
            db, target, TaskAction.INTERRUPT, interrupt_reason=TaskReason.LEASE_EXPIRED
        )
        try:
            async with db.begin_nested():
                successor = await TaskRepository(db).retry(
                    target,
                    queue_timeout=self.queue_timeout,
                    validate_input=self.execution_request,
                )
                await self._reopen_message(db, successor)
        except TaskConflict:
            # Preserve the interruption and failed projection for manual review.
            return

    async def request_retry(self, db, identity, task_id, *, generation, run_id):
        require_write(identity)
        task = await owned_task(db, identity, task_id, lock=True)
        await lock_run_address(db, identity, task, generation, run_id)
        already_retried = generation < task.current_generation
        if not already_retried:
            require_task_admission(self.submissions_paused)
        try:
            successor = await TaskRepository(db).retry(
                RunTarget(task.tenant_id, task.id, generation),
                queue_timeout=self.queue_timeout,
                validate_input=self.execution_request,
                allow_read_only=True,
                workflow_credentials=self.workflow_credentials,
            )
            if not already_retried:
                await self._reopen_message(db, successor)
                db.add(
                    TaskReview(
                        tenant_id=task.tenant_id,
                        task_id=task.id,
                        run_id=run_id,
                        generation=generation,
                        actor_user_id=identity.user_id,
                        decision="retry",
                        result_status=successor.status,
                        created_at=successor.created_at,
                    )
                )
        except TaskConflict:
            raise HTTPException(409, "Safe retry is unavailable") from None
        await db.commit()
        return {
            "task_id": task.id,
            "session_id": task.session_id,
            "generation": successor.generation,
            "run_id": successor.id,
            "status": successor.status,
        }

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
