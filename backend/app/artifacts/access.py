"""Authorize each read and open deliverables from the finalized workflow lineage."""

from fastapi import HTTPException
from sqlalchemy import select

from app.artifacts.service import ArtifactService
from app.auth import active_identity, unauthorized
from app.db.task_schema import TaskRun, ToolExecution
from app.db.task_workflow import TaskWorkflow
from app.tasks.knowledge import TaskKnowledge
from app.tasks.service import owned_task
from app.tasks.state import RunStatus, TaskConflict, TaskStatus
from app.workflows.catalog import step_artifact_slots, step_schemas
from app.workflows.checkpoint import RECOVERY_VERSION
from app.workflows.persistence import require_resources
from app.workflows.recovery import load_definition, load_steps, verify_lineage


async def read_deliverables(db, identity, task_id, vault, key, data_dir):
    task = await owned_task(db, identity, task_id, lock=True)
    if await active_identity(db, task.tenant_id, task.user_id, lock=True) is None:
        raise unauthorized()
    if task.status != TaskStatus.SUCCEEDED:
        return ()
    meta = await db.get(TaskWorkflow, (task.tenant_id, task.id), with_for_update=True)
    if meta is None or meta.recovery_version is None:
        return ()
    try:
        await require_resources(db, task)
    except TaskConflict:
        raise HTTPException(404, "Workflow artifacts not found") from None
    run = await db.scalar(
        select(TaskRun)
        .where(
            TaskRun.tenant_id == task.tenant_id,
            TaskRun.task_id == task.id,
            TaskRun.generation == task.current_generation,
            TaskRun.status == RunStatus.SUCCEEDED,
        )
        .with_for_update()
    )
    try:
        if (
            run is None
            or task.input_key_version != "v1"
            or meta.recovery_version != RECOVERY_VERSION
        ):
            raise TaskConflict("Workflow artifacts are unavailable")
        message = vault.decrypt_task_input(
            task.input_ciphertext,
            tenant=task.tenant_id,
            owner=task.user_id,
            task=task.id,
        )
        _, definition, data, revisions = load_definition(run, message, meta, key)
        if not any(
            step_artifact_slots(step.kind, step.executor_id)
            for step in definition.steps
        ):
            return ()
        used_capabilities = (
            (
                await db.execute(
                    select(
                        ToolExecution.capability_id, ToolExecution.capability_revision
                    )
                    .where(
                        ToolExecution.tenant_id == task.tenant_id,
                        ToolExecution.task_id == task.id,
                    )
                    .with_for_update(read=True)
                )
            )
            .tuples()
            .all()
        )
        if used_capabilities:
            try:
                knowledge = TaskKnowledge.load(data_dir, task.tenant_id, task.agent_id)
            except (OSError, RuntimeError, ValueError):
                raise HTTPException(404, "Workflow artifacts not found") from None
            if not set(used_capabilities).issubset(knowledge.capabilities.values()):
                raise HTTPException(404, "Workflow artifacts not found")
        rows = await load_steps(db, run, definition, revisions)
        results = []
        for row, step in zip(rows, definition.steps, strict=True):
            input_schema, _ = step_schemas(step)
            payload = input_schema.model_validate(data, strict=True)
            original, output, artifacts = await verify_lineage(
                db, task, meta, row, key, vault, step, payload
            )
            data = output.model_dump(mode="python")
            results.extend(
                (ArtifactService.metadata(artifact, original), artifact)
                for artifact in artifacts
                if artifact.slot.visibility == "deliverable"
            )
        return tuple(results)
    except (RuntimeError, ValueError, TypeError):
        raise HTTPException(
            409,
            "Workflow artifact evidence is unavailable",
            headers={"Cache-Control": "no-store"},
        ) from None
