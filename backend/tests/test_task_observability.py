"""Native Task worker telemetry through Langfuse and the OTLP HTTP boundary."""

import asyncio
import json
import os
import sys

import pytest
from app.db.schema import ModelConfig
from app.tasks.dispatch import RunMessage
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from sqlalchemy import update
from test_task_center import serving
from test_task_delivery_integration import task_status
from test_task_lifecycle_integration import ROOT
from test_task_recovery import expire_lease, relay_for
from test_task_schema_mysql import new_id
from test_task_submission_mysql import MODEL_KEY, SIGNING_KEY, submit
from test_task_submission_mysql import database_factory as _database_factory
from test_task_submission_mysql import task_platform as _task_platform
from test_task_tool_executions import configure_knowledge, retry

database_factory = _database_factory
task_platform = _task_platform
pytestmark = pytest.mark.skipif(
    os.environ.get("AGENTCORE_MYSQL_TEST") != "1", reason="Requires disposable MySQL"
)
CANARY = "private-trace-fixture-prompt"
RESPONSE = "private-trace-fixture-answer"
NATIVE_CALL = "private-trace-fixture-call"

_WORKER = """
import asyncio, sys
from pathlib import Path
from app.db.async_engine import create_engine, session_factory
from app.db.settings import DatabaseSettings
from app.observability import Observability
from app.runtime.configured import ConfiguredNanobotRuntime
from app.services.credentials import CredentialVault
from app.settings import Settings
from app.tasks import worker
from app.tasks.dispatch import RunMessage
from app.tasks.state import TaskAction
from nanobot.config.home import set_home_path
from sqlalchemy.exc import OperationalError

name, directory, key, address, mode, payload = sys.argv[1:]
assert name.startswith("agentcore_test_")

async def main():
    set_home_path(Path(directory) / "nanobot")
    settings = Settings(
        _env_file=None, data_dir=Path(directory), observability_enabled=True,
        langfuse_public_key="pk-local-task-fixture", langfuse_secret_key="sk-local-task-fixture",
        langfuse_base_url=address,
    )
    observation = Observability(settings, key=key)
    assert observation.client is not None
    engine = create_engine(DatabaseSettings().model_copy(update={"database": name}))
    if mode == "mysql_rollback":
        original = worker.project_action
        async def rollback(db, target, action, **kwargs):
            result = await original(db, target, action, **kwargs)
            if action == TaskAction.SUCCEED:
                raise OperationalError("fixture result transaction", None, OSError())
            return result
        worker.project_action = rollback
    try:
        executor = worker.TaskExecutor(
            session_factory(engine), ConfiguredNanobotRuntime(
                settings.data_dir, observability=observation, harness=settings.harness
            ), settings, CredentialVault(settings), key,
        )
        try:
            await executor.execute(RunMessage.model_validate_json(payload))
        except OperationalError:
            assert mode == "mysql_rollback"
            print("RESULT_ROLLED_BACK", flush=True)
    finally:
        await engine.dispose()
        await observation.aclose()

asyncio.run(main())
"""


async def run_worker(platform, message, address, mode="normal"):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _WORKER,
        platform.db_name,
        str(platform.settings.data_dir),
        SIGNING_KEY,
        address,
        mode,
        message.model_dump_json(),
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=20)
        assert process.returncode == 0, (stdout + stderr).decode()
        return stdout, stderr
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def attributes(span):
    return {
        attr.key: getattr(attr.value, attr.value.WhichOneof("value"))
        for attr in span.attributes
    }


