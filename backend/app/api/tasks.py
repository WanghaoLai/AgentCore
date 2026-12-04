"""Tenant-scoped submission and status for durable tasks."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import Field

from app.api.contracts import Input
from app.api.streaming import EventStreamingResponse
from app.artifacts.access import read_deliverables
from app.artifacts.types import ArtifactMetadata, file_contract
from app.auth import DB, CurrentUser
from app.services.credentials import vault
from app.tasks.events import task_event_stream, validate_cursor
from app.tasks.recovery import TaskRecovery
from app.tasks.service import (
    cancel_task,
    close_task_review,
    list_tasks,
    submission_view,
    submit_task,
    task_detail,
)
from app.tasks.state import TaskStatus
from app.workflows.catalog import available_workflows
from app.workflows.definitions import WorkflowRef

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


class SubmitTask(Input):
    kind: Literal["agent"] = "agent"
    agent_id: UUID
    message: str = Field(min_length=1, max_length=20000, repr=False)


class SubmitWorkflowTask(Input):
    kind: Literal["workflow"]
    agent_id: UUID
    workflow: WorkflowRef
    input: dict[str, object] = Field(repr=False)


class TaskRunInput(Input):
    generation: int = Field(strict=True, ge=1, le=2**32 - 1)
    run_id: UUID


def task_settings(request):
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not settings.durable_tasks_enabled:
        raise HTTPException(
            404,
            {"code": "durable_tasks_disabled", "message": "Durable tasks are disabled"},
        )
    return settings


@router.post("", status_code=202)
async def submit(
    payload: SubmitTask | SubmitWorkflowTask,
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
    idempotency_key: Annotated[str, Header(pattern=r"^[!-~]{1,128}$")],
):
    settings = task_settings(request)
    task = await submit_task(
        db,
        identity,
        payload,
        idempotency_key,
        settings=settings,
        vault=vault(request),
        signing_key=request.app.state.signing_key,
        secrets=request.app.state.runtime.secrets,
    )
    response.headers["Location"] = f"/api/v1/tasks/{task.id}"
    response.headers["Cache-Control"] = "no-store"
    result = submission_view(task)
    if isinstance(payload, SubmitWorkflowTask):
        result["kind"] = "workflow"
    return result


@router.get("")
async def list_owned(
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    status: TaskStatus | None = None,
    cursor: UUID | None = None,
):
    settings = task_settings(request)
    response.headers["Cache-Control"] = "no-store"
    result = await list_tasks(
        db, identity, limit=limit, cursor=str(cursor) if cursor else None, status=status
    )
    result["submissions_paused"] = settings.task_submissions_paused
    if settings.task_workflows_enabled:
        result["workflows"] = available_workflows()
    return result


@router.get("/{task_id}")
async def detail(
    task_id: UUID, request: Request, response: Response, identity: CurrentUser, db: DB
):
    settings = task_settings(request)
    response.headers["Cache-Control"] = "no-store"
    result = await task_detail(db, identity, str(task_id))
    if settings.task_submissions_paused:
        result["retry_available"] = False
    return result


@router.get("/{task_id}/artifacts")
async def list_artifacts(
    task_id: UUID, request: Request, response: Response, identity: CurrentUser, db: DB
) -> dict[Literal["items"], list[ArtifactMetadata]]:
    settings = task_settings(request)
    entries = await read_deliverables(
        db,
        identity,
        str(task_id),
        vault(request),
        request.app.state.signing_key,
        settings.data_dir,
    )
    response.headers["Cache-Control"] = "no-store"
    return {"items": [metadata for metadata, _ in entries]}


async def _read_artifact(task_id, artifact_id, request, identity, db):
    settings = task_settings(request)
    for metadata, record in await read_deliverables(
        db,
        identity,
        str(task_id),
        vault(request),
        request.app.state.signing_key,
        settings.data_dir,
    ):
        if metadata.id == artifact_id:
            return metadata, record
    raise HTTPException(
        404, "Artifact not found", headers={"Cache-Control": "no-store"}
    )


@router.get("/{task_id}/artifacts/{artifact_id}")
async def artifact_detail(
    task_id: UUID,
    artifact_id: UUID,
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
) -> ArtifactMetadata:
    metadata, _ = await _read_artifact(task_id, artifact_id, request, identity, db)
    response.headers["Cache-Control"] = "no-store"
    return metadata


@router.get("/{task_id}/artifacts/{artifact_id}/download", response_class=Response)
async def download_artifact(
    task_id: UUID, artifact_id: UUID, request: Request, identity: CurrentUser, db: DB
):
    metadata, record = await _read_artifact(task_id, artifact_id, request, identity, db)
    _, media_type = file_contract(record.slot)
    return Response(
        record.content,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{metadata.filename}"',
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{task_id}/cancel")
async def cancel(
    task_id: UUID,
    payload: TaskRunInput,
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
):
    task_settings(request)
    result = await cancel_task(
        db,
        identity,
        str(task_id),
        generation=payload.generation,
        run_id=str(payload.run_id),
    )
    response.headers["Cache-Control"] = "no-store"
    if result["status"] == TaskStatus.CANCELLING:
        response.status_code = 202
    return result


@router.post("/{task_id}/retry", status_code=202)
async def retry(
    task_id: UUID,
    payload: TaskRunInput,
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
):
    settings = task_settings(request)
    recovery = TaskRecovery(settings, vault(request), request.app.state.signing_key)
    result = await recovery.request_retry(
        db,
        identity,
        str(task_id),
        generation=payload.generation,
        run_id=str(payload.run_id),
    )
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/{task_id}/review/close")
async def close_review(
    task_id: UUID,
    payload: TaskRunInput,
    request: Request,
    response: Response,
    identity: CurrentUser,
    db: DB,
):
    task_settings(request)
    response.headers["Cache-Control"] = "no-store"
    return await close_task_review(
        db,
        identity,
        str(task_id),
        generation=payload.generation,
        run_id=str(payload.run_id),
    )


@router.get("/{task_id}/events", response_class=EventStreamingResponse)
async def events(
    task_id: UUID,
    request: Request,
    identity: CurrentUser,
    db: DB,
    last_event_id: Annotated[str | None, Header()] = None,
):
    task_settings(request)
    task = str(task_id)
    cursor, drained = await validate_cursor(db, identity, task, last_event_id)
    # The dependency used for authorization is request-scoped by default.
    # Release its transaction before starting the long-lived read stream.
    await db.close()
    if drained:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return EventStreamingResponse(
        task_event_stream(
            request.app.state.db_sessions,
            identity,
            task,
            cursor,
            expires_at=request.state.auth_expires_at,
        ),
        no_store=True,
    )
