"""Verify the committed prefix of an interrupted linear workflow."""

import hmac
import json
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID, uuid5

from sqlalchemy import func, select

from app.artifacts.service import ArtifactService
from app.artifacts.types import CommittedArtifact
from app.db.task_review import TaskReview
from app.db.task_schema import TaskCheckpoint, TaskEvent, TaskRun, ToolExecution
from app.db.task_workflow import TaskWorkflowReservation, TaskWorkflowStep
from app.tasks.state import RunStatus, TaskConflict, TaskReason
from app.workflows.catalog import (
    canonical_json,
    manifest,
    step_artifact_slots,
    step_schemas,
    validate_input,
)
from app.workflows.checkpoint import (
    RECOVERY_VERSION,
    open_output,
    output_digest,
    output_scope,
    step_input_digest,
)
from app.workflows.definitions import WorkflowRef
from app.workflows.execution import StepPayload
from app.workflows.persistence import (
    input_digest,
    require_resources,
    step_payload,
    step_query,
    workflow_steps,
)

RECOVERY_REASONS = frozenset({TaskReason.LEASE_EXPIRED, TaskReason.WORKER_SHUTDOWN})
RECOVERY_EVENT = "task.workflow_recovery_queued"


@dataclass(frozen=True, slots=True)
class VerifiedStep:
    original: TaskWorkflowStep
    payload: StepPayload = field(repr=False)
    output: StepPayload = field(repr=False)
    artifacts: tuple[CommittedArtifact, ...] = field(repr=False)


def source_address(source):
    return {
        "source_run_id": source.run_id,
        "source_step_id": source.id,
        "source_generation": source.generation,
    }


def recovery_event(source, count):
    return {
        "source_run_id": source.id,
        "source_generation": source.generation,
        "reused_steps": count,
    }


def load_definition(run, message, meta, key):
    try:
        ref = WorkflowRef(workflow_id=meta.workflow_id, version=meta.version)
        definition, digest, revisions = manifest(ref)
        data = validate_input(definition, json.loads(message))
        if (
            meta.recovery_version not in {None, RECOVERY_VERSION}
            or canonical_json(data) != message
            or not hmac.compare_digest(meta.definition_digest, digest)
            or not hmac.compare_digest(
                meta.input_digest, input_digest(key, run, message)
            )
            or meta.executor_revisions != revisions
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError, RecursionError):
        raise TaskConflict("Stored workflow is unavailable") from None
    return ref, definition, data, revisions


async def load_steps(db, run, definition, revisions):
    rows = (await db.scalars(step_query(run).with_for_update())).all()
    if len(rows) != len(definition.steps):
        raise TaskConflict("Stored workflow steps are unavailable")
    for ordinal, (row, step) in enumerate(zip(rows, definition.steps, strict=True)):
        step_key = uuid5(UUID(run.id), f"workflow-step:{step.step_id}")
        runtime = (
            str(uuid5(step_key, "runtime"))
            if step.kind == "agent" and row.source_step_id is None
            else None
        )
        if (
            row.id,
            row.ordinal,
            row.step_id,
            row.kind,
            row.executor_id,
            row.executor_revision,
            row.runtime_id,
        ) != (
            str(step_key),
            ordinal,
            step.step_id,
            step.kind,
            step.executor_id,
            revisions[step.executor_id],
            runtime,
        ):
            raise TaskConflict("Stored workflow steps are unavailable")
    return rows


def _scope(model, task):
    return (model.tenant_id == task.tenant_id, model.task_id == task.id)


async def verify_consumption(db, task, meta, request):
    """Check live ledger facts under the task fence without changing balances."""
    reservations = (
        await db.scalars(
            select(TaskWorkflowReservation)
            .where(*_scope(TaskWorkflowReservation, task))
            .with_for_update()
        )
    ).all()
    models = [row for row in reservations if row.kind == "model"]
    tools = {row.id: row for row in reservations if row.kind == "tool"}
    if (
        any(
            row.state != "settled" or row.charged_tokens > row.reserved_tokens
            for row in reservations
        )
        or (len(models), len(tools), sum(row.charged_tokens for row in models))
        != (meta.model_attempts, meta.tool_calls, meta.tokens_charged)
        or meta.model_attempts > meta.max_model_attempts
        or meta.tool_calls > meta.max_tool_calls
        or meta.tokens_charged > meta.max_tokens
    ):
        raise TaskConflict("Workflow budget evidence is unavailable")
    await _verify_model_events(db, task, models)
    receipts = (
        await db.scalars(
            select(ToolExecution).where(*_scope(ToolExecution, task)).with_for_update()
        )
    ).all()
    approved = (
        set(request.task_knowledge.capabilities.values())
        if request.task_knowledge
        else set()
    )
    if {row.id for row in receipts} != tools.keys() or any(
        receipt.state not in {"succeeded", "failed_known_no_effect"}
        or receipt.operation_key is not None
        or (receipt.capability_id, receipt.capability_revision) not in approved
        or (receipt.run_id, receipt.generation)
        != (tools[receipt.id].run_id, tools[receipt.id].generation)
        for receipt in receipts
    ):
        raise TaskConflict("Workflow tool evidence is unavailable")
    await _verify_tool_events(db, task, receipts)
    return {row.step_execution_id for row in models}


