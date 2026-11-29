"""Session deletion through the normal API against disposable MySQL."""

import asyncio
import os
from datetime import timedelta

import pytest
from app import main
from app.api.contracts import ChatRequest
from app.auth import Identity
from app.db.schema import ChatSession, Message
from app.db.task_schema import Task, TaskRun
from app.runtime.lifecycle_storage import StorageUnsafe
from app.runtime.storage import runtime_parts
from app.runtime.types import RunResult
from app.services import session_lifecycle
from app.services.chat import prepare_chat, recover_interrupted
from app.services.resources import now
from app.tasks.inspection import storage_dry_run
from app.tasks.state import RunStatus, TaskReason, TaskStatus
from fastapi import Request
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_platform_mysql import (  # noqa: F401
    Runtime,
    create_graph,
    mysql_name,
)
from test_platform_mysql import (
    platform as _platform,
)
from test_session_lifecycle import PRIVATE, make_storage, persist
from test_task_lifecycle_integration import cancel, incoming
from test_task_recovery import claim
from test_task_submission_mysql import database_factory  # noqa: F401
from test_task_submission_mysql import task_platform as _task_platform

platform = _platform
task_platform = _task_platform

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AGENTCORE_MYSQL_TEST") != "1",
        reason="Requires disposable MySQL",
    ),
    pytest.mark.asyncio,
]


async def test_queued_delete_fences_both_chat_transports_and_can_retry(
    platform, tmp_path, monkeypatch
):
    async with platform() as (client, tokens, factory, tenant, users):
        owner = tokens["owner"]
        _, agent, session = await create_graph(client, owner)
        target = f"/api/v1/sessions/{session['id']}"
        scope, _, manager = make_storage(
            tmp_path, tenant, agent["id"], users["owner"], session["id"]
        )
        key = "agentcore:" + session["id"]
        persist(manager, key, PRIVATE)
        with scope.workspace_lock():
            waiting = await client.delete(target, headers=owner)
            assert waiting.status_code == 202 and waiting.json()["status"] == "pending"
        assert (
            await client.delete(target, headers=tokens["member"])
        ).status_code == 404
        assert (
            await client.get(target + "/deletion", headers=tokens["member"])
        ).status_code == 404
        assert (
            await client.delete(target, headers=tokens["viewer"])
        ).status_code == 403
        assert (
            await client.get(target + "/messages", headers=owner)
        ).status_code == 409
        assert (
            await client.patch(target, headers=owner, json={"title": "late"})
        ).status_code == 409
        for route in ("/api/v1/chat", "/api/v1/chat/stream"):
            denied = await client.post(
                route,
                headers=owner,
                json={"session_id": session["id"], "message": "cannot revive"},
            )
            assert (
                denied.status_code == 409
                and denied.json()["detail"]["code"] == "session_deletion_pending"
            )
        assert not main.app.state.runtime.requests

        def refuse(_):
            raise StorageUnsafe(PRIVATE)

        with monkeypatch.context() as patch:
            patch.setattr(session_lifecycle, "erase_chat_history", refuse)
            failed = await client.delete(target, headers=owner)
            assert failed.status_code == 202
            assert (
                failed.json()["status"] == "failed"
                and failed.json()["error_code"] == "storage_unsafe"
            )
            assert PRIVATE not in failed.text
        listed = await client.get("/api/v1/sessions", headers=owner)
        assert (
            next(row for row in listed.json() if row["id"] == session["id"])[
                "deletion_status"
            ]
            == "failed"
        )
        assert manager.get_existing(key) is not None

        results = await asyncio.gather(
            client.delete(target, headers=owner), client.delete(target, headers=owner)
        )
        assert {r.status_code for r in results} <= {202, 204}
        assert (await client.delete(target, headers=owner)).status_code == 204
        audit = (await client.get(target + "/deletion", headers=owner)).json()
        assert (
            audit["status"] == "completed"
            and audit["attempts"] == 2
            and audit["completed_at"]
        )
        assert await _missing(factory, session["id"])
        assert manager.get_existing(key) is None
        for route in ("/api/v1/chat", "/api/v1/chat/stream"):
            assert (
                await client.post(
                    route,
                    headers=owner,
                    json={"session_id": session["id"], "message": "late"},
                )
            ).status_code == 404


async def _missing(factory, session_id):
    async with factory() as db:
        return await db.get(ChatSession, session_id) is None


async def test_final_commit_failure_leaves_retryable_intent(platform, tmp_path):
    async with platform() as (client, tokens, factory, tenant, users):
        owner = tokens["owner"]
        _, agent, session = await create_graph(client, owner)
        target = f"/api/v1/sessions/{session['id']}"
        _, _, manager = make_storage(
            tmp_path, tenant, agent["id"], users["owner"], session["id"]
        )
        key = "agentcore:" + session["id"]
        persist(manager, key, PRIVATE)
        assert (
            await client.post(
                "/api/v1/chat",
                headers=owner,
                json={"session_id": session["id"], "message": "saved"},
            )
        ).status_code == 200

        def fail_commit(db):
            if any(
                isinstance(obj, session_lifecycle.SessionDeletion)
                and obj.status == "completed"
                for obj in db.dirty
            ):
                raise OperationalError("injected", {}, RuntimeError(PRIVATE))

        event.listen(Session, "before_commit", fail_commit)
        try:
            failed = await client.delete(target, headers=owner)
            assert failed.status_code == 503 and PRIVATE not in failed.text
        finally:
            event.remove(Session, "before_commit", fail_commit)
        assert manager.get_existing(key) is None
        assert not await _missing(factory, session["id"])
        assert (await client.get(target + "/deletion", headers=owner)).json()[
            "status"
        ] == "pending"
        assert (
            await client.get(target + "/messages", headers=owner)
        ).status_code == 409
        assert (await client.delete(target, headers=owner)).status_code == 204
        assert await _missing(factory, session["id"])


