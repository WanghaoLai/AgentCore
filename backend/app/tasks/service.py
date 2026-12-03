"""Authorized task submission, claim-time input and atomic message projection."""

import hmac
import json
import os
import re
from datetime import timedelta
from functools import partial
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from app.auth import active_identity, require_current_writer, require_write
from app.db.schema import ChatSession, Message
from app.db.task_review import TaskReview
from app.db.task_schema import Task, TaskCheckpoint, TaskRun, ToolExecution
from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    public_error_code,
    public_stop_reason,
    public_usage,
)
from app.runtime.types import RunEvent, RunRequest
from app.services.credentials import resolve_model_secret
from app.services.resources import fields, now
from app.services.runtime_config import agent_runtime_config
from app.tasks.knowledge import TaskKnowledge
from app.tasks.repository import RunTarget, TaskRepository, TaskSubmission
from app.tasks.state import (
    RunStatus,
    TaskAction,
    TaskConflict,
    TaskReason,
    TaskStatus,
    ToolOutcomeUnresolved,
)
from app.workflows.catalog import canonical_json, manifest, validate_input
from app.workflows.checkpoint import RECOVERY_VERSION
from app.workflows.persistence import create_workflow, workflow_view


class TaskInputUnavailable(TaskConflict):
    """Stored input, authorization, or the pinned configuration cannot be used."""


def _digest(signing_key, purpose, *values):
    payload = json.dumps([purpose, *values], ensure_ascii=True, separators=(",", ":"))
    return hmac.digest(signing_key.encode(), payload.encode(), "sha256").hex()


async def _agent_config(
    db, identity, agent_id, vault, signing_key, settings, *, version
):
    agent, model, config, key = await agent_runtime_config(
        db, identity, agent_id, partial(resolve_model_secret, credential_vault=vault)
    )
    fingerprint = _digest(
        signing_key,
        "task-config-v1",
        identity.tenant_id,
        identity.user_id,
        agent.id,
        agent.updated_at.isoformat(),
        model.id,
        model.updated_at.isoformat(),
        model.credential_id,
        key,
        settings.harness.model_dump(mode="json"),
    )
    knowledge = None
    if version == 2:
        knowledge = TaskKnowledge.load(settings.data_dir, identity.tenant_id, agent_id)
        fingerprint = _digest(
            signing_key,
            "task-config-v2",
            fingerprint,
            config.provider,
            config.model,
            config.base_url,
            config.temperature,
            config.max_tokens,
            config.system_prompt,
            list(knowledge.capabilities.values()),
        )
    return model.id, config, key, fingerprint, knowledge


async def _existing(db, identity, idempotency_key, digest):
    task = await db.scalar(
        select(Task).where(
            Task.tenant_id == identity.tenant_id,
            Task.user_id == identity.user_id,
            Task.idempotency_key == idempotency_key,
        )
    )
    if task is not None and not hmac.compare_digest(task.request_hmac, digest):
        raise HTTPException(409, "Idempotency key belongs to another submission")
    return task


def require_task_admission(paused):
    if paused:
        raise HTTPException(
            503,
            {"code": "task_submissions_paused"},
            headers={"Cache-Control": "no-store"},
        )


