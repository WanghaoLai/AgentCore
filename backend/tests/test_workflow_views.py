"""Workflow projections on the actual Chromium and OTLP interfaces."""

import asyncio
import json
import os

import pytest
from app import main
from app.auth import hash_password
from app.db.schema import ModelConfig, User
from app.tasks.dispatch import Relay, queue_client
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from nanobot.providers import factory
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from sqlalchemy import update
from test_durable_workflows import PRIVATE_TOPIC, WORKFLOW, submitted
from test_durable_workflows import controlled as _controlled
from test_durable_workflows import pytestmark as _mysql_marks
from test_task_center import serving
from test_task_delivery_integration import (
    FixtureProvider,
    config,
    run_burst,
    task_status,
)
from test_task_delivery_integration import redis_process as _redis_process
from test_task_lifecycle_integration import ROOT, executor_for
from test_task_observability import attributes, run_worker
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_workflow_isolation import MULTI

database_factory = _database_factory
task_platform = _task_platform
controlled = _controlled
redis_process = _redis_process
pytestmark = _mysql_marks


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_BROWSER_TEST") != "1"
    or os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires Chromium and private Redis",
)
async def test_workflow_browser_submits_exact_version_and_replays_budget_and_steps(
    task_platform, redis_process, controlled, monkeypatch
):
    redis_process.start()
    release = asyncio.Event()
    password = "workflow browser example password 123!"

    class Provider(FixtureProvider):
        async def chat(self, *args, **kwargs):
            await release.wait()
            return await super().chat(*args, **kwargs)

    monkeypatch.setattr(factory, "make_provider", lambda settings: Provider(controlled))
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        async with platform.sessions.begin() as db:
            await db.execute(
                update(User)
                .where(User.id == platform.graph["user_id"])
                .values(password_hash=await hash_password(password))
            )
        redis = queue_client(platform.settings)
        process = worker = None
        try:
            async with serving(main.app) as url:
                process = await asyncio.create_subprocess_exec(
                    "node",
                    str(ROOT / "frontend/tests/workflow-browser.mjs"),
                    url,
                    f"{platform.graph['user_id']}@test.invalid",
                    platform.graph["agent_id"],
                    env={**os.environ, "AGENTCORE_BROWSER_PASSWORD": password},
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                async with asyncio.timeout(35):
                    marker = await process.stdout.readline()
                    assert marker.startswith(b"SUBMITTED "), await process.stderr.read()
                    task_id = marker.decode().split()[1]
                    await Relay(platform.sessions, redis, platform.settings).tick()
                    worker = asyncio.create_task(
                        run_burst(platform, executor_for(platform))
                    )
                    assert await process.stdout.readline() == b"REPLAYED\n", (
                        await process.stderr.read()
                    )
                    release.set()
                    await worker
                    stdout, stderr = await process.communicate()
                    assert process.returncode == 0, (stdout + stderr).decode()
                detail = await task_status(platform, task_id)
                assert (
                    detail["workflow"]["version"] == 2
                    and detail["budget"]["model_attempts"] == 2
                )
        finally:
            release.set()
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            if worker is not None and not worker.done():
                await asyncio.gather(worker, return_exceptions=True)
            await redis.aclose(close_connection_pool=True)


async def test_agent_step_traces_join_the_task_run_with_distinct_runtime_identity(
    task_platform,
):
    api = FastAPI()
    wire = []

    @api.post("/api/public/otel/v1/traces")
    async def collect(request: Request):
        wire.append(await request.body())
        return Response()

    @api.post("/v1/chat/completions")
    async def complete(request: Request):
        body = await request.json()
        usage = {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11}
        message = {"role": "assistant", "content": "controlled model explanation"}
        base = {"id": "workflow-observation", "created": 1, "model": "task-fixture"}
        if not body.get("stream"):
            return dict(
                base,
                object="chat.completion",
                usage=usage,
                choices=[{"index": 0, "message": message, "finish_reason": "stop"}],
            )

        async def chunks():
            for delta, finish in [(message, None), ({}, "stop")]:
                row = dict(
                    base,
                    object="chat.completion.chunk",
                    choices=[{"index": 0, "delta": delta, "finish_reason": finish}],
                )
                if finish:
                    row["usage"] = usage
                yield "data: " + json.dumps(row) + "\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    async with (
        task_platform(task_workflows_enabled=True) as platform,
        serving(api) as url,
    ):
        async with platform.sessions.begin() as db:
            await db.execute(
                update(ModelConfig)
                .where(ModelConfig.id == platform.graph["model_config_id"])
                .values(base_url=url + "/v1")
            )
        task_id, run_id, message = await submitted(platform, workflow=MULTI)
        await run_worker(platform, message, url)
        detail = await task_status(platform, task_id)
        assert (
            detail["status"] == "succeeded" and detail["budget"]["tokens_charged"] == 22
        )
        steps = [step for step in detail["steps"] if step["kind"] == "agent"]
        assert len(steps) == 2 and all(step["trace_id"] for step in steps)
        assert len({step["trace_id"] for step in steps}) == 2
        spans = [
            span
            for body in wire
            for resource in ExportTraceServiceRequest.FromString(body).resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]
        prefix = "langfuse.trace.metadata."
        for step in steps:
            [root] = [
                span
                for span in spans
                if span.trace_id.hex() == step["trace_id"]
                and span.name == "agentcore.agent"
            ]
            metadata = attributes(root)
            assert metadata[prefix + "task_id"] == task_id
            assert metadata[prefix + "task_run_id"] == run_id
            assert metadata[prefix + "step_execution_id"] == step["id"]
            assert metadata[prefix + "run_id"] == step["runtime_id"]
        assert all(PRIVATE_TOPIC.encode() not in payload for payload in wire)


