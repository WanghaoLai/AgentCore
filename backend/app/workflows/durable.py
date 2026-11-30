"""Bind the sequential runner to one claimed Durable Task Run."""

import hmac
import json
import os
from dataclasses import replace
from uuid import UUID, uuid5

from pydantic import ValidationError

from app.harness.budget import BudgetLimitError
from app.harness.governance import BudgetExecutionError
from app.runtime.configured import resolved_key
from app.runtime.privacy import TextRedactor, credential_values
from app.runtime.types import RunEvent
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskInputUnavailable
from app.tasks.tool_executions import ToolLedger
from app.workflows.budget import WorkflowBudget
from app.workflows.catalog import REGISTRY, manifest, validate_input
from app.workflows.definitions import WorkflowRef
from app.workflows.execution import WorkflowExecution, WorkflowRunner, WorkflowScope
from app.workflows.persistence import change_step, input_digest, seal_output, step_query


async def load_workflow(db, run, request, meta, signing_key):
    try:
        ref = WorkflowRef(workflow_id=meta.workflow_id, version=meta.version)
        definition, digest, revisions = manifest(ref)
        data = validate_input(definition, json.loads(request.message))
    except (KeyError, ValidationError, ValueError, TypeError, RecursionError):
        raise TaskInputUnavailable("Stored workflow is unavailable") from None
    steps = (await db.scalars(step_query(run))).all()
    if (
        not hmac.compare_digest(digest, meta.definition_digest)
        or not hmac.compare_digest(
            input_digest(signing_key, run, request.message), meta.input_digest
        )
        or revisions != meta.executor_revisions
        or [(s.step_id, s.kind, s.executor_id, s.executor_revision) for s in steps]
        != [
            (s.step_id, s.kind, s.executor_id, revisions[s.executor_id])
            for s in definition.steps
        ]
        or any(step.state != "pending" for step in steps)
    ):
        raise TaskInputUnavailable("Stored workflow is unavailable")
    return ref, data, {step.step_id: step for step in steps}


async def execute_workflow(worker, control, request, loaded):
    ref, data, steps = loaded
    scope = WorkflowScope(
        tenant_id=request.config.tenant_id,
        agent_id=request.config.agent_id,
        user_id=request.user_id,
    )

    async def authorize(bound, reference, step):
        # Boundary writes also establish current resource/writer authority under SQL locks.
        control.ensure_active()
        return bound == scope and reference == ref and step.step_id in steps

    async def start(step):
        async with worker.sessions.begin() as db:
            await change_step(
                TaskRepository(db), control.target, worker.worker_id, step.step_id
            )

    async def commit(step, result):
        sealed = seal_output(
            worker.vault, request.task_id, scope, steps[step.step_id], result
        )
        async with worker.sessions.begin() as db:
            await change_step(
                TaskRepository(db),
                control.target,
                worker.worker_id,
                step.step_id,
                sealed=sealed,
                trace_id=result.trace_id,
            )

    def bind_agent(step):
        record = steps[step.step_id]
        budget = WorkflowBudget(
            worker.sessions,
            control.target,
            worker.worker_id,
            record.id,
            control.ensure_active,
            runtime_id=record.runtime_id,
        )
        ledger = ToolLedger(
            worker.sessions,
            control.target,
            worker.worker_id,
            worker.signing_key,
            control.ensure_active,
            runtime_id=record.runtime_id,
            workflow_budget=budget,
        )
        return replace(
            request,
            run_id=record.runtime_id,
            session_id=str(uuid5(UUID(record.runtime_id), "session")),
            task_run_id=request.run_id,
            step_execution_id=record.id,
            model_admission=control.admit,
            model_execution=budget.execute_model,
            tool_execution=ledger.execute,
        )

    runner = WorkflowRunner(REGISTRY, runtime=worker.runtime)
    try:
        results = await runner.run(
            ref,
            data,
            WorkflowExecution(
                scope,
                control.deadline,
                authorize,
                start_step=start,
                commit_step=commit,
                bind_agent=bind_agent,
            ),
        )
    except (BudgetLimitError, BudgetExecutionError) as error:
        return RunEvent.stopped(request, error.reason), None
    redactor = TextRedactor(
        worker.runtime.secrets
        | credential_values(dict(os.environ))
        | {resolved_key(request.config)}
    )
    final = next(reversed(results.values()))
    return RunEvent(
        "run.completed",
        request.run_id,
        request.session_id,
        {"content": redactor.redact(final.output.answer)},
    ), None