@pytest.mark.parametrize("streaming", [False, True])
async def test_active_chat_cannot_be_deleted_or_recovered_by_another_owner(
    platform, tmp_path, streaming
):
    started, release = asyncio.Event(), asyncio.Event()

    class Blocking(Runtime):
        async def run(self, request):
            started.set()
            await release.wait()
            return RunResult("safe result", request.session_id)

        async def stream(self, request):
            started.set()
            await release.wait()
            async for item in super().stream(request):
                yield item

    async with platform(Blocking()) as (client, tokens, factory, _, _users):
        owner = tokens["owner"]
        _, _, session = await create_graph(client, owner)
        route = "/api/v1/chat/stream" if streaming else "/api/v1/chat"
        chat = asyncio.create_task(
            client.post(
                route,
                headers=owner,
                json={"session_id": session["id"], "message": "active"},
            )
        )
        try:
            await asyncio.wait_for(started.wait(), 5)
            await recover_interrupted(factory, tmp_path)
            assert (
                await client.delete(f"/api/v1/sessions/{session['id']}", headers=owner)
            ).status_code == 409
            async with factory() as db:
                reply = await db.scalar(
                    select(Message).where(
                        Message.session_id == session["id"], Message.role == "assistant"
                    )
                )
                assert reply.status == "streaming"
        finally:
            release.set()
            assert (await chat).status_code == 200


async def test_old_prepared_handle_cannot_recreate_deleted_data(platform):
    async with platform() as (client, tokens, factory, tenant, users):
        owner = tokens["owner"]
        _, _, session = await create_graph(client, owner)
        async with factory() as db:
            old = await prepare_chat(
                ChatRequest(message="stale", session_id=session["id"]),
                Request({"type": "http", "app": main.app}),
                Identity(users["owner"], tenant, "owner"),
                db,
            )
        await old.close()
        assert (
            await client.delete(f"/api/v1/sessions/{session['id']}", headers=owner)
        ).status_code == 204
        with pytest.raises(RuntimeError):
            await old.run()
        assert not main.app.state.runtime.requests


async def test_dry_run_protects_live_and_review_tasks_and_never_deletes(task_platform):
    async with task_platform() as platform:
        chat = await platform.client.post(
            "/api/v1/sessions",
            headers=platform.headers["owner"],
            json={"agent_id": platform.graph["agent_id"]},
        )
        assert chat.status_code == 201
        path = f"/api/v1/sessions/{chat.json()['id']}"
        assert (
            await platform.client.delete(path, headers=platform.headers["stranger"])
        ).status_code == 404
        assert (
            await platform.client.delete(path, headers=platform.headers["owner"])
        ).status_code == 204
        queued, _ = await incoming(platform)
        running, _ = await incoming(platform)
        review, _ = await incoming(platform)
        finished, finished_run = await incoming(platform)
        await claim(platform, running)
        await claim(platform, review)
        assert (await cancel(platform, finished, finished_run)).status_code == 200
        data_dir = platform.settings.data_dir
        with_paths = []
        async with platform.sessions.begin() as db:
            task = await db.get(Task, str(review.task_id))
            run = await db.scalar(select(TaskRun).where(TaskRun.task_id == task.id))
            task.status, task.reason = TaskStatus.NEEDS_REVIEW, TaskReason.LEASE_EXPIRED
            run.status, run.reason = RunStatus.INTERRUPTED, TaskReason.LEASE_EXPIRED
            run.finished_at, run.lease_expires_at = now(), None
            for msg in (queued, running, review, finished):
                task = await db.get(Task, str(msg.task_id))
                run = await db.scalar(select(TaskRun).where(TaskRun.task_id == task.id))
                if msg is finished:
                    task.finished_at = run.finished_at = now() - timedelta(days=45)
                location = data_dir.joinpath(
                    *runtime_parts(
                        task.tenant_id,
                        task.agent_id,
                        task.user_id,
                        task_id=task.id,
                        run_id=run.id,
                    )
                )
                location.mkdir(parents=True)
                evidence = location / "evidence.txt"
                evidence.write_text("do not delete")
                with_paths.append(evidence)
                response = await platform.client.delete(
                    f"/api/v1/sessions/{task.session_id}",
                    headers=platform.headers["owner"],
                )
                assert response.status_code == 409
        report = await storage_dry_run(platform.sessions, data_dir, 30)
        assert report["dry_run"] and report["runs_scanned"] == 4
        assert report["run_storage"]["protected"] == 3
        assert report["run_storage"]["expired_present"] == 1
        assert all(p.read_text() == "do not delete" for p in with_paths)