@pytest.mark.skipif(
    os.environ.get("AGENTCORE_BROWSER_TEST") != "1"
    or os.environ.get("AGENTCORE_REDIS_TEST") != "1",
    reason="Requires Chromium and private Redis",
)
@pytest.mark.parametrize("with_artifacts", [False, True])
async def test_workflow_browser_requests_recovery_and_shows_original_generation(
    task_platform, redis_process, controlled, monkeypatch, with_artifacts
):
    from test_workflow_recovery import interrupt_at

    redis_process.start()
    password = "workflow recovery browser fixture 456!"
    async with task_platform(
        task_workflows_enabled=True, **config(redis_process)
    ) as platform:
        task_id, run_id, message = await submitted(
            platform, workflow={**WORKFLOW, "version": 3 if with_artifacts else 1}
        )
        step_id = "report" if with_artifacts else "validate"
        await interrupt_at(platform, monkeypatch, message, run_id, step_id=step_id)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(User)
                .where(User.id == platform.graph["user_id"])
                .values(password_hash=await hash_password(password))
            )
        redis = queue_client(platform.settings)
        process = None
        try:
            async with serving(main.app) as url:
                process = await asyncio.create_subprocess_exec(
                    "node",
                    str(ROOT / "frontend/tests/workflow-recovery-browser.mjs"),
                    url,
                    f"{platform.graph['user_id']}@test.invalid",
                    task_id,
                    step_id,
                    env={**os.environ, "AGENTCORE_BROWSER_PASSWORD": password},
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                async with asyncio.timeout(30):
                    assert await process.stdout.readline() == b"RECOVERY_REPLAYED\n", (
                        await process.stderr.read()
                    )
                    await Relay(platform.sessions, redis, platform.settings).tick()
                    await run_burst(platform, executor_for(platform))
                    stdout, stderr = await process.communicate()
                    assert process.returncode == 0, (stdout + stderr).decode()
            assert len(controlled) == 1
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            await redis.aclose(close_connection_pool=True)