async def submit_task(
    db, identity, payload, idempotency_key, *, settings, vault, signing_key, secrets
):
    require_write(identity)
    agent_id = str(payload.agent_id)
    ref = getattr(payload, "workflow", None)
    workflow = None
    if ref is not None:
        try:
            workflow = manifest(ref)
            message = canonical_json(validate_input(workflow[0], payload.input))
        except KeyError:
            raise HTTPException(404, "Workflow version is unavailable") from None
        except ValidationError:
            raise HTTPException(422, "Invalid workflow input") from None
        request_type = "workflow-submit-v1"
        request_contents = (ref.workflow_id, ref.version, message)
    else:
        message = payload.message
        request_type = "task-submit-v1"
        request_contents = (message,)
    digest = _digest(
        signing_key,
        request_type,
        identity.tenant_id,
        identity.user_id,
        agent_id,
        *request_contents,
    )
    existing = await _existing(db, identity, idempotency_key, digest)
    if existing is not None:
        return existing
    require_task_admission(settings.task_submissions_paused)
    if workflow and not settings.task_workflows_enabled:
        raise HTTPException(404, {"code": "task_workflows_disabled"})

    from app.harness.managers import MCPConfigError

    try:
        model_id, _, key, fingerprint, _ = await _agent_config(
            db, identity, agent_id, vault, signing_key, settings, version=2
        )
    except MCPConfigError:
        raise HTTPException(
            409, "Task knowledge configuration is unavailable"
        ) from None
    task_id, session_id = str(uuid4()), str(uuid4())
    sealed = vault.encrypt_task_input(
        message, tenant=identity.tenant_id, owner=identity.user_id, task=task_id
    )
    redactor = TextRedactor(secrets | credential_values(dict(os.environ)) | {key})
    visible = ref.workflow_id if workflow else redactor.redact(message)
    submitted_at = now()
    session = ChatSession(
        id=session_id,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        agent_id=agent_id,
        execution_mode="durable",
        title=visible[:80] or "新任务",
        next_message_sequence=3,
        last_message_at=submitted_at,
    )
    await require_current_writer(db, identity)
    db.add(session)
    try:
        await db.flush()
        repo = TaskRepository(db)
        run = await repo.create(
            TaskSubmission(
                task_id=task_id,
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                agent_id=agent_id,
                model_config_id=model_id,
                session_id=session_id,
                idempotency_key=idempotency_key,
                request_hmac=digest,
                input_ciphertext=sealed,
                input_key_version="v1",
                config_version=2,
                config_ref=model_id,
                config_digest=fingerprint,
                max_runs=settings.task_max_runs,
                timeout=timedelta(
                    seconds=settings.task_queue_timeout_s + settings.task_run_timeout_s
                ),
                queue_timeout=timedelta(seconds=settings.task_queue_timeout_s),
            )
        )
        if workflow:
            await create_workflow(repo, run, *workflow, message, signing_key, settings)
        db.add_all(
            [
                Message(
                    tenant_id=identity.tenant_id,
                    session_id=session_id,
                    run_id=run.id,
                    sequence=1,
                    role="user",
                    content=visible,
                    status="completed",
                    finished_at=submitted_at,
                ),
                Message(
                    tenant_id=identity.tenant_id,
                    session_id=session_id,
                    run_id=run.id,
                    sequence=2,
                    role="assistant",
                    content="",
                    status="streaming",
                ),
            ]
        )
        await db.commit()
    except IntegrityError:
        # An identical request can win the unique key after our first read.
        await db.rollback()
        existing = await _existing(db, identity, idempotency_key, digest)
        if existing is not None:
            return existing
        raise
    return await db.get(Task, task_id)


def submission_view(task):
    return {
        "task_id": task.id,
        "session_id": task.session_id,
        "status": task.status,
        "generation": task.current_generation,
    }


def _owner_scope(identity):
    return (Task.tenant_id == identity.tenant_id, Task.user_id == identity.user_id)


async def list_tasks(db, identity, *, limit, cursor=None, status=None):
    query = (
        select(Task, ChatSession.title)
        .join(
            ChatSession,
            (ChatSession.tenant_id == Task.tenant_id)
            & (ChatSession.id == Task.session_id),
        )
        .where(*_owner_scope(identity))
    )
    if cursor is not None:
        previous = (
            await db.execute(
                select(Task.created_at, Task.id).where(
                    *_owner_scope(identity), Task.id == cursor
                )
            )
        ).one_or_none()
        if previous is None:
            raise HTTPException(404, "Task cursor not found")
        query = query.where(
            or_(
                Task.created_at < previous.created_at,
                (Task.created_at == previous.created_at) & (Task.id < previous.id),
            )
        )
    if status is not None:
        query = query.where(Task.status == status)
    rows = (
        await db.execute(
            query.order_by(Task.created_at.desc(), Task.id.desc()).limit(limit + 1)
        )
    ).all()
    return {
        "items": [
            {
                **submission_view(task),
                "title": title,
                **fields(task, "agent_id created_at finished_at"),
            }
            for task, title in rows[:limit]
        ],
        "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None,
    }