async def _verify_model_events(db, task, models):
    remaining = Counter(
        (row.run_id, row.generation, row.step_execution_id, state)
        for row in models
        for state in ("reserved", "settled")
    )
    for event in await db.scalars(
        select(TaskEvent)
        .where(
            *_scope(TaskEvent, task),
            TaskEvent.event_type == "task.workflow_budget_updated",
        )
        .order_by(TaskEvent.seq)
        .with_for_update()
    ):
        payload = event.payload
        if (
            event.schema_version != 1
            or not isinstance(payload, dict)
            or not isinstance(payload.get("step_execution_id"), str)
            or payload.get("state") not in ("reserved", "settled")
        ):
            raise TaskConflict("Workflow model reservation events are unavailable")
        key = (
            event.run_id,
            event.generation,
            payload["step_execution_id"],
            payload["state"],
        )
        if (
            remaining[key] <= 0
            or key[-1] == "settled"
            and remaining[(*key[:3], "reserved")] >= remaining[key]
        ):
            raise TaskConflict("Workflow model reservation events are unavailable")
        remaining[key] -= 1
    if any(remaining.values()):
        raise TaskConflict("Workflow model reservation events are unavailable")


async def _verify_tool_events(db, task, receipts):
    checkpoints = {
        (row.run_id, row.generation, row.event_seq)
        for row in await db.scalars(
            select(TaskCheckpoint)
            .where(
                *_scope(TaskCheckpoint, task),
                TaskCheckpoint.kind == "tool_boundary",
                TaskCheckpoint.schema_version == 1,
                TaskCheckpoint.ordinal == TaskCheckpoint.event_seq,
                TaskCheckpoint.config_digest == task.config_digest,
                TaskCheckpoint.artifact_ref.is_(None),
                TaskCheckpoint.artifact_digest.is_(None),
            )
            .with_for_update()
        )
    }
    expected = {
        (row.run_id, row.generation, row.id, row.capability_id, state)
        for row in receipts
        for state in ("started", row.state)
    }
    for event in await db.scalars(
        select(TaskEvent)
        .where(
            *_scope(TaskEvent, task),
            TaskEvent.event_type.like("tool.execution_%"),
        )
        .order_by(TaskEvent.seq)
        .with_for_update()
    ):
        payload = event.payload
        if not isinstance(payload, dict):
            raise TaskConflict("Workflow tool evidence is unavailable")
        state = payload.get("state")
        fact = (
            event.run_id,
            event.generation,
            payload.get("execution_id"),
            payload.get("capability_id"),
            state,
        )
        if (
            not all(isinstance(value, str) for value in fact[2:])
            or fact not in expected
            or event.event_type != f"tool.execution_{state}"
            or (event.run_id, event.generation, event.seq) not in checkpoints
            or (state != "started" and (*fact[:4], "started") in expected)
            or event.schema_version != 1
        ):
            raise TaskConflict("Workflow tool evidence is unavailable")
        expected.remove(fact)
    if expected or len(checkpoints) != 2 * len(receipts):
        raise TaskConflict("Workflow tool evidence is unavailable")


async def verify_step(
    db, task, meta, row, key, vault, payload, schema, *, original=None
):
    if not row.input_digest or not hmac.compare_digest(
        row.input_digest, step_input_digest(key, meta, row, payload)
    ):
        raise TaskConflict("Workflow step input evidence is unavailable")
    event = (
        await db.get(
            TaskEvent,
            (task.tenant_id, task.id, row.checkpoint_event_seq),
            with_for_update=True,
        )
        if row.checkpoint_event_seq
        else None
    )
    expected = step_payload(row)
    if original is not None:
        expected.update(source_address(original))
    if (
        event is None
        or event.run_id != row.run_id
        or event.generation != row.generation
        or event.schema_version != 1
        or event.created_at != row.finished_at
        or event.event_type
        != ("task.step_reused" if original else "task.step_succeeded")
        or event.payload != expected
    ):
        raise TaskConflict("Workflow step commit event is unavailable")
    return open_output(vault, task, meta, row, key, schema)


