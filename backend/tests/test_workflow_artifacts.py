"""Business artifact persistence, provenance and access on isolated MySQL."""

import json
import os
from datetime import timedelta

import pytest
from app.artifacts.service import ArtifactService, ArtifactUnavailable
from app.artifacts.types import MAX_ARTIFACT_BYTES, ArtifactDraft, ArtifactSlot
from app.db.schema import Membership, ModelConfig
from app.db.task_artifact import TaskArtifact
from app.db.task_schema import Task, TaskEvent, TaskRun
from app.harness.managers import MCPManager
from app.tasks.dispatch import RUN_JOB, Relay, queue_client
from app.tasks.inspection import storage_dry_run
from app.tasks.repository import TaskRepository
from app.workflows import persistence
from app.workflows.catalog import AnalysisInput
from app.workflows.execution import AgentInput
from app.workflows.persistence import change_step, step_query
from nanobot.providers import factory
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from test_durable_workflows import WORKFLOW, submitted
from test_durable_workflows import controlled as _controlled
from test_durable_workflows import pytestmark as _mysql_marks
from test_task_delivery_integration import config, run_burst, task_status
from test_task_delivery_integration import redis_process as _redis_process
from test_task_events import frames, read_events
from test_task_lifecycle_integration import executor_for
from test_task_recovery import expire_lease, kill_worker, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import SIGNING_KEY
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import KnowledgeProvider, configure_knowledge
from test_workflow_recovery import fault_final_result, interrupt_at, retry_workflow

database_factory = _database_factory
task_platform = _task_platform
controlled = _controlled
redis_process = _redis_process
pytestmark = _mysql_marks
ARTIFACT_WORKFLOW = {**WORKFLOW, "version": 3}
DRAFT = ArtifactDraft(
    key="analysis",
    format="json",
    visibility="deliverable",
    content='{"answer":"retained analysis"}',
)
SLOT = ArtifactSlot(key="analysis", format="json", visibility="deliverable")


async def start_prepare(db, message):
    repo = TaskRepository(db)
    worker_id = new_id()
    run = await repo.claim(
        message.target,
        worker_id=worker_id,
        lease=timedelta(seconds=20),
        run_timeout=timedelta(seconds=20),
    )
    await repo.mark_external_start(message.target, worker_id=worker_id)
    await change_step(
        repo,
        message.target,
        worker_id,
        "prepare",
        key=SIGNING_KEY,
        input_payload=AnalysisInput(topic="fixture"),
    )
    task, run, now = await repo.check_external_admission(
        message.target, worker_id=worker_id, for_new_work=True
    )
    first = (await db.scalars(step_query(run))).first()
    return repo, task, run, first, now, worker_id


async def test_artifact_registration_is_idempotent_encrypted_and_immutable(
    task_platform,
):
    async with task_platform(task_workflows_enabled=True) as platform:
        _, _, message = await submitted(platform)
        service = ArtifactService(platform.vault, SIGNING_KEY)
        async with platform.sessions.begin() as db:
            repo, task, run, step, now, worker = await start_prepare(db, message)
            args = (db, task, run, step, now)
            initial = await service.register(*args, (DRAFT,), (SLOT,))
            assert await service.register(*args, (DRAFT,), (SLOT,)) == initial
            with pytest.raises(ArtifactUnavailable, match="conflicts"):
                await service.register(
                    *args,
                    (DRAFT.model_copy(update={"content": '{"answer":"changed"}'}),),
                    (SLOT,),
                )
            await change_step(
                repo,
                message.target,
                worker,
                "prepare",
                key=SIGNING_KEY,
                output_json='{"message":"fixture"}',
                vault=platform.vault,
            )
            step.artifact_refs = [
                entry.reference.model_dump(mode="json") for entry in initial
            ]
        async with platform.sessions.begin() as db:
            [row] = (await db.scalars(select(TaskArtifact))).all()
            assert (
                row.event_seq == step.checkpoint_event_seq
                and row.step_execution_id == step.id
            )
            assert "retained analysis" not in row.content_ciphertext
            assert await service.verify(db, task, step, (SLOT,)) == initial
            with pytest.raises(IntegrityError):
                async with db.begin_nested():
                    await db.execute(
                        delete(TaskEvent).where(
                            TaskEvent.task_id == task.id, TaskEvent.seq == row.event_seq
                        )
                    )
            row.size_bytes += 1
            with pytest.raises(ArtifactUnavailable):
                await service.verify(db, task, step, (SLOT,))
            await db.rollback()


