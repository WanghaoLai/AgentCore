"""Short workflow writes under the existing Task/Run transaction fence."""

import hmac
import re
from uuid import UUID, uuid5

from sqlalchemy import func, select

from app.db.schema import Agent, ModelConfig
from app.db.task_schema import Task
from app.db.task_workflow import TaskWorkflow, TaskWorkflowReservation, TaskWorkflowStep
from app.services.resources import fields
from app.tasks.state import RunStatus, TaskConflict
from app.workflows.catalog import canonical_json
from app.workflows.execution import WorkflowStepError

OUTPUT_BYTES = 32768


def input_digest(signing_key, task, encoded):
    material = canonical_json(
        ["workflow-input-v1", task.tenant_id, task.task_id, encoded]
    )
    return hmac.digest(signing_key.encode(), material.encode(), "sha256").hex()


async def create_workflow(
    repo, run, definition, digest, revisions, encoded, signing_key, settings
):
    policy = settings.harness
    meta = TaskWorkflow(
        tenant_id=run.tenant_id,
        task_id=run.task_id,
        workflow_id=definition.workflow_id,
        version=definition.version,
        definition_digest=digest,
        executor_revisions=revisions,
        input_digest=input_digest(signing_key, run, encoded),
        max_model_attempts=policy.max_model_attempts,
        max_tool_calls=policy.max_tool_calls,
        max_tokens=min(
            settings.task_workflow_max_tokens,
            policy.max_total_tokens or settings.task_workflow_max_tokens,
        ),
    )
    repo.db.add(meta)
    await repo.db.flush()
    for ordinal, step in enumerate(definition.steps):
        step_key = uuid5(UUID(run.id), f"workflow-step:{step.step_id}")
        repo.db.add(
            TaskWorkflowStep(
                id=str(step_key),
                tenant_id=run.tenant_id,
                task_id=run.task_id,
                run_id=run.id,
                generation=run.generation,
                ordinal=ordinal,
                step_id=step.step_id,
                kind=step.kind,
                executor_id=step.executor_id,
                executor_revision=revisions[step.executor_id],
                runtime_id=str(uuid5(step_key, "runtime"))
                if step.kind == "agent"
                else None,
                state="pending",
            )
        )
    repo._record_event(
        await repo.db.get(Task, run.task_id),
        run,
        "task.workflow_submitted",
        run.created_at,
        {"workflow_id": definition.workflow_id, "version": definition.version},
    )


def step_query(run):
    return (
        select(TaskWorkflowStep)
        .where(
            TaskWorkflowStep.tenant_id == run.tenant_id,
            TaskWorkflowStep.task_id == run.task_id,
            TaskWorkflowStep.run_id == run.id,
            TaskWorkflowStep.generation == run.generation,
        )
        .order_by(TaskWorkflowStep.ordinal)
    )


async def require_resources(db, task):
    agent = await db.scalar(
        select(Agent)
        .where(
            Agent.id == task.agent_id,
            Agent.tenant_id == task.tenant_id,
            Agent.is_enabled.is_(True),
            Agent.model_config_id == task.model_config_id,
            (Agent.owner_user_id.is_(None) | (Agent.owner_user_id == task.user_id)),
        )
        .with_for_update(read=True)
    )
    model = await db.scalar(
        select(ModelConfig.id)
        .where(
            ModelConfig.id == task.model_config_id,
            ModelConfig.tenant_id == task.tenant_id,
            ModelConfig.is_enabled.is_(True),
            (
                ModelConfig.owner_user_id.is_(None)
                | (ModelConfig.owner_user_id == task.user_id)
            ),
        )
        .with_for_update(read=True)
    )
    if agent is None or model is None:
        raise TaskConflict("Workflow resources are unavailable")