async def owned_task(db, identity, task_id, *, lock=False):
    query = select(Task).where(
        Task.id == task_id,
        *_owner_scope(identity),
    )
    task = await db.scalar(query.with_for_update() if lock else query)
    if task is None:
        raise HTTPException(404, "Task not found")
    return task


async def lock_run_address(db, identity, task, generation, run_id):
    actual_run_id = await db.scalar(
        select(TaskRun.id)
        .where(
            TaskRun.tenant_id == task.tenant_id,
            TaskRun.task_id == task.id,
            TaskRun.generation == generation,
        )
        .with_for_update()
    )
    if run_id != actual_run_id:
        raise HTTPException(409, "Task execution has changed")
    await require_current_writer(db, identity)


async def cancel_task(db, identity, task_id, *, generation, run_id):
    require_write(identity)
    task = await owned_task(db, identity, task_id, lock=True)
    if generation != task.current_generation:
        raise HTTPException(409, "Task execution has changed")
    await lock_run_address(db, identity, task, generation, run_id)
    if task.status in {TaskStatus.QUEUED, TaskStatus.RUNNING}:
        try:
            await project_action(
                db, RunTarget(task.tenant_id, task.id, generation), TaskAction.CANCEL
            )
        except TaskConflict:
            raise HTTPException(409, "Task state could not be updated") from None
    await db.commit()
    return {
        **submission_view(task),
        "run_id": run_id,
        "reason": task.reason,
        "stop_intent": task.stop_intent,
    }


async def close_task_review(db, identity, task_id, *, generation, run_id):
    require_write(identity)
    task = await owned_task(db, identity, task_id, lock=True)
    if generation != task.current_generation:
        raise HTTPException(409, "Task execution has changed")
    await lock_run_address(db, identity, task, generation, run_id)
    if task.status == TaskStatus.NEEDS_REVIEW:
        try:
            # The terminal Run and its already settled Message describe execution.
            await TaskRepository(db).transition(
                RunTarget(task.tenant_id, task.id, generation), TaskAction.CLOSE
            )
        except TaskConflict:
            raise HTTPException(409, "Task review cannot be closed") from None
        review = TaskReview(
            tenant_id=task.tenant_id,
            task_id=task.id,
            run_id=run_id,
            generation=generation,
            actor_user_id=identity.user_id,
            decision="close",
            result_status=task.status,
            created_at=task.finished_at,
        )
        db.add(review)
    else:
        review = await db.get(
            TaskReview,
            (task.tenant_id, task.id, run_id, generation),
            with_for_update=True,
        )
        if review is None or review.decision != "close":
            raise HTTPException(409, "Task review cannot be closed")
    await db.commit()
    return {**submission_view(task), "status": review.result_status, "run_id": run_id}