@pytest.mark.asyncio
async def test_task_run_attempts_and_receipts_join_native_spans_on_local_otlp(
    task_platform,
):
    http = FastAPI()
    wire = []
    exporter_status = 200

    @http.post("/api/public/otel/v1/traces")
    async def collect(request: Request):
        wire.append(await request.body())
        return Response(status_code=exporter_status)

    @http.post("/v1/chat/completions")
    async def provider(request: Request):
        payload = await request.json()
        chunk_base = {
            "id": "local-task-response",
            "created": 1,
            "model": "task-fixture",
        }
        tool = payload["messages"][-1]["role"] != "tool"
        message = {"role": "assistant", "content": RESPONSE}
        if tool:
            [definition] = payload["tools"]
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": NATIVE_CALL,
                        "type": "function",
                        "function": {
                            "name": definition["function"]["name"],
                            "arguments": json.dumps(
                                {"document_id": "harness-overview"}
                            ),
                        },
                    }
                ],
            }
        finish = "tool_calls" if tool else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}
        if not payload.get("stream"):
            return dict(
                chunk_base,
                object="chat.completion",
                choices=[{"index": 0, "message": message, "finish_reason": finish}],
                usage=usage,
            )

        async def chunks():
            if tool:
                message["tool_calls"][0]["index"] = 0
            for delta, reason, usage_now in [
                (message, None, None),
                ({}, finish, usage),
            ]:
                body = dict(
                    chunk_base,
                    object="chat.completion.chunk",
                    choices=[{"index": 0, "delta": delta, "finish_reason": reason}],
                )
                if usage_now:
                    body["usage"] = usage_now
                yield "data: " + json.dumps(body) + "\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    async with task_platform() as platform, serving(http) as url:
        configure_knowledge(platform)
        async with platform.sessions.begin() as db:
            await db.execute(
                update(ModelConfig)
                .where(ModelConfig.id == platform.graph["model_config_id"])
                .values(base_url=url + "/v1")
            )

        async def submit_trace_task():
            response = await submit(platform, new_id(), message=CANARY)
            assert response.status_code == 202
            return RunMessage(
                version=1,
                tenant_id=platform.graph["tenant_id"],
                task_id=response.json()["task_id"],
                generation=1,
            )

        message = await submit_trace_task()
        task_id = str(message.task_id)
        stdout, _ = await run_worker(platform, message, url, "mysql_rollback")
        assert b"RESULT_ROLLED_BACK" in stdout
        unresolved = await task_status(platform, task_id)
        [old] = unresolved["runs"]
        assert unresolved["status"] == "running"
        assert old["trace_id"] and not any(
            row["kind"] == "result_committed" for row in old["checkpoints"]
        )
        await expire_lease(platform, old["id"])
        await relay_for(platform).expire()
        try_again = await retry(platform, message, old["id"])
        assert try_again.status_code == 202, try_again.text
        await run_worker(platform, message.model_copy(update={"generation": 2}), url)
        final = await task_status(platform, task_id)
        assert final["status"] == "succeeded"
        assert final["runs"][1]["checkpoints"][-1]["kind"] == "result_committed"
        assert final["runs"][0]["trace_id"] == old["trace_id"]
        assert final["runs"][0]["trace_id"] != final["runs"][1]["trace_id"]

        spans = [
            span
            for body in wire
            for resource in ExportTraceServiceRequest.FromString(body).resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        ]
        prefix, meta = "langfuse.trace.metadata.", "langfuse.observation.metadata."
        for run in final["runs"]:
            owned = [span for span in spans if span.trace_id.hex() == run["trace_id"]]
            assert sorted(span.name for span in owned) == [
                "agentcore.agent",
                "agentcore.generation",
                "agentcore.generation",
                "agentcore.tool",
            ]
            root = next(span for span in owned if span.name == "agentcore.agent")
            for span in owned:
                values = attributes(span)
                assert values[prefix + "task_id"] == task_id
                assert values[prefix + "run_id"] == run["id"]
                assert values[prefix + "agent_id"] == platform.graph["agent_id"]
                assert values[prefix + "task_generation"] == str(run["generation"])
                if span != root:
                    assert span.parent_span_id == root.span_id
                if span.name == "agentcore.tool":
                    [execution] = run["tool_executions"]
                    assert values[meta + "tool_execution_id"] == execution["id"]
            assert attributes(root)[meta + "status"] == "completed"
        assert all(
            marker.encode() not in b"".join(wire)
            for marker in (
                CANARY,
                RESPONSE,
                NATIVE_CALL,
                MODEL_KEY,
                SIGNING_KEY,
                "harness-overview",
            )
        )

        exporter_status = 400
        other = await submit_trace_task()
        _, stderr = await run_worker(platform, other, url)
        assert b"Observability export failed" in stderr
        assert (await task_status(platform, str(other.task_id)))[
            "status"
        ] == "succeeded"