@pytest.mark.parametrize(
    "case", ["duplicate", "secret", "oversized", "json", "wrong-scope"]
)
async def test_artifact_registration_checks_content_limits_and_scope(
    task_platform, case
):
    async with task_platform(task_workflows_enabled=True) as platform:
        _, _, message = await submitted(platform)
        service = ArtifactService(platform.vault, SIGNING_KEY)
        async with platform.sessions.begin() as db:
            _, task, run, step, now, _ = await start_prepare(db, message)
            drafts, slots, secrets = (DRAFT,), (SLOT,), frozenset()
            if case == "duplicate":
                drafts = (DRAFT, DRAFT)
            elif case == "secret":
                drafts = (
                    DRAFT.model_copy(
                        update={"content": r'{"token":"\u79d8-fixture-key"}'}
                    ),
                )
                secrets = {"秘-fixture-key"}
            elif case == "oversized":
                slots = (SLOT.model_copy(update={"format": "markdown"}),)
                drafts = (
                    DRAFT.model_copy(
                        update={
                            "format": "markdown",
                            "content": "界" * MAX_ARTIFACT_BYTES,
                        }
                    ),
                )
            elif case == "json":
                drafts = (DRAFT.model_copy(update={"content": '{"x":1,"x":2}'}),)
            elif case == "wrong-scope":
                step.run_id = new_id()
            with pytest.raises(ArtifactUnavailable):
                await service.register(
                    db, task, run, step, now, drafts, slots, secrets=secrets
                )
            await db.rollback()
        with pytest.raises(ValidationError):
            ArtifactDraft(
                key="../payload.md",
                format="markdown",
                visibility="deliverable",
                content="bad",
            )


