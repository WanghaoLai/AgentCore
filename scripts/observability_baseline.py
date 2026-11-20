"""Controlled Phase 1.5 baseline: real nanobot + Langfuse, no external model/data.

Run from repository root: .venv/bin/python scripts/observability_baseline.py
Use --output .local/observability-baseline.json to retain measurements.
"""

import argparse
import asyncio
import contextlib
import hashlib
import importlib.metadata
import json
import socket
import sys
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import uvicorn
from app.api.streaming import event_stream
from app.harness import HarnessConfig
from app.harness.managers import MCPManager, MCPServerSpec
from app.harness.skills import SkillManager
from app.observability import Observability
from app.observability.service import otlp_exporter
from app.runtime import configured
from app.runtime.types import RunRequest, RuntimeConfig
from app.settings import Settings
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.config.home import set_home_path
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SpanExportResult
from pydantic import SecretStr

PRIVATE = "PRIVATE-API-KEY user@example.test confidential-prompt reasoning-secret"


class Collector:
    def __init__(self):
        self.spans = []
        self.broken = False

    def export(self, spans):
        if self.broken:
            raise RuntimeError(PRIVATE)
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


class WireCollector(Collector):
    """Forward already-sanitized SDK spans through real local OTLP HTTP."""

    def __init__(self):
        super().__init__()
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            Compression,
            OTLPSpanExporter,
        )

        self.received = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2097152 or len(owner.received) >= 128:
                    self.send_error(413)
                    return
                owner.received.append(self.rfile.read(size))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.delegate = OTLPSpanExporter(
            endpoint=f"http://127.0.0.1:{self.server.server_port}/v1/traces",
            timeout=2,
            compression=Compression.NoCompression,
        )

    def export(self, spans):
        super().export(spans)
        return self.delegate.export(spans)

    def verify(self):
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )

        decoded = [
            s
            for body in self.received
            for resource in ExportTraceServiceRequest.FromString(body).resource_spans
            for scope in resource.scope_spans
            for s in scope.spans
        ]
        assert len(decoded) == len(self.spans) and decoded
        assert {s.span_id for s in decoded} == {
            s.context.span_id.to_bytes(8, "big") for s in self.spans
        }
        assert all(s.end_time_unix_nano >= s.start_time_unix_nano for s in decoded)
        assert all(
            b"PRIVATE-API-KEY" not in body
            and b"reasoning-secret" not in body
            and b"controlled-key" not in body
            for body in self.received
        )
        roots = {}
        for span in decoded:
            values = {
                a.key: a.value.string_value
                if a.value.WhichOneof("value") == "string_value"
                else a.value.int_value
                for a in span.attributes
            }
            if values.get("langfuse.observation.type") == "agent":
                roots[span.trace_id] = (span, values)
        for span in decoded:
            values = {
                a.key: a.value.string_value
                if a.value.WhichOneof("value") == "string_value"
                else a.value.int_value
                for a in span.attributes
            }
            if values.get("langfuse.observation.type") != "agent":
                root, metadata = roots[span.trace_id]
                assert span.parent_span_id == root.span_id
                if values.get("langfuse.observation.type") == "tool" and metadata.get(
                    "langfuse.observation.metadata.harness_enabled"
                ):
                    assert (
                        values["langfuse.observation.metadata.scope_id"]
                        == metadata["langfuse.observation.metadata.scope_id"]
                    )
                    assert values.get("langfuse.observation.metadata.tool_call_id")
        return {
            "status": "passed",
            "spans": len(decoded),
            "batches": len(self.received),
        }

    def close_wire(self):
        self.delegate.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)


class ControlledTool(Tool):
    name = "baseline_tool"
    description = "Safe test fixture; returns a constant without IO."
    parameters: ClassVar = {
        "type": "object",
        "properties": {"fail": {"type": "boolean"}},
        "additionalProperties": False,
    }

    async def execute(self, fail=False):
        return ToolResult.error(PRIVATE) if fail else PRIVATE


