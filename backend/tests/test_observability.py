"""Privacy/export boundary tests and isolated real-SDK execution baseline."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.observability.privacy import SafeExporter, alias, mask, sanitize_span
from app.observability.service import Observability, RunTrace
from app.runtime.types import RunRequest
from app.settings import Settings
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, Status, StatusCode, TraceFlags


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for key in (
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_TRACING_ENABLED",
        "LANGFUSE_MEDIA_UPLOAD_ENABLED",
    ):
        monkeypatch.setenv(key, os.environ.get(key, ""))


def test_final_export_is_allowlisted_including_events_resources_and_error_text():
    private = "secret user@example.test reasoning tool-result"
    run, session = str(uuid4()), str(uuid4())
    source = ReadableSpan(
        name=private,
        context=SpanContext(1, 2, False, TraceFlags(1)),
        resource=Resource({"api_key": private}),
        events=[private],
        links=[private],
        status=Status(StatusCode.ERROR, private),
        start_time=1,
        end_time=2,
        attributes={
            "langfuse.observation.type": "generation",
            "user.id": alias("key", private),
            "session.id": session,
            "langfuse.trace.metadata.run_id": run,
            "langfuse.trace.metadata.agent_id": private,
            "langfuse.trace.metadata.surprise": private,
            "langfuse.trace.metadata.nested.run_id": run,
            "langfuse.observation.metadata.nested.duration_ms": 10,
            "http.authorization": private,
            "langfuse.observation.input": private,
            "langfuse.observation.output": private,
            "langfuse.observation.model.parameters": private,
            "langfuse.observation.model.name": private,
            "langfuse.observation.status_message": private,
            "langfuse.observation.level": "ERROR",
            "langfuse.observation.usage_details": json.dumps(
                {"input": 10, "output": 3, "private": private, "total": -1}
            ),
            "langfuse.observation.metadata.duration_ms": 12,
            "langfuse.observation.metadata.status": "failed",
            "langfuse.observation.metadata.private": private,
        },
    )
    safe = sanitize_span(source, "key")
    assert (
        private not in str(safe.attributes) + str(safe.resource.attributes) + safe.name
    )
    assert not safe.events and not safe.links and safe.status.description is None
    assert (
        safe.context == source.context and safe.start_time == 1 and safe.end_time == 2
    )
    assert safe.attributes["langfuse.trace.metadata.run_id"] == run
    assert safe.attributes["session.id"] == session
    assert "langfuse.trace.metadata.nested.run_id" not in safe.attributes
    assert "langfuse.observation.metadata.nested.duration_ms" not in safe.attributes
    assert json.loads(safe.attributes["langfuse.observation.usage_details"]) == {
        "input": 10,
        "output": 3,
    }
    assert safe.attributes["langfuse.observation.model.name"].startswith("model_")
    assert safe.attributes["langfuse.observation.metadata.status"] == "failed"
    assert "secret" in source.name  # No mutation of SDK-owned objects.


@pytest.mark.parametrize(
    "data",
    [
        "private",
        ["private"],
        {"prompt": "private"},
        {"duration_ms": "private"},
        {"status": []},
        {"input_tokens": True},
    ],
)
def test_early_mask_rejects_payloads_and_invalid_metrics(data):
    assert mask(data=data) is None


def test_early_mask_keeps_only_numeric_status_metadata():
    assert mask(
        data={"duration_ms": 10, "status": "cancelled", "api_key": "private"}
    ) == {"duration_ms": 10, "status": "cancelled"}
    assert alias("one", "user") == alias("one", "user") != alias("two", "user")


def test_exporter_and_shutdown_fail_open_without_logging_secret(caplog):
    class Broken:
        def export(self, spans):
            raise RuntimeError("private-key")

        def shutdown(self):
            raise RuntimeError("private-key")

        def force_flush(self, timeout):
            raise RuntimeError("private-key")

    exporter = SafeExporter(Broken(), "key")
    assert exporter.export([]) == SpanExportResult.FAILURE
    assert exporter.force_flush() is False
    exporter.shutdown()
    assert "private-key" not in caplog.text


def test_disabled_and_missing_configuration_do_not_initialize_langfuse(
    monkeypatch, caplog
):
    import langfuse

    def forbidden(**kwargs):
        raise AssertionError("Client must not be initialized")

    monkeypatch.setattr(langfuse, "Langfuse", forbidden)
    for enabled in (False, True):
        service = Observability(
            Settings(
                _env_file=None,
                observability_enabled=enabled,
                langfuse_public_key="",
                langfuse_secret_key="",
            ),
            key="key",
        )
        assert service.client is None
        run = service.start(RunRequest("private", "session", user_id="private-user"))
        with run.activate():
            assert run.trace_id is None
        run.finish("completed")
        asyncio.run(service.aclose())
    assert os.environ["LANGFUSE_TRACING_ENABLED"] == "false"
    assert os.environ["LANGFUSE_MEDIA_UPLOAD_ENABLED"] == "false"
    assert "private" not in caplog.text


def test_initialization_and_span_failures_are_isolated(monkeypatch, caplog):
    import langfuse

    def broken(**kwargs):
        raise RuntimeError("private-init-key")

    monkeypatch.setattr(langfuse, "Langfuse", broken)
    service = Observability(
        Settings(
            _env_file=None,
            observability_enabled=True,
            langfuse_public_key="pk-test",
            langfuse_secret_key="private-init-key",
        ),
        key="key",
    )
    assert service.client is None and os.environ["LANGFUSE_TRACING_ENABLED"] == "false"
    service.client = SimpleNamespace(start_observation=broken)
    trace = service.start(RunRequest("private", "session"))
    assert trace.trace_id is None
    trace.finish("failed")
    assert "private-init-key" not in caplog.text


def test_tool_error_and_unfinished_tools_end_once():
    ended = []
    trace = RunTrace(
        Observability(Settings(_env_file=None, observability_enabled=False), key="key"),
        RunRequest("private", "session"),
    )
    trace.child = lambda kind: SimpleNamespace(
        update=lambda **kwargs: ended.append(kwargs), end=lambda: None
    )
    trace.tool_start("one")
    trace.tool_start("one")
    trace.tool_end("one", "failed")
    trace.tool_start("two")
    trace.finish("cancelled")
    trace.finish("cancelled")
    assert [item["metadata"]["status"] for item in ended] == ["failed", "cancelled"]
    assert not trace.tools


def test_real_sdk_observability_baseline_in_isolated_process(tmp_path):
    # Nanobot caches its OpenAI client class process-wide. Test the real startup
    # order in a fresh process, without altering other test fixtures/providers.
    root = Path(__file__).resolve().parents[2]
    output = tmp_path / "baseline.json"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/observability_baseline.py"),
            "--output",
            str(output),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PRIVATE-API-KEY" not in result.stdout + result.stderr
    report = json.loads(output.read_text())
    assert (
        report["privacy_assertions"] == "passed"
        and report["context_cleanup"] == "passed"
    )
    assert {item["scenario"] for item in report["scenarios"]} >= {
        "NORMAL",
        "SSE",
        "TOOL",
        "TOOL-DENIED",
        "ANTHROPIC",
        "ANTHROPIC-SSE",
        "FAIL",
        "DISCONNECT",
        "EXPORT-FAIL",
        "DISABLED",
    }


def test_metric_mask_normalizes_native_openai_usage_and_invalid_json():
    for usage, expected in (
        (
            {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            {"input": 10, "output": 3, "total": 13},
        ),
        ({"input_tokens": 5, "output_tokens": 1}, {"input": 5, "output": 1}),
        ({"input": True, "output": -1, "total": "private"}, {}),
    ):
        source = ReadableSpan(
            "generation",
            attributes={"langfuse.observation.usage_details": json.dumps(usage)},
        )
        assert (
            json.loads(
                sanitize_span(source, "key").attributes[
                    "langfuse.observation.usage_details"
                ]
            )
            == expected
        )
    source = ReadableSpan(
        "generation", attributes={"langfuse.observation.usage_details": "private"}
    )
    assert (
        "langfuse.observation.usage_details"
        not in sanitize_span(source, "key").attributes
    )


def test_update_failure_still_ends_existing_span():
    ended = []

    def broken(**kwargs):
        raise RuntimeError("private")

    RunTrace.end_span(
        SimpleNamespace(update=broken, end=lambda: ended.append(True)), "failed"
    )
    assert ended == [True]


def test_native_compaction_recorder_is_fixed_bounded_and_fails_open(caplog):
    from app.observability.hooks import context_recorder
    from nanobot.events import ContextCompactionEvent

    private = "PRIVATE-CONTEXT-ID-AND-ERROR"
    trace = RunTrace(
        Observability(
            Settings(_env_file=None, observability_enabled=False), key="test"
        ),
        RunRequest("controlled", "session"),
    )
    failures = []
    controller = SimpleNamespace(record_observer_failure=lambda: failures.append(True))
    recorder = context_recorder(trace, controller)
    for phase in ("started", "succeeded", "failed", "cancelled", private):
        recorder(SimpleNamespace(event=ContextCompactionEvent(private, phase)))
    assert len(trace.compactions) == 4 and private not in str(trace.compactions)
    trace.finish("completed")
    recorder(SimpleNamespace(event=ContextCompactionEvent(private, "started")))
    assert trace.compactions["context_compactions_started"] == 1

    def broken(_phase):
        raise RuntimeError(private)

    recorder = context_recorder(SimpleNamespace(context_compaction=broken), controller)
    recorder(SimpleNamespace(event=ContextCompactionEvent(private, "started")))
    assert failures == [True] and private not in caplog.text


def test_mcp_status_uses_fixed_counts_and_cannot_change_after_trace_finish():
    trace = RunTrace(
        Observability(
            Settings(_env_file=None, observability_enabled=False), key="test"
        ),
        RunRequest("controlled", "session"),
    )
    trace.mcp_status(2, 1, 1)
    expected = {"mcp_configured": 2, "mcp_connected": 1, "mcp_failed": 1}
    assert trace.mcp == expected
    for values in ((True, 1, 0), (1, 2, -1), (1, 0, 0), (9, 9, 0), ("private", 0, 0)):
        trace.mcp_status(*values)
        assert trace.mcp == expected
    trace.finish("completed")
    trace.mcp_status(0, 0, 0)
    assert trace.mcp == expected


def test_optional_dependency_failure_does_not_break_startup(monkeypatch):
    import builtins

    original = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "langfuse":
            raise ImportError("not installed")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    service = Observability(
        Settings(
            _env_file=None,
            observability_enabled=True,
            langfuse_public_key="pk-test",
            langfuse_secret_key="sk-test",
        ),
        key="key",
    )
    assert service.client is None
    service.start(RunRequest("hello", str(uuid4()))).finish("completed")


def test_sanitized_spans_are_valid_otlp_without_private_wire_payload():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        Compression,
        OTLPSpanExporter,
    )
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    delegate = OTLPSpanExporter(
        endpoint=f"http://127.0.0.1:{server.server_port}/api/public/otel/v1/traces",
        timeout=1,
        compression=Compression.NoCompression,
    )
    exporter = SafeExporter(delegate, "key")
    try:
        source = ReadableSpan(
            "private",
            context=SpanContext(1, 2, False, TraceFlags(1)),
            resource=Resource({"private": "private"}),
            attributes={
                "langfuse.observation.type": "generation",
                "langfuse.observation.input": "private",
                "langfuse.observation.output": "private",
                "langfuse.observation.usage_details": '{"input":10,"output":3}',
                "langfuse.observation.metadata.tool_blocked_loop": 3,
                "langfuse.observation.metadata.tool_blocked_policy": -1,
                "langfuse.observation.metadata.tool_blocked_input": True,
                "langfuse.observation.metadata.tool_blocked_secret": "private",
                "langfuse.observation.metadata.context_compactions_started": 1,
                "langfuse.observation.metadata.context_compactions_succeeded": 1,
                "langfuse.observation.metadata.context_compactions_failed": -1,
                "langfuse.observation.metadata.context_compactions_secret": "private",
                "langfuse.observation.metadata.mcp_configured": 2,
                "langfuse.observation.metadata.mcp_connected": 1,
                "langfuse.observation.metadata.mcp_failed": -1,
                "langfuse.observation.metadata.mcp_secret": "private",
                "langfuse.observation.metadata.model_attempts": 2,
                "langfuse.observation.metadata.stop_reason": "loop_detected",
                "langfuse.observation.metadata.scope_id": "d9093db6-98c9-43c8-99e3-20ed760509cf",
                "langfuse.observation.metadata.tool_call_id": "private",
                "langfuse.observation.metadata.native_stop_reason": "private",
                "langfuse.observation.metadata.loop_warnings": True,
            },
            start_time=1,
            end_time=2,
        )
        assert exporter.export([source]) == SpanExportResult.SUCCESS
        assert len(received) == 1 and b"private" not in received[0]
        decoded = ExportTraceServiceRequest.FromString(received[0])
        span = decoded.resource_spans[0].scope_spans[0].spans[0]
        assert span.name == "agentcore.generation" and span.trace_id == (1).to_bytes(16)
        assert {attr.key for attr in span.attributes} == {
            "langfuse.observation.type",
            "langfuse.observation.usage_details",
            "langfuse.observation.metadata.tool_blocked_loop",
            "langfuse.observation.metadata.context_compactions_started",
            "langfuse.observation.metadata.context_compactions_succeeded",
            "langfuse.observation.metadata.mcp_configured",
            "langfuse.observation.metadata.mcp_connected",
            "langfuse.observation.metadata.model_attempts",
            "langfuse.observation.metadata.stop_reason",
            "langfuse.observation.metadata.scope_id",
        }
        assert (
            next(
                attr.value.int_value
                for attr in span.attributes
                if attr.key == "langfuse.observation.metadata.tool_blocked_loop"
            )
            == 3
        )
    finally:
        exporter.shutdown()
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