@pytest.mark.parametrize("all_committed", [False, True])
async def test_workflow_artifact_is_reused_by_reference(
    task_platform, controlled, monkeypatch, all_committed
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        if all_committed:
            await fault_final_result(platform, monkeypatch, message, run_id)
        else:
            await interrupt_at(platform, monkeypatch, message, run_id, step_id="report")
        replay = await retry_workflow(platform, message, run_id)
        assert replay.status_code == 202, replay.text
        assert (await retry_workflow(platform, message, run_id)).json() == replay.json()
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        status = await task_status(platform, task_id)
        assert status["status"] == "succeeded"
        assert status["budget"]["model_attempts"] == len(controlled) == 1
        async with platform.sessions.begin() as db:
            old = await db.get(TaskRun, run_id)
            new = await db.get(TaskRun, replay.json()["run_id"])
            original = (await db.scalars(step_query(old))).all()[2]
            copy = (await db.scalars(step_query(new))).all()[2]
            assert copy.source_step_id == original.id
            assert copy.artifact_refs == original.artifact_refs
            rows = {
                row.artifact_key: row for row in await db.scalars(select(TaskArtifact))
            }
            assert set(rows) == {"analysis", "working-notes", "report"}
            assert rows["analysis"].generation == rows["working-notes"].generation == 1
            assert rows["report"].generation == (1 if all_committed else 2)
            for row in rows.values():
                event = await db.get(TaskEvent, (row.tenant_id, task_id, row.event_seq))
                assert event.event_type == "task.step_succeeded"
                assert event.payload["step_execution_id"] == row.step_execution_id
                assert "REDACTED" not in json.dumps(event.payload)


@pytest.mark.parametrize(
    "damage", ["ciphertext", "missing", "references", "after-retry"]
)
async def test_workflow_artifact_damage_blocks_recovery(
    task_platform, controlled, monkeypatch, damage
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        await interrupt_at(platform, monkeypatch, message, run_id, step_id="report")
        if damage == "after-retry":
            assert (await retry_workflow(platform, message, run_id)).status_code == 202
        async with platform.sessions.begin() as db:
            row = await db.scalar(
                select(TaskArtifact).where(TaskArtifact.artifact_key == "analysis")
            )
            if damage in {"ciphertext", "after-retry"}:
                row.content_ciphertext = "unavailable"
            elif damage == "missing":
                await db.execute(delete(TaskArtifact).where(TaskArtifact.id == row.id))
            else:
                old = await db.get(TaskRun, run_id)
                (await db.scalars(step_query(old))).all()[2].artifact_refs = None
        if damage == "after-retry":
            await executor_for(platform).execute(
                message.model_copy(update={"generation": 2})
            )
            assert (await task_status(platform, task_id))["status"] != "succeeded"
        else:
            assert (await retry_workflow(platform, message, run_id)).status_code == 409
        assert len(controlled) == 1
        async with platform.sessions() as db:
            assert not await db.scalar(
                select(TaskArtifact.id).where(TaskArtifact.artifact_key == "report")
            )


async def test_artifact_step_event_and_output_rollback_together(
    task_platform, controlled, monkeypatch
):
    async with task_platform(task_workflows_enabled=True) as platform:
        _, run_id, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        original = persistence.step_event

        def fail(repo, task, run, step, now, phase):
            original(repo, task, run, step, now, phase)
            if step.step_id == "structured" and phase == "succeeded":
                raise OperationalError(
                    "injected artifact commit failure", None, RuntimeError()
                )

        with monkeypatch.context() as patch:
            patch.setattr(persistence, "step_event", fail)
            with pytest.raises(OperationalError):
                await executor_for(platform).execute(message)
        async with platform.sessions() as db:
            run = await db.get(TaskRun, run_id)
            structured, report = (await db.scalars(step_query(run))).all()[2:]
            assert structured.state == "running" and report.state == "pending"
            assert structured.artifact_refs is structured.output_ciphertext is None
            assert not await db.scalar(select(TaskArtifact.id))
            assert not await db.scalar(
                select(TaskEvent.seq).where(
                    TaskEvent.event_type == "task.step_succeeded",
                    TaskEvent.payload["step_id"].as_string() == "structured",
                )
            )


@pytest.mark.parametrize("blocker", ["ciphertext", "membership", "resource"])
async def test_only_completed_deliverables_are_accessible_and_read_authority_is_live(
    task_platform, controlled, monkeypatch, blocker
):
    async with task_platform(task_workflows_enabled=True) as platform:
        task_id, run_id, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        base = f"/api/v1/tasks/{task_id}/artifacts"

        async def read(path="", *, role="owner"):
            return await platform.client.get(
                base + path, headers=platform.headers[role]
            )

        await interrupt_at(platform, monkeypatch, message, run_id, step_id="report")
        async with platform.sessions() as db:
            originals = {
                row.artifact_key: row.id
                for row in await db.scalars(select(TaskArtifact))
            }
        analysis = f"/{originals['analysis']}"
        assert (await read()).json() == {"items": []}
        assert (await read(analysis + "/download")).status_code == 404
        replay = await retry_workflow(platform, message, run_id)
        assert replay.status_code == 202, replay.text
        await executor_for(platform).execute(
            message.model_copy(update={"generation": 2})
        )
        result = await read()
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        [structured, report] = result.json()["items"]
        assert (
            structured["id"],
            structured["filename"],
            structured["step_id"],
            structured["generation"],
        ) == (originals["analysis"], "analysis.json", "structured", 1)
        assert (report["filename"], report["step_id"], report["generation"]) == (
            "report.md",
            "report",
            2,
        )
        assert (await read(analysis)).json() == structured
        download = await read(analysis + "/download")
        assert download.json() == {
            "title": "Analysis report",
            "answer": "result [REDACTED]",
        }
        assert download.headers["content-type"] == "application/json"
        assert (
            download.headers["content-disposition"]
            == 'attachment; filename="analysis.json"'
        )
        assert download.headers["x-content-type-options"] == "nosniff"
        assert download.headers["cache-control"] == "no-store"
        assert int(download.headers["content-length"]) == structured["size_bytes"]
        markdown = await read(f"/{report['id']}/download")
        assert markdown.text == "# Analysis report\n\n    result [REDACTED]\n"
        assert markdown.headers["content-type"] == "text/markdown; charset=utf-8"
        for role in ("peer", "stranger", "viewer"):
            assert (await read(role=role)).status_code == 404
            assert (await read(analysis, role=role)).status_code == 404
            assert (await read(analysis + "/download", role=role)).status_code == 404
        assert (await read(f"/{originals['working-notes']}")).status_code == 404
        assert (
            await read(f"/{originals['working-notes']}/download")
        ).status_code == 404
        async with platform.sessions.begin() as db:
            task = await db.get(Task, task_id)
            task.finished_at -= timedelta(days=365)
            if blocker == "ciphertext":
                row = await db.get(TaskArtifact, structured["id"])
                row.content_ciphertext = (
                    await db.get(TaskArtifact, report["id"])
                ).content_ciphertext
            elif blocker == "resource":
                await db.execute(
                    update(ModelConfig)
                    .where(ModelConfig.id == task.model_config_id)
                    .values(is_enabled=False)
                )
            else:
                await db.execute(
                    update(Membership)
                    .where(
                        Membership.tenant_id == task.tenant_id,
                        Membership.user_id == task.user_id,
                    )
                    .values(status="inactive")
                )
        expected = {"ciphertext": 409, "resource": 404, "membership": 401}[blocker]
        assert (await read()).status_code == expected
        assert (await read(analysis)).status_code == expected
        assert (await read(analysis + "/download")).status_code == expected
        report = await storage_dry_run(platform.sessions, platform.settings.data_dir, 1)
        assert report["artifact_storage"]["protected"] == 3
        assert report["artifact_storage"]["protected_bytes"] > structured["size_bytes"]


async def test_download_rechecks_used_knowledge_capability(task_platform, monkeypatch):
    async with task_platform(task_workflows_enabled=True) as platform:
        provider = KnowledgeProvider(configure_knowledge(platform))
        monkeypatch.setattr(factory, "make_provider", lambda settings: provider)
        task_id, _, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        await executor_for(platform).execute(message)
        base = f"/api/v1/tasks/{task_id}/artifacts"
        headers = platform.headers["owner"]
        initial = await platform.client.get(base, headers=headers)
        assert initial.status_code == 200 and len(initial.json()["items"]) == 2
        tenant, agent = platform.graph["tenant_id"], platform.graph["agent_id"]
        manager = MCPManager(platform.settings.data_dir)
        manager.select(tenant, agent, manager.snapshot(tenant, agent).revision, ())
        artifact_id = initial.json()["items"][0]["id"]
        assert (
            await platform.client.get(f"{base}/{artifact_id}/download", headers=headers)
        ).status_code == 404


async def test_artifact_bytes_are_capped_across_steps(task_platform):
    async with task_platform(task_workflows_enabled=True) as platform:
        _, _, message = await submitted(platform)
        service = ArtifactService(platform.vault, SIGNING_KEY)
        async with platform.sessions.begin() as db:
            repo, task, run, step, now, worker = await start_prepare(db, message)
            slots = tuple(
                ArtifactSlot(
                    key=f"part-{index}", format="markdown", visibility="internal"
                )
                for index in range(4)
            )
            drafts = tuple(
                ArtifactDraft(**slot.model_dump(), content="a" * MAX_ARTIFACT_BYTES)
                for slot in slots
            )
            await service.register(db, task, run, step, now, drafts, slots)
            await change_step(
                repo,
                message.target,
                worker,
                "prepare",
                key=SIGNING_KEY,
                output_json='{"message":"fixture"}',
                vault=platform.vault,
            )
            await change_step(
                repo,
                message.target,
                worker,
                "analyze",
                key=SIGNING_KEY,
                input_payload=AgentInput(message="fixture"),
            )
            steps = (await db.scalars(step_query(run))).all()
            with pytest.raises(ArtifactUnavailable, match="Task artifact limit"):
                await service.register(
                    db, task, run, steps[1], await repo._now(), (DRAFT,), (SLOT,)
                )
            await db.rollback()


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_REDIS_TEST") != "1", reason="Requires disposable Redis"
)
async def test_sigkill_preserves_committed_artifact_through_redis_redelivery(
    task_platform, redis_process, controlled
):
    redis_process.start()
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        task_id, run_id, message = await submitted(platform, workflow=ARTIFACT_WORKFLOW)
        await kill_worker(platform, message, "workflow_artifacts")
        await expire_lease(platform, run_id)
        await relay_for(platform).expire()
        async with platform.sessions() as db:
            analysis = await db.scalar(
                select(TaskArtifact).where(TaskArtifact.artifact_key == "analysis")
            )
        assert (await retry_workflow(platform, message, run_id)).status_code == 202
        redis = queue_client(platform.settings)
        try:
            await Relay(platform.sessions, redis, platform.settings).tick()
            [job] = await redis.queued_jobs(
                queue_name=platform.settings.task_queue_name
            )
            await redis.enqueue_job(
                RUN_JOB,
                *job.args,
                _job_id=new_id(),
                _queue_name=platform.settings.task_queue_name,
            )
            await executor_for(platform).execute(message)
            await run_burst(platform, executor_for(platform))
        finally:
            await redis.aclose(close_connection_pool=True)
        state = await task_status(platform, task_id)
        assert state["status"] == "succeeded" and state["budget"]["model_attempts"] == 1
        assert controlled == []
        response = await platform.client.get(
            f"/api/v1/tasks/{task_id}/artifacts/{analysis.id}/download",
            headers=platform.headers["owner"],
        )
        assert response.json()["answer"] == "child response"
        events = frames((await read_events(platform, task_id)).text)
        marker = next(
            event
            for event in events
            if event["type"] == "task.workflow_recovery_queued"
        )
        resumed = frames(
            (await read_events(platform, task_id, cursor=marker["seq"])).text
        )
        assert [
            event["data"]["step_id"]
            for event in resumed
            if event["type"] == "task.step_reused"
        ] == ["prepare", "analyze", "structured"]
        assert all("child response" not in json.dumps(event) for event in resumed)