async def task_detail(db, identity, task_id):
    task = await owned_task(db, identity, task_id)
    title = await db.scalar(
        select(ChatSession.title).where(
            ChatSession.tenant_id == task.tenant_id, ChatSession.id == task.session_id
        )
    )
    runs = (
        await db.scalars(
            select(TaskRun)
            .where(TaskRun.tenant_id == task.tenant_id, TaskRun.task_id == task.id)
            .order_by(TaskRun.generation)
        )
    ).all()
    checkpoints = {}
    for checkpoint in await db.scalars(
        select(TaskCheckpoint)
        .where(
            TaskCheckpoint.tenant_id == task.tenant_id,
            TaskCheckpoint.task_id == task.id,
        )
        .order_by(TaskCheckpoint.event_seq)
    ):
        checkpoints.setdefault(checkpoint.run_id, []).append(
            {
                **fields(checkpoint, "kind schema_version created_at"),
                "event_id": str(checkpoint.event_seq),
            }
        )
    executions = {}
    unsafe_tool_runs = set()
    for execution in await db.scalars(
        select(ToolExecution)
        .where(
            ToolExecution.tenant_id == task.tenant_id, ToolExecution.task_id == task.id
        )
        .order_by(ToolExecution.started_at, ToolExecution.id)
    ):
        if (
            execution.state in {"started", "unknown"}
            or execution.operation_key is not None
        ):
            unsafe_tool_runs.add(execution.run_id)
        executions.setdefault(execution.run_id, []).append(
            fields(
                execution,
                "id capability_id capability_revision state started_at finished_at",
            )
        )
    current = runs[-1]
    workflow = await workflow_view(db, task, runs)
    reviews = await db.scalars(
        select(TaskReview)
        .where(TaskReview.tenant_id == task.tenant_id, TaskReview.task_id == task.id)
        .order_by(TaskReview.generation)
    )
    retry_available = (
        task.status == TaskStatus.NEEDS_REVIEW
        and task.stop_intent is None
        and task.current_generation < task.max_runs
        and current.reason in {TaskReason.LEASE_EXPIRED, TaskReason.WORKER_SHUTDOWN}
        and current.id not in unsafe_tool_runs
        and (not current.external_start_possible or task.config_version == 2)
        and min(task.deadline_at, current.run_deadline_at or current.queue_deadline_at)
        > now()
        and any(
            checkpoint["kind"] == "input_ready"
            for checkpoint in checkpoints.get(current.id, [])
        )
    )
    if workflow:
        budget = workflow["budget"]
        needs_model = any(
            step["generation"] == current.generation
            and step["kind"] == "agent"
            and step["state"] != "succeeded"
            for step in workflow["steps"]
        )
        retry_available = (
            retry_available
            and workflow["workflow"]["recovery_version"] == RECOVERY_VERSION
            and not unsafe_tool_runs
            and budget["in_flight"] == budget["unknown"] == 0
            and (
                not needs_model
                or (
                    budget["model_attempts"] < budget["max_model_attempts"]
                    and budget["tokens_charged"] < budget["max_tokens"]
                )
            )
        )
    return {
        **submission_view(task),
        **workflow,
        "title": title,
        **fields(
            task,
            "agent_id reason stop_intent created_at deadline_at finished_at max_runs",
        ),
        "last_event_seq": task.next_event_seq - 1,
        "last_event_id": str(task.next_event_seq - 1),
        "retry_available": retry_available,
        "close_review_available": task.status == TaskStatus.NEEDS_REVIEW,
        "reviews": [
            fields(
                review,
                "run_id generation actor_user_id decision result_status created_at",
            )
            for review in reviews
        ],
        "runs": [
            {
                **fields(
                    run,
                    "id generation status reason retry_of_run_id queue_deadline_at started_at heartbeat_at lease_expires_at run_deadline_at finished_at trace_id input_tokens output_tokens total_tokens",
                ),
                "checkpoints": checkpoints.get(run.id, []),
                "tool_executions": executions.get(run.id, []),
            }
            for run in runs
        ],
    }