async def baseline(*, publish=False, harness=False, wire=False):
    # Preserve real startup settings before synthetic credentials activate the
    # native SDK in this isolated process.
    actual_settings = Settings() if publish else None
    provider = FastAPI()
    received = []
    stalled = asyncio.Event()

    @provider.post("/v1/messages")
    async def anthropic(request: Request):
        payload = await request.json()
        received.append(payload)
        message = {
            "id": "anthropic-controlled",
            "type": "message",
            "role": "assistant",
            "model": payload["model"],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 0},
        }
        if payload.get("stream"):

            async def chunks():
                events = [
                    ("message_start", {"message": message}),
                    (
                        "content_block_start",
                        {"index": 0, "content_block": {"type": "text", "text": ""}},
                    ),
                    (
                        "content_block_delta",
                        {"index": 0, "delta": {"type": "text_delta", "text": PRIVATE}},
                    ),
                    ("content_block_stop", {"index": 0}),
                    (
                        "message_delta",
                        {
                            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                            "usage": {"output_tokens": 3},
                        },
                    ),
                    ("message_stop", {}),
                ]
                for kind, fields in events:
                    yield f"event: {kind}\ndata: {json.dumps({'type': kind, **fields})}\n\n"

            return StreamingResponse(chunks(), media_type="text/event-stream")
        return {
            **message,
            "content": [{"type": "text", "text": PRIVATE}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 3},
        }

    @provider.post("/v1/chat/completions")
    async def complete(request: Request):
        payload = await request.json()
        received.append(payload)
        messages = payload["messages"]
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if user.startswith("FAIL "):
            return JSONResponse(
                status_code=400,
                content={
                    "error": {"message": PRIVATE, "type": "invalid_request_error"}
                },
            )
        tool = "TOOL" in user and (
            messages[-1]["role"] != "tool" or user.startswith("LOOP-TOOL")
        )
        message = {"role": "assistant", "content": PRIVATE if not tool else None}
        baseline_tool = any(
            item["function"]["name"] == "baseline_tool"
            for item in payload.get("tools", [])
        )
        if tool:
            message["tool_calls"] = [
                {
                    "id": "private-tool-id-" + str(len(received)),
                    "type": "function",
                    "function": {
                        "name": "baseline_tool" if baseline_tool else "message",
                        "arguments": json.dumps(
                            {"fail": "TOOL-ERROR" in user}
                            if baseline_tool
                            else {
                                "content": PRIVATE
                                + (
                                    "-FAIL"
                                    if "TOOL-ERROR" in user
                                    or user.startswith("LOOP-TOOL")
                                    else ""
                                )
                            }
                        ),
                    },
                }
            ]
        if user.startswith("MCP-RESEARCH"):
            assert "为事实附上工具实际返回的" in str(messages)
            previous = (
                json.loads(messages[-1]["content"])
                if messages[-1]["role"] == "tool"
                else None
            )
            raw = "get_document" if previous and "matches" in previous else "search"
            tool = previous is None or "matches" in previous
            message = {"role": "assistant", "content": None if tool else PRIVATE}
            if tool:
                name = next(
                    t["function"]["name"]
                    for t in payload["tools"]
                    if t["function"]["name"].endswith("_" + raw)
                )
                args = (
                    {"query": "Agent", "limit": 1}
                    if raw == "search"
                    else {"document_id": previous["matches"][0]["id"]}
                )
                message["tool_calls"] = [
                    {
                        "id": "controlled-" + str(len(received)),
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ]
            else:
                assert "knowledge://" in previous["citation"]
        finish = "tool_calls" if tool else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}
        common = {"id": "controlled", "created": 1, "model": "controlled-model"}
        if payload.get("stream"):

            async def chunks():
                delta = {k: v for k, v in message.items() if k != "role"}
                if tool:
                    delta["tool_calls"][0]["index"] = 0
                yield (
                    "data: "
                    + json.dumps(
                        {
                            **common,
                            "object": "chat.completion.chunk",
                            "choices": [
                                {"index": 0, "delta": delta, "finish_reason": None}
                            ],
                        }
                    )
                    + "\n\n"
                )
                if "STALL" in user:
                    stalled.set()
                    await asyncio.sleep(30)
                yield (
                    "data: "
                    + json.dumps(
                        {
                            **common,
                            "object": "chat.completion.chunk",
                            "choices": [
                                {"index": 0, "delta": {}, "finish_reason": finish}
                            ],
                            "usage": usage,
                        }
                    )
                    + "\n\n"
                )
                yield "data: [DONE]\n\n"

            return StreamingResponse(chunks(), media_type="text/event-stream")
        return {
            **common,
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage,
        }

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(
            provider,
            log_level="critical",
            ws="none",
            lifespan="off",
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[listener]))
    collector = WireCollector() if wire else Collector()
    original_build = configured.build_bot
    rows = []
    observation = None
    try:
        async with asyncio.timeout(5):
            while not server.started:
                await asyncio.sleep(0.01)
        with tempfile.TemporaryDirectory(
            prefix="agentcore-observability-"
        ) as directory:
            data = Path(directory)
            set_home_path(data / "nanobot")
            settings = Settings(
                _env_file=None,
                data_dir=data,
                observability_enabled=True,
                langfuse_public_key="pk-baseline",
                langfuse_secret_key="sk-baseline",
                langfuse_base_url="http://127.0.0.1:1",
            )
            observation = Observability(
                settings, key="controlled-anonymization-key", exporter=collector
            )
            assert observation.client is not None
            runtime = configured.ConfiguredNanobotRuntime(
                data,
                observability=observation,
                **({"harness": HarnessConfig(enabled=True)} if harness else {}),
            )
            governed_executions = []

            def build(*args, **kwargs):
                bot = original_build(*args, **kwargs)
                if kwargs.get("governance") is None:
                    bot._loop.tools.register(ControlledTool())
                else:
                    # Controlled IO body on the real admitted native type. Avoid
                    # real message delivery suppressing the ordinary SDK reply.
                    async def execute(content, **kwargs):
                        governed_executions.append(True)
                        return (
                            ToolResult.error(PRIVATE)
                            if content.endswith("-FAIL")
                            else PRIVATE
                        )

                    bot._loop.tools.get("message").execute = execute
                return bot

            configured.build_bot = build
            config = RuntimeConfig(
                str(uuid4()),
                str(uuid4()),
                "custom",
                "controlled-model",
                base_url=f"http://127.0.0.1:{listener.getsockname()[1]}/v1",
                api_key=SecretStr("controlled-key"),
            )

            def request(mode):
                return RunRequest(
                    mode + " " + PRIVATE,
                    str(uuid4()),
                    config=config,
                    user_id="local-user@example.test",
                )

            async def execute(mode, stream=False):
                run = request(mode)
                before = len(governed_executions)
                start = time.perf_counter()
                if stream:
                    frames = [
                        frame
                        async for frame in event_stream(runtime, run, heartbeat=0.01)
                    ]
                    assert "event: run.completed" in "".join(frames)
                else:
                    result = await runtime.run(run)
                    assert (
                        result.content == PRIVATE
                        and result.run_id == run.run_id
                        and result.trace_id
                    )
                elapsed = round((time.perf_counter() - start) * 1000, 2)
                await asyncio.to_thread(observation.client.flush)
                spans = [
                    s
                    for s in collector.spans
                    if s.attributes.get("langfuse.trace.metadata.run_id") == run.run_id
                ]
                roots = [s for s in spans if s.name == "agentcore.agent"]
                generations = [s for s in spans if s.name == "agentcore.generation"]
                tools = [s for s in spans if s.name == "agentcore.tool"]
                assert len(roots) == 1, [
                    (s.name, dict(s.attributes)) for s in collector.spans
                ]
                mcp_research = mode.startswith("MCP-RESEARCH")
                assert len(generations) == (
                    3 if mcp_research else 2 if "TOOL" in mode else 1
                ), [(s.name, dict(s.attributes)) for s in spans]
                expected_tools = (
                    2 if mcp_research else int("TOOL" in mode and "DENIED" not in mode)
                )
                assert len(tools) == expected_tools
                if runtime.harness.enabled:
                    assert len(governed_executions) - before == (
                        0 if mcp_research else expected_tools
                    )
                if tools:
                    assert tools[0].attributes[
                        "langfuse.observation.metadata.status"
                    ] == ("failed" if "TOOL-ERROR" in mode else "completed")
                for generation in generations:
                    counts = json.loads(
                        generation.attributes["langfuse.observation.usage_details"]
                    )
                    assert counts.get("input", counts.get("input_tokens")) == 10, counts
                    assert counts.get("output", counts.get("output_tokens")) == 3
                root = roots[0]
                if runtime.harness.enabled:
                    attrs = root.attributes
                    prefix = "langfuse.observation.metadata."
                    assert attrs[prefix + "model_attempts"] == len(generations)
                    assert attrs[prefix + "tool_calls"] == len(tools)
                    assert attrs[prefix + "budget_reported_tokens"] == 13 * len(
                        generations
                    )
                    assert (
                        attrs[prefix + "budget_estimated_tokens"]
                        == attrs[prefix + "budget_active_reservations"]
                        == 0
                    )
                    assert attrs[prefix + "stop_reason"] == "completed"
                    assert "langfuse.observation.usage_details" not in attrs
                    assert (
                        sum(
                            attrs[prefix + p]
                            for p in ("queue_ms", "execution_ms", "cleanup_ms")
                        )
                        <= attrs[prefix + "duration_ms"] + 3
                    )
                    for tool_span in tools:
                        assert (
                            tool_span.attributes[prefix + "scope_id"]
                            == attrs[prefix + "scope_id"]
                        )
                        assert tool_span.attributes.get(prefix + "tool_call_id")
                    if mcp_research:
                        assert attrs[prefix + "mcp_connected"] == 1
                assert root.attributes.get(
                    "langfuse.observation.metadata.tool_blocked_policy", 0
                ) == int("DENIED" in mode)
                assert root.attributes["session.id"] == run.session_id
                assert (
                    root.attributes["langfuse.trace.metadata.agent_id"]
                    == config.agent_id
                )
                assert root.attributes["user.id"] != run.user_id
                assert all(s.context.trace_id == root.context.trace_id for s in spans)
                assert all(s.attributes["session.id"] == run.session_id for s in spans)
                assert all(
                    s.parent.span_id == root.context.span_id
                    for s in spans
                    if s is not root
                )
                assert (
                    root.attributes["langfuse.observation.metadata.status"]
                    == "completed"
                )
                assert root.attributes[
                    "langfuse.observation.metadata.total_tokens"
                ] == 13 * len(generations)
                assert all(s.end_time >= s.start_time for s in spans)
                rows.append(
                    {
                        "scenario": mode,
                        "run_id": run.run_id,
                        "trace_id": f"{root.context.trace_id:032x}",
                        "duration_ms": elapsed,
                        "generations": len(generations),
                        "tools": len(tools),
                        "total_tokens": 13 * len(generations),
                        "status": "completed",
                        **(
                            {
                                "model_attempts": root.attributes[
                                    "langfuse.observation.metadata.model_attempts"
                                ],
                                "budget_reported_tokens": root.attributes[
                                    "langfuse.observation.metadata.budget_reported_tokens"
                                ],
                            }
                            if runtime.harness.enabled
                            else {}
                        ),
                    }
                )

            await execute("NORMAL")
            await execute("SSE", True)
            await execute("TOOL", True)
            await execute("TOOL-NORMAL")
            await execute("TOOL-ERROR", True)
            if runtime.harness.enabled:
                original_policy = runtime.harness
                try:
                    runtime.harness = original_policy.model_copy(
                        update={"denied_tools": ("message",)}
                    )
                    await execute("TOOL-DENIED", True)
                finally:
                    runtime.harness = original_policy
            openai_config = config
            config = replace(
                config,
                provider="anthropic",
                model="claude-controlled",
                base_url=f"http://127.0.0.1:{listener.getsockname()[1]}",
            )
            await execute("ANTHROPIC")
            await execute("ANTHROPIC-SSE", True)
            config = openai_config
            await asyncio.gather(
                execute("CONCURRENT-A", True), execute("CONCURRENT-B", True)
            )
            if runtime.harness.enabled:
                manager = MCPManager(data)
                revision, server_spec = manager.save(
                    config.tenant_id,
                    0,
                    MCPServerSpec(
                        name="knowledge",
                        transport="knowledge",
                        tools=["search", "get_document"],
                    ),
                )
                revision = manager.select(
                    config.tenant_id, config.agent_id, revision, (server_spec.id,)
                )
                skills = SkillManager(data)
                revision, _ = skills.publish(
                    config.tenant_id, revision, "business-research"
                )
                revision = skills.select(
                    config.tenant_id, config.agent_id, revision, ("business-research",)
                )
                await execute("MCP-RESEARCH $business-research", True)
                manager.select(
                    config.tenant_id, config.agent_id, revision, (), skill_names=()
                )
                for mode, changes, expected_reason in (
                    ("TOOL-BUDGET", {"max_model_attempts": 1}, "budget_exceeded"),
                    ("LOOP-TOOL", {}, "loop_detected"),
                    ("QUEUE-TIMEOUT", {"queue_timeout_s": 0.03}, "queue_timeout"),
                ):
                    policy = runtime.harness
                    runtime.harness = policy.model_copy(update=changes)
                    run = request(mode)
                    locked = mode == "QUEUE-TIMEOUT"
                    if locked:
                        await runtime._lock.acquire()
                    try:
                        frames = [
                            f async for f in event_stream(runtime, run, heartbeat=0.01)
                        ]
                        codes = [
                            json.loads(line[6:])["data"].get("code")
                            for frame in frames
                            for line in frame.splitlines()
                            if line.startswith("data: ")
                            and '"type": "run.failed"' in line
                        ]
                        assert expected_reason in codes, (mode, codes)
                    finally:
                        if locked:
                            runtime._lock.release()
                        runtime.harness = policy
                    await asyncio.to_thread(observation.client.flush)
                    spans = [
                        s
                        for s in collector.spans
                        if s.attributes.get("langfuse.trace.metadata.run_id")
                        == run.run_id
                    ]
                    root = next(s for s in spans if s.name == "agentcore.agent")
                    generations = [s for s in spans if s.name == "agentcore.generation"]
                    tools = [s for s in spans if s.name == "agentcore.tool"]
                    attrs, prefix = root.attributes, "langfuse.observation.metadata."
                    assert attrs[prefix + "stop_reason"] == expected_reason
                    assert attrs[prefix + "model_attempts"] == len(generations)
                    assert attrs[prefix + "tool_calls"] == len(tools)
                    assert attrs[prefix + "budget_reported_tokens"] == 13 * len(
                        generations
                    )
                    if expected_reason == "loop_detected":
                        assert (
                            attrs[prefix + "loop_hard_stops"] == 1
                            and attrs[prefix + "loop_warnings"] > 0
                        )
                    if locked:
                        assert (
                            not generations
                            and not tools
                            and attrs[prefix + "execution_ms"] == 0
                        )
                    rows.append(
                        {
                            "scenario": mode,
                            "status": "failed",
                            "stop_reason": expected_reason,
                            "generations": len(generations),
                            "tools": len(tools),
                            "model_attempts": attrs[prefix + "model_attempts"],
                            "budget_reported_tokens": attrs[
                                prefix + "budget_reported_tokens"
                            ],
                        }
                    )
            assert not trace.get_current_span().get_span_context().is_valid
            run = request("FAIL")
            try:
                await runtime.run(run)
                raise AssertionError("Expected provider failure")
            except RuntimeError:
                pass
            await asyncio.to_thread(observation.client.flush)
            failed = [
                s
                for s in collector.spans
                if s.attributes.get("langfuse.trace.metadata.run_id") == run.run_id
                and s.name == "agentcore.agent"
            ]
            assert (
                len(failed) == 1
                and failed[0].attributes["langfuse.observation.metadata.status"]
                == "failed"
            )
            rows.append({"scenario": "FAIL", "status": "failed"})
            run = request("FAIL")
            frames = [frame async for frame in event_stream(runtime, run)]
            assert "event: run.failed" in "".join(frames)
            assert "reasoning-secret" not in "".join(frames)
            rows.append({"scenario": "SSE-FAIL", "status": "failed"})
            # Cancel while waiting for the shared runtime lock, before a bot exists.
            await runtime._lock.acquire()
            queued = runtime.stream(request("QUEUE-CANCEL"))
            assert (await anext(queued)).type == "run.started"
            waiter = asyncio.create_task(anext(queued))
            await asyncio.sleep(0.01)
            waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiter
            await queued.aclose()
            runtime._lock.release()
            assert not observation.active and not observation.pending
            rows.append({"scenario": "QUEUE-CANCEL", "status": "cancelled"})
            # Real event_stream creates a new task for every anext; cancellation must
            # end the native task/root even when the provider is waiting for more data.
            run = request("STALL")
            source = event_stream(runtime, run, heartbeat=0.01)
            assert "run.started" in await anext(source)
            pending = asyncio.create_task(anext(source))
            await asyncio.wait_for(stalled.wait(), 5)
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending
            await source.aclose()
            await asyncio.to_thread(observation.client.flush)
            cancelled = [
                s
                for s in collector.spans
                if s.attributes.get("langfuse.trace.metadata.run_id") == run.run_id
                and s.name == "agentcore.agent"
            ]
            assert (
                len(cancelled) == 1
                and cancelled[0].attributes["langfuse.observation.metadata.status"]
                == "cancelled"
            )
            cancelled_children = [
                s
                for s in collector.spans
                if s.attributes.get("langfuse.trace.metadata.run_id") == run.run_id
                and s.name == "agentcore.generation"
            ]
            assert len(cancelled_children) == 1
            assert (
                cancelled_children[0].attributes["langfuse.observation.metadata.status"]
                == "cancelled"
            )
            assert (
                not runtime._lock.locked()
                and not observation.active
                and not observation.pending
            )
            rows.append({"scenario": "DISCONNECT", "status": "cancelled"})
            # Export failure has no effect on business results, even after explicit flush.
            collector.broken = True
            assert (await runtime.run(request("EXPORT-FAIL"))).content == PRIVATE
            await asyncio.to_thread(observation.client.flush)
            collector.broken = False
            rows.append({"scenario": "EXPORT-FAIL", "status": "completed"})
            # Off switch must also suppress an already-cached native Langfuse client.
            count = len(collector.spans)
            off = Observability(
                Settings(_env_file=None, observability_enabled=False), key="test"
            )
            runtime.observability = off
            assert (await runtime.run(request("DISABLED"))).content == PRIVATE
            await asyncio.to_thread(observation.client.flush)
            assert len(collector.spans) == count
            rows.append(
                {"scenario": "DISABLED", "status": "completed", "exported_spans": 0}
            )
            if runtime.harness.enabled:
                policy = runtime.harness
                before_requests, before_tools = len(received), len(governed_executions)
                runtime.harness = policy.model_copy(update={"max_model_attempts": 1})
                try:
                    frames = [
                        f async for f in event_stream(runtime, request("TOOL-BUDGET"))
                    ]
                    assert '"code": "budget_exceeded"' in "".join(frames)
                finally:
                    runtime.harness = policy
                await asyncio.to_thread(observation.client.flush)
                assert len(collector.spans) == count
                assert (
                    len(received) - before_requests
                    == len(governed_executions) - before_tools
                    == 1
                )
                rows.append(
                    {
                        "scenario": "DISABLED-TOOL-BUDGET",
                        "status": "failed",
                        "stop_reason": "budget_exceeded",
                        "exported_spans": 0,
                    }
                )
            exported = json.dumps(
                [
                    {
                        "name": s.name,
                        "attributes": dict(s.attributes),
                        "events": list(s.events),
                        "resource": dict(s.resource.attributes),
                        "scope": s.instrumentation_scope.name,
                        "status": s.status.description,
                    }
                    for s in collector.spans
                ]
            )
            assert all(
                secret not in exported
                for secret in (
                    PRIVATE,
                    "PRIVATE-API-KEY",
                    "user@example.test",
                    "reasoning-secret",
                    "local-user@example.test",
                    "controlled-key",
                    "sk-baseline",
                    "pk-baseline",
                    "private-tool-id",
                )
            )
            assert not trace.get_current_span().get_span_context().is_valid
            remote_result = None
            if publish:
                # Explicit opt-in only. Publish the already filtered fixture spans,
                # never rerun the Agent against a real model or query business data.
                actual = actual_settings
                remote = Observability(actual, key="controlled-anonymization-key")
                wire = None
                try:
                    if remote.client is None or not await asyncio.to_thread(
                        remote.client.auth_check
                    ):
                        raise RuntimeError("Langfuse authentication unavailable")
                    wire = otlp_exporter(actual)
                    result = await asyncio.to_thread(wire.export, collector.spans)
                    if result != SpanExportResult.SUCCESS:
                        raise RuntimeError("Langfuse controlled export failed")
                    normal = rows[0]
                    # Ingestion is asynchronous. Query only this synthetic trace.
                    observations = []
                    for _ in range(10):
                        response = await asyncio.to_thread(
                            remote.client.api.observations.get_many,
                            trace_id=normal["trace_id"],
                            fields="core,basic,io,metadata,usage",
                            limit=20,
                        )
                        observations = response.data
                        if len(observations) == 2:
                            break
                        await asyncio.sleep(1)
                    assert len(observations) == 2, (
                        "Controlled trace not yet visible in Langfuse"
                    )
                    assert {item.type for item in observations} == {
                        "AGENT",
                        "GENERATION",
                    }
                    assert all(
                        item.input is None and item.output is None
                        for item in observations
                    )
                    assert all(item.end_time is not None for item in observations)
                    remote_result = {
                        "authentication": "passed",
                        "otlp_export": "passed",
                        "query": "passed",
                        "trace_id": normal["trace_id"],
                        "observations": len(observations),
                        "payloads_absent": True,
                    }
                except Exception:  # noqa: BLE001 - Never print service errors or credentials.
                    raise RuntimeError(
                        "Langfuse controlled service verification failed; check configuration and connectivity"
                    ) from None
                finally:
                    if wire:
                        wire.shutdown()
                    await remote.aclose()
            return {
                "schema_version": 1,
                "recorded_at": datetime.now(UTC).isoformat(),
                "platform_version": "0.1.0",
                "kind": "controlled-local-fixture; not a real-model performance benchmark",
                "versions": {
                    p: importlib.metadata.version(p)
                    for p in (
                        "nanobot-ai",
                        "langfuse",
                        "opentelemetry-sdk",
                        "fastapi",
                        "openai",
                    )
                },
                "scenarios": rows,
                "exported_spans": len(collector.spans),
                "provider_requests": len(received),
                "privacy_assertions": "passed",
                "context_cleanup": "passed",
                "langfuse_service": remote_result,
                "harness_enabled": runtime.harness.enabled,
                "local_otlp_wire": collector.verify()
                if wire
                else {"status": "not_requested"},
                "source_sha256": hashlib.sha256(
                    b"".join(
                        path.read_bytes()
                        for path in sorted(
                            [
                                *(ROOT / "backend/app/observability").glob("*.py"),
                                *(ROOT / "backend/app/runtime").glob("*.py"),
                                *(ROOT / "backend/app/harness").glob("*.py"),
                                ROOT / "backend/app/runtime/adapters/nanobot.py",
                                ROOT / "backend/app/main.py",
                                ROOT / "backend/app/settings.py",
                                ROOT / "backend/app/services/chat.py",
                                ROOT / "scripts/observability_baseline.py",
                            ]
                        )
                    )
                ).hexdigest(),
                "nanobot_snapshot_sha256": json.loads(
                    (ROOT / "docs/upstream-versions.json").read_text()
                )["nanobot"]["sha256"],
            }
    finally:
        configured.build_bot = original_build
        if observation:
            await observation.aclose()
        if wire:
            await asyncio.to_thread(collector.close_wire)
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        listener.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--harness",
        action="store_true",
        help="Exercise the governed runtime and business MCP/Skill trace",
    )
    parser.add_argument(
        "--wire",
        action="store_true",
        help="Verify actual sanitized OTLP HTTP bytes against a local receiver",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish only sanitized fixture spans to configured Langfuse; verify ingestion",
    )
    args = parser.parse_args()
    report = asyncio.run(
        baseline(publish=args.publish, harness=args.harness, wire=args.wire)
    )
    encoded = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
    print(encoded)