async def change_step(repo, target, worker_id, step_id, *, sealed=None, trace_id=None):
    task, run, _ = await repo.check_external_admission(
        target, worker_id=worker_id, for_new_work=True
    )
    await require_resources(repo.db, task)
    # A waiting resource lock must not extend the lease or absolute deadline.
    now = await repo._now()
    repo._require_owner(run, worker_id, now)
    if repo._deadline(task, run) <= now:
        raise TaskConflict("Workflow deadline elapsed")
    steps = (await repo.db.scalars(step_query(run).with_for_update())).all()
    step = next((entry for entry in steps if entry.step_id == step_id), None)
    expected = "pending" if sealed is None else "running"
    if (
        step is None
        or step.state != expected
        or any(prior.state != "succeeded" for prior in steps[: step.ordinal])
    ):
        raise TaskConflict("Workflow step boundary is unavailable")
    if sealed is None:
        step.state = "running"
        step.started_at = now
        step_event(repo, task, run, step, now, "started")
    else:
        if step.kind == "agent" and await repo.db.scalar(
            select(TaskWorkflowReservation.id)
            .where(
                TaskWorkflowReservation.step_execution_id == step.id,
                TaskWorkflowReservation.tenant_id == task.tenant_id,
                TaskWorkflowReservation.task_id == task.id,
                TaskWorkflowReservation.run_id == run.id,
                TaskWorkflowReservation.generation == run.generation,
                TaskWorkflowReservation.state != "settled",
            )
            .limit(1)
            .with_for_update()
        ):
            raise TaskConflict("Workflow consumption has not settled")
        step.state = "succeeded"
        step.finished_at = now
        step.output_ciphertext = sealed
        if (
            step.runtime_id
            and isinstance(trace_id, str)
            and re.fullmatch(r"[a-f0-9]{32}", trace_id)
        ):
            step.trace_id = trace_id
        step_event(repo, task, run, step, now, "succeeded")
    await repo.db.flush()


def seal_output(vault, task_id, scope, step, result):
    try:
        encoded = canonical_json(result.output.model_dump(mode="json"))
    except (ValueError, TypeError):
        raise WorkflowStepError(step.step_id, "invalid_output") from None
    if len(encoded.encode()) > OUTPUT_BYTES:
        raise WorkflowStepError(step.step_id, "invalid_output")
    return vault.encrypt_workflow_output(
        encoded, tenant=scope.tenant_id, owner=scope.user_id, task=task_id, step=step.id
    )


def step_event(repo, task, run, step, now, phase):
    payload = {
        "step_id": step.step_id,
        "step_execution_id": step.id,
        "state": step.state,
    }
    if step.reason:
        payload["reason"] = step.reason
    repo._record_event(task, run, f"task.step_{phase}", now, payload)


async def finish_workflow(repo, task, run, target, decision, now):
    meta = await repo.db.get(
        TaskWorkflow, (task.tenant_id, task.id), with_for_update=True
    )
    if meta is None:
        return
    steps = (await repo.db.scalars(step_query(run).with_for_update())).all()
    if decision.run == RunStatus.SUCCEEDED:
        await repo.check_external_admission(
            target, worker_id=run.worker_id, for_new_work=True
        )
        await require_resources(repo.db, task)
        current = await repo._now()
        repo._require_owner(run, run.worker_id, current)
        if repo._deadline(task, run) <= current:
            raise TaskConflict("Workflow deadline elapsed")
        if not steps or any(step.state != "succeeded" for step in steps):
            raise TaskConflict("Workflow outputs have not all committed")
    for step in steps:
        if step.state == "running":
            step.state = "failed" if decision.run == RunStatus.FAILED else "interrupted"
            step.reason = decision.reason
            step.finished_at = now
            step_event(repo, task, run, step, now, step.state)
    unsettled = (
        await repo.db.scalars(
            select(TaskWorkflowReservation)
            .where(
                TaskWorkflowReservation.tenant_id == task.tenant_id,
                TaskWorkflowReservation.task_id == task.id,
                TaskWorkflowReservation.run_id == run.id,
                TaskWorkflowReservation.generation == run.generation,
                TaskWorkflowReservation.state == "reserved",
            )
            .with_for_update()
        )
    ).all()
    if unsettled and decision.run == RunStatus.SUCCEEDED:
        raise TaskConflict("Workflow consumption has not settled")
    for reservation in unsettled:
        reservation.state = "unknown"
        reservation.settled_at = now


async def workflow_view(db, task, runs):
    meta = await db.get(TaskWorkflow, (task.tenant_id, task.id))
    if meta is None:
        return {}
    reservations = dict(
        (
            await db.execute(
                select(TaskWorkflowReservation.state, func.count())
                .where(
                    TaskWorkflowReservation.tenant_id == task.tenant_id,
                    TaskWorkflowReservation.task_id == task.id,
                )
                .group_by(TaskWorkflowReservation.state)
            )
        ).all()
    )
    return {
        "kind": "workflow",
        "budget": {
            **fields(
                meta,
                "max_model_attempts max_tool_calls max_tokens model_attempts tool_calls tokens_charged",
            ),
            **fields(task, "deadline_at"),
            "in_flight": reservations.get("reserved", 0),
            "unknown": reservations.get("unknown", 0),
        },
        "workflow": fields(
            meta, "workflow_id version definition_digest executor_revisions"
        ),
        "steps": [
            fields(
                step,
                "id run_id generation ordinal step_id kind executor_id executor_revision"
                " runtime_id trace_id state reason started_at finished_at",
            )
            for run in runs
            for step in await db.scalars(step_query(run))
        ],
    }