async def verify_lineage(db, task, meta, row, key, vault, step, payload):
    """Open the original commit and verify any subsequent reuse of it."""
    if row.state != "succeeded" or (row.tenant_id, row.task_id) != (
        task.tenant_id,
        task.id,
    ):
        raise TaskConflict("Workflow step provenance is unavailable")
    original = row
    if row.source_step_id:
        original = await db.get(
            TaskWorkflowStep, row.source_step_id, with_for_update=True
        )
        if (
            original is None
            or original.source_step_id is not None
            or original.state != "succeeded"
            or (
                original.tenant_id,
                original.task_id,
                original.ordinal,
                original.step_id,
                original.executor_revision,
                original.executor_id,
                original.kind,
            )
            != (
                row.tenant_id,
                row.task_id,
                row.ordinal,
                row.step_id,
                row.executor_revision,
                row.executor_id,
                row.kind,
            )
            or original.generation >= row.generation
            or original.artifact_refs != row.artifact_refs
        ):
            raise TaskConflict("Workflow step provenance is unavailable")
    _, schema = step_schemas(step)
    output = await verify_step(db, task, meta, original, key, vault, payload, schema)
    if row.source_step_id and output != await verify_step(
        db, task, meta, row, key, vault, payload, schema, original=original
    ):
        raise TaskConflict("Workflow reused output is unavailable")
    artifacts = await ArtifactService(vault, key).verify(
        db, task, original, step_artifact_slots(step.kind, step.executor_id)
    )
    return original, output, artifacts


async def _verify_step_events(db, task, run, rows):
    expected = []
    for row in rows:
        if row.state == "pending":
            continue
        if row.source_step_id:
            expected.append(("task.step_reused", row.id, row.step_id, "succeeded"))
        else:
            expected.extend(
                [
                    ("task.step_started", row.id, row.step_id, "running"),
                    (f"task.step_{row.state}", row.id, row.step_id, row.state),
                ]
            )
    events = await db.scalars(
        select(TaskEvent)
        .where(
            *_scope(TaskEvent, task),
            TaskEvent.run_id == run.id,
            TaskEvent.generation == run.generation,
            TaskEvent.event_type.startswith("task.step_", autoescape=True),
        )
        .order_by(TaskEvent.seq)
        .with_for_update()
    )
    actual = []
    for event in events:
        payload = event.payload
        if not isinstance(payload, dict) or event.schema_version != 1:
            raise TaskConflict("Workflow step event sequence is unavailable")
        actual.append(
            (
                event.event_type,
                payload.get("step_execution_id"),
                payload.get("step_id"),
                payload.get("state"),
            )
        )
    if actual != expected:
        raise TaskConflict("Workflow step event sequence is unavailable")


async def recovery_prefix(db, task, source, meta, request, vault, key):
    if (
        meta.recovery_version != RECOVERY_VERSION
        or source.status != RunStatus.INTERRUPTED
        or source.reason not in RECOVERY_REASONS
        or task.stop_intent is not None
        or source.generation >= task.max_runs
    ):
        raise TaskConflict("Workflow recovery is unavailable")
    await require_resources(db, task)
    now = await db.scalar(select(func.utc_timestamp(6)))
    terminal = await db.scalar(
        select(TaskEvent)
        .where(
            *_scope(TaskEvent, task),
            TaskEvent.run_id == source.id,
            TaskEvent.generation == source.generation,
        )
        .order_by(TaskEvent.seq.desc())
        .limit(1)
        .with_for_update()
    )
    if (
        min(task.deadline_at, source.run_deadline_at or source.queue_deadline_at) <= now
        or terminal is None
        or terminal.schema_version != 1
        or terminal.event_type != "task.needs_review"
        or terminal.created_at != source.finished_at
        or terminal.payload
        != {
            "task_status": "needs_review",
            "run_status": "interrupted",
            "reason": source.reason,
        }
    ):
        raise TaskConflict("Workflow interruption evidence is unavailable")
    _, definition, data, revisions = load_definition(source, request.message, meta, key)
    rows = await load_steps(db, source, definition, revisions)
    await _verify_step_events(db, task, source, rows)
    models = await verify_consumption(db, task, meta, request)
    prefix = []
    last_event = 0
    unfinished = False
    for row, step in zip(rows, definition.steps, strict=True):
        input_schema, _ = step_schemas(step)
        if unfinished:
            if (
                row.state != "pending"
                or row.input_digest is not None
                or row.artifact_refs is not None
            ):
                raise TaskConflict("Workflow steps do not form a committed prefix")
            continue
        try:
            payload = input_schema.model_validate(data, strict=True)
        except ValueError:
            raise TaskConflict("Workflow step input cannot be restored") from None
        if row.state in {"pending", "interrupted"}:
            if (
                row.artifact_refs is not None
                or row.state == "interrupted"
                and (
                    not row.input_digest
                    or not hmac.compare_digest(
                        row.input_digest, step_input_digest(key, meta, row, payload)
                    )
                )
                or row.state == "pending"
                and row.input_digest is not None
            ):
                raise TaskConflict("Workflow step input evidence is unavailable")
            unfinished = True
            continue
        if (
            row.state != "succeeded"
            or not row.checkpoint_event_seq
            or row.checkpoint_event_seq <= last_event
        ):
            raise TaskConflict("Workflow steps do not form a committed prefix")
        last_event = row.checkpoint_event_seq
        original, output, artifacts = await verify_lineage(
            db, task, meta, row, key, vault, step, payload
        )
        if step.kind == "agent" and original.id not in models:
            raise TaskConflict("Workflow model evidence is unavailable")
        prefix.append(VerifiedStep(original, payload, output, artifacts))
        data = output.model_dump(mode="python")
    if any(step.kind == "agent" for step in definition.steps[len(prefix) :]) and (
        meta.model_attempts >= meta.max_model_attempts
        or meta.tokens_charged >= meta.max_tokens
    ):
        raise TaskConflict("Workflow budget has no remaining model allowance")
    return tuple(prefix)


