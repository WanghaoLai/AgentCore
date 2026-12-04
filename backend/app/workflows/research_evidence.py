"""Read quoted evidence through the current task scope and settled read receipts."""

import json
import re

from sqlalchemy import and_, select

from app.db.task_schema import ToolExecution
from app.db.task_workflow import TaskWorkflow, TaskWorkflowReservation, TaskWorkflowStep
from app.tasks.knowledge import TaskKnowledge
from app.tasks.repository import TaskRepository
from app.tasks.state import TaskConflict
from app.tasks.tool_executions import tool_arguments_digest
from app.workflows.persistence import require_resources
from app.workflows.recovery import verify_consumption
from app.workflows.research import ResearchInput
from app.workflows.research_types import (
    EvidenceReview,
    RejectedEvidence,
    VerifiedEvidence,
)

_URI = re.compile(r"knowledge://([a-f0-9]{32})/documents/([a-z0-9][a-z0-9-]{0,63})")


def require_current_knowledge(data_dir, request):
    frozen = request.task_knowledge
    try:
        current = TaskKnowledge.load(
            data_dir, request.config.tenant_id, request.config.agent_id
        )
    except (OSError, ValueError):
        raise TaskConflict("Research knowledge is unavailable") from None
    if frozen is None or current.capabilities != frozen.capabilities:
        raise TaskConflict("Research knowledge authorization has changed")
    return frozen


def match_evidence(knowledge, receipts, proposals, topic, key, task_id):
    capabilities = {
        server: value
        for (kind, server, tool), value in knowledge.capabilities.items()
        if kind == "tool" and tool == "get_document"
    }
    sources = dict(knowledge.catalogs)
    catalogs = {}
    verified, rejected = [], []
    for candidate in proposals:
        match = _URI.fullmatch(candidate.uri)
        if match is None or match[1] not in capabilities or match[1] not in sources:
            rejected.append(
                RejectedEvidence(id=candidate.id, reason="source_unavailable")
            )
            continue
        source, doc_id = match.groups()
        if source not in catalogs:
            catalogs[source] = {
                item["id"]: item for item in json.loads(sources[source])
            }
        document = catalogs[source].get(doc_id)
        if document is None:
            rejected.append(
                RejectedEvidence(id=candidate.id, reason="source_unavailable")
            )
            continue
        start = document["content"].find(candidate.quote)
        if start < 0:
            rejected.append(RejectedEvidence(id=candidate.id, reason="quote_mismatch"))
            continue
        capability = capabilities[source]
        proof = tool_arguments_digest(
            key,
            knowledge.snapshot.tenant_id,
            task_id,
            capability,
            {"document_id": doc_id},
        )
        receipt = receipts.get((*capability, proof))
        if receipt is None:
            rejected.append(
                RejectedEvidence(id=candidate.id, reason="document_read_unproven")
            )
            continue
        verified.append(
            VerifiedEvidence(
                id=candidate.id,
                uri=candidate.uri,
                quote=document["content"][start : start + len(candidate.quote)],
                source_id=source,
                document_id=doc_id,
                title=document["title"],
                capability_revision=capability[1],
                quote_start=start,
                receipt_id=receipt,
            )
        )
    return EvidenceReview(
        topic=topic,
        knowledge_available=bool(capabilities),
        verified=verified,
        rejected=rejected,
    )


async def review_task_evidence(
    worker, control, request, data, agent_step, verify_step, proposals
):
    control.ensure_active()
    knowledge = require_current_knowledge(worker.settings.data_dir, request)
    async with worker.sessions.begin() as db:
        repo = TaskRepository(db)
        task, run, _ = await repo.check_external_admission(
            control.target, worker_id=worker.worker_id, for_new_work=True
        )
        await require_resources(db, task)
        active = await db.get(TaskWorkflowStep, verify_step.id, with_for_update=True)
        original = await db.get(
            TaskWorkflowStep,
            agent_step.source_step_id or agent_step.id,
            with_for_update=True,
        )
        if (
            active is None
            or (
                active.tenant_id,
                active.task_id,
                active.run_id,
                active.generation,
                active.state,
            )
            != (task.tenant_id, task.id, run.id, run.generation, "running")
            or original is None
            or (original.tenant_id, original.task_id, original.step_id, original.state)
            != (task.tenant_id, task.id, agent_step.step_id, "succeeded")
            or original.source_step_id is not None
        ):
            raise TaskConflict("Research step evidence is unavailable")
        meta = await db.get(
            TaskWorkflow, (task.tenant_id, task.id), with_for_update=True
        )
        await verify_consumption(db, task, meta, request)
        ledger = ToolExecution
        reservation = TaskWorkflowReservation
        rows = (
            await db.execute(
                select(
                    ledger.capability_id,
                    ledger.capability_revision,
                    ledger.arguments_hmac,
                    ledger.id,
                )
                .join(
                    reservation,
                    and_(
                        reservation.id == ledger.id,
                        reservation.tenant_id == ledger.tenant_id,
                        reservation.task_id == ledger.task_id,
                        reservation.run_id == ledger.run_id,
                        reservation.generation == ledger.generation,
                    ),
                )
                .where(
                    ledger.tenant_id == task.tenant_id,
                    ledger.task_id == task.id,
                    ledger.run_id == original.run_id,
                    ledger.generation == original.generation,
                    ledger.state == "succeeded",
                    ledger.operation_key.is_(None),
                    reservation.step_execution_id == original.id,
                    reservation.kind == "tool",
                    reservation.state == "settled",
                )
                .order_by(ledger.started_at, ledger.id)
            )
        ).all()
    control.ensure_active()
    receipts = {
        (capability, revision, digest): receipt
        for capability, revision, digest, receipt in reversed(rows)
    }
    return match_evidence(
        knowledge,
        receipts,
        proposals,
        ResearchInput.model_validate(data).topic,
        worker.signing_key.encode(),
        task.id,
    )