async def execution_request(db, run, *, settings, vault, signing_key):
    task = await db.get(Task, run.task_id)
    if task.input_key_version != "v1" or task.config_version not in {1, 2}:
        raise TaskInputUnavailable("Unknown task input version")
    identity = await active_identity(db, task.tenant_id, task.user_id)
    if identity is None:
        raise TaskInputUnavailable("Task owner is unavailable")
    try:
        require_write(identity)
        model_id, config, _, fingerprint, knowledge = await _agent_config(
            db,
            identity,
            task.agent_id,
            vault,
            signing_key,
            settings,
            version=task.config_version,
        )
    except (HTTPException, ValueError, RuntimeError):
        raise TaskInputUnavailable("Task configuration is unavailable") from None
    if (
        task.config_ref != model_id
        or task.model_config_id != model_id
        or not hmac.compare_digest(task.config_digest, fingerprint)
    ):
        raise TaskInputUnavailable("Task configuration has changed")
    try:
        message = vault.decrypt_task_input(
            task.input_ciphertext,
            tenant=task.tenant_id,
            owner=task.user_id,
            task=task.id,
        )
    except RuntimeError:
        raise TaskInputUnavailable("Task input cannot be decrypted") from None
    return RunRequest(
        message,
        task.session_id,
        run_id=run.id,
        config=config,
        user_id=task.user_id,
        task_id=task.id,
        task_generation=run.generation,
        task_knowledge=knowledge,
    )


async def project_action(
    db,
    target: RunTarget,
    action: TaskAction,
    *,
    worker_id=None,
    terminal: RunEvent | None = None,
    trace_id=None,
    interrupt_reason: TaskReason | None = None,
):
    repo = TaskRepository(db)
    try:
        run = await repo.transition(
            target, action, worker_id=worker_id, interrupt_reason=interrupt_reason
        )
    except ToolOutcomeUnresolved:
        run = await repo.transition(
            target,
            TaskAction.INTERRUPT,
            worker_id=worker_id,
            interrupt_reason=TaskReason.TOOL_EFFECT_UNKNOWN,
        )
        terminal = None
    if run.finished_at is None:
        return run
    task = await db.get(Task, run.task_id)
    first_run_id = (
        run.id
        if run.generation == 1
        else await db.scalar(
            select(TaskRun.id).where(
                TaskRun.tenant_id == task.tenant_id,
                TaskRun.task_id == task.id,
                TaskRun.generation == 1,
            )
        )
    )
    payload = terminal.data if terminal is not None else {}
    success = run.status == RunStatus.SUCCEEDED
    usage = {
        name: count
        for name, count in (public_usage(payload.get("usage")) or {}).items()
        if count <= 2**63 - 1
    }
    if usage.get("total_tokens", 2**64 - 1) < usage.get("input_tokens", 0) + usage.get(
        "output_tokens", 0
    ):
        usage.pop("total_tokens")
    for name, count in usage.items():
        setattr(run, name, count)
    if (
        run.trace_id is None
        and isinstance(trace_id, str)
        and re.fullmatch(r"[a-f0-9]{32}", trace_id)
    ):
        run.trace_id = trace_id
    cancelled = run.status == RunStatus.CANCELLED
    status = "completed" if success else "cancelled" if cancelled else "failed"
    error = None
    if not (success or cancelled):
        code = payload.get("code") or run.reason
        if run.reason in {TaskReason.LEASE_EXPIRED, TaskReason.WORKER_SHUTDOWN}:
            code = "worker_unavailable"
        error = public_error_code(code)
    stop_reason = (
        public_stop_reason(payload.get("stop_reason"))
        if success
        else run.reason
        if cancelled
        else error
    )
    content = payload.get("content") if success else ""
    result = await db.execute(
        update(Message)
        .where(
            Message.tenant_id == task.tenant_id,
            Message.session_id == task.session_id,
            Message.run_id == first_run_id,
            Message.role == "assistant",
            Message.status == "streaming",
        )
        .values(
            status=status,
            content=content if isinstance(content, str) else "",
            error_code=error,
            stop_reason=stop_reason,
            finished_at=run.finished_at,
            updated_at=run.finished_at,
            **usage,
        )
    )
    if result.rowcount != 1:
        raise TaskConflict("Task message projection is unavailable")
    await db.execute(
        update(ChatSession)
        .where(
            ChatSession.tenant_id == task.tenant_id, ChatSession.id == task.session_id
        )
        .values(last_message_at=run.finished_at, updated_at=run.finished_at)
    )
    if success:
        await repo.record_committed_result(task, run)
    return run