async def stage_successor(repo, task, source, run, meta, request, prefix, vault, key):
    _, definition, _, revisions = load_definition(run, request.message, meta, key)
    repo._record_event(
        task, run, RECOVERY_EVENT, run.created_at, recovery_event(source, len(prefix))
    )
    for row in workflow_steps(run, definition, revisions):
        if row.ordinal < len(prefix):
            evidence = prefix[row.ordinal]
            output = canonical_json(evidence.output.model_dump(mode="json"))
            row.source_step_id = evidence.original.id
            row.runtime_id = None
            row.state = "succeeded"
            row.finished_at = run.created_at
            row.input_digest = step_input_digest(key, meta, row, evidence.payload)
            row.output_ciphertext = vault.encrypt_workflow_output(
                output, **output_scope(task, row)
            )
            row.artifact_refs = evidence.original.artifact_refs
            row.checkpoint_event_seq = task.next_event_seq
            row.output_digest = output_digest(key, task, meta, row, output)
            repo._record_event(
                task,
                run,
                "task.step_reused",
                run.created_at,
                step_payload(row) | source_address(evidence.original),
            )
        repo.db.add(row)
    await repo.db.flush()


async def verify_successor(db, task, run, meta, request, vault, key, definition, rows):
    source = await db.scalar(
        select(TaskRun)
        .where(
            *_scope(TaskRun, task),
            TaskRun.id == run.retry_of_run_id,
            TaskRun.generation == run.generation - 1,
        )
        .with_for_update()
    )
    review = await db.get(
        TaskReview,
        (task.tenant_id, task.id, run.retry_of_run_id, run.generation - 1),
        with_for_update=True,
    )
    if (
        source is None
        or review is None
        or review.decision != "retry"
        or review.actor_user_id != task.user_id
        or review.result_status != "queued"
    ):
        raise TaskConflict("Workflow recovery authorization is unavailable")
    prefix = await recovery_prefix(db, task, source, meta, request, vault, key)
    events = (
        await db.scalars(
            select(TaskEvent)
            .where(
                *_scope(TaskEvent, task),
                TaskEvent.run_id == run.id,
                TaskEvent.generation == run.generation,
            )
            .order_by(TaskEvent.seq)
            .with_for_update()
        )
    ).all()
    if (
        [event.event_type for event in events]
        != [
            "task.retry_queued",
            RECOVERY_EVENT,
            *["task.step_reused"] * len(prefix),
            "task.claimed",
        ]
        or any(event.schema_version != 1 for event in events)
        or events[1].payload != recovery_event(source, len(prefix))
        or events[1].created_at != run.created_at
    ):
        raise TaskConflict("Workflow recovery plan is unavailable")
    for ordinal, evidence in enumerate(prefix):
        row = rows[ordinal]
        if (
            row.state != "succeeded"
            or row.source_step_id != evidence.original.id
            or row.artifact_refs != evidence.original.artifact_refs
            or row.checkpoint_event_seq != events[ordinal + 2].seq
            or row.finished_at != run.created_at
            or await verify_step(
                db,
                task,
                meta,
                row,
                key,
                vault,
                evidence.payload,
                step_schemas(definition.steps[ordinal])[1],
                original=evidence.original,
            )
            != evidence.output
        ):
            raise TaskConflict("Workflow recovery plan has changed")
    return prefix
