"""Bind the sequential runner to one claimed Durable Task Run."""

from dataclasses import replace
from functools import partial
from uuid import UUID, uuid5

from app.harness.budget import BudgetLimitError
from app.harness.governance import BudgetExecutionError
from app.runtime.configured import resolved_key
from app.runtime.privacy import TextRedactor, environment_credential_values
from app.runtime.types import RunEvent
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskInputUnavailable
from app.tasks.state import TaskConflict
from app.tasks.tool_executions import ToolLedger
from app.workflows.budget import WorkflowBudget
from app.workflows.catalog import REGISTRY
from app.workflows.execution import (
    StepResult,
    WorkflowExecution,
    WorkflowRunner,
    WorkflowScope,
)
from app.workflows.persistence import change_step, encode_output, require_resources
from app.workflows.recovery import load_definition, load_steps, verify_successor
from app.workflows.research import (
    REPORT_RESEARCH_STEP,
    RESEARCH_ID,
    RESEARCH_STEP,
    VERIFY_RESEARCH_STEP,
)
from app.workflows.research_evidence import (
    require_current_knowledge,
    review_task_evidence,
)


async def load_workflow(db, task, run, request, meta, key, vault):
    try:
        await require_resources(db, task)
        ref, definition, data, revisions = load_definition(
            run, request.message, meta, key
        )
        steps = await load_steps(db, run, definition, revisions)
        prefix = ()
        if run.generation > 1:
            prefix = await verify_successor(
                db, task, run, meta, request, vault, key, definition, steps
            )
        if any(
            step.state != "pending"
            or step.input_digest is not None
            or step.source_step_id is not None
            or step.artifact_refs is not None
            for step in steps[len(prefix) :]
        ):
            raise TaskConflict("Workflow suffix is unavailable")
    except TaskConflict:
        raise TaskInputUnavailable("Stored workflow is unavailable") from None
    return (
        ref,
        data,
        {step.step_id: step for step in steps},
        tuple(StepResult(evidence.output) for evidence in prefix),
        prefix[-1].artifacts if prefix else (),
    )


async def execute_workflow(worker, control, request, loaded):
    ref, data, steps, prefix, artifacts = loaded
    research = ref.workflow_id == RESEARCH_ID
    secrets = (
        worker.runtime.secrets
        | environment_credential_values()
        | {resolved_key(request.config)}
    )
    scope = WorkflowScope(
        tenant_id=request.config.tenant_id,
        agent_id=request.config.agent_id,
        user_id=request.user_id,
    )

    async def authorize(bound, reference, step):
        # Boundary writes also establish current resource/writer authority under SQL locks.
        control.ensure_active()
        return bound == scope and reference == ref and step.step_id in steps

    async def start(step, payload):
        async with worker.sessions.begin() as db:
            await change_step(
                TaskRepository(db),
                control.target,
                worker.worker_id,
                step.step_id,
                key=worker.signing_key,
                input_payload=payload,
            )

    async def commit(step, result):
        encoded = encode_output(step, result)
        if research and step.step_id in {VERIFY_RESEARCH_STEP, REPORT_RESEARCH_STEP}:
            require_current_knowledge(worker.settings.data_dir, request)
        async with worker.sessions.begin() as db:
            committed = await change_step(
                TaskRepository(db),
                control.target,
                worker.worker_id,
                step.step_id,
                key=worker.signing_key,
                output_json=encoded,
                vault=worker.vault,
                trace_id=result.trace_id,
                artifact_drafts=result.drafts,
                artifact_secrets=secrets,
            )
        return committed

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
            config=replace(request.config, stateless_model_requests=True)
            if research
            else request.config,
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
                verified_prefix=prefix,
                restored_artifacts=artifacts,
                research_evidence=partial(
                    review_task_evidence,
                    worker,
                    control,
                    request,
                    data,
                    steps[RESEARCH_STEP],
                    steps[VERIFY_RESEARCH_STEP],
                )
                if research
                else None,
            ),
        )
    except (BudgetLimitError, BudgetExecutionError) as error:
        return RunEvent.stopped(request, error.reason), None
    if research:
        require_current_knowledge(worker.settings.data_dir, request)
    redactor = TextRedactor(secrets)
    final = next(reversed(results.values()))
    return RunEvent(
        "run.completed",
        request.run_id,
        request.session_id,
        {"content": redactor.redact(final.output.answer)},
    ), None
