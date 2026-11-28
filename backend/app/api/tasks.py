"""Tenant-scoped submission and status for durable tasks."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import Field

from app.api.contracts import Input
from app.auth import DB, CurrentUser
from app.services.credentials import vault
from app.tasks.service import submission_view, submit_task, task_detail

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


class SubmitTask(Input):
    agent_id: UUID
    message: str = Field(min_length=1, max_length=20000, repr=False)


def task_settings(request):
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not settings.durable_tasks_enabled:
        raise HTTPException(404, "Durable tasks are disabled")
    return settings


@router.post("", status_code=202)
async def submit(
    payload: SubmitTask,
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
    return submission_view(task)


@router.get("/{task_id}")
async def detail(
    task_id: UUID, request: Request, response: Response, identity: CurrentUser, db: DB
):
    task_settings(request)
    response.headers["Cache-Control"] = "no-store"
    return await task_detail(db, identity, str(task_id))
