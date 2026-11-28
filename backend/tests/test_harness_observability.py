"""Harness summaries and actual SDK/Langfuse/OTLP linkage without remote services."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from app.harness import HarnessConfig, RunContext, RunController
from app.observability.privacy import mask, task_generation
from app.observability.service import Observability, RunTrace
from app.runtime.types import RunRequest
from app.settings import Settings

PRIVATE = "PRIVATE-UNTRUSTED-REASON-AND-ID"


class Span:
    def __init__(self):
        self.metadata, self.ends = {}, 0

    def update(self, *, metadata, **kwargs):
        self.metadata.update(metadata)

    def end(self):
        self.ends += 1


def test_summary_uses_final_controller_facts_and_separates_timing_and_usage():
    request = RunRequest("controlled", str(uuid4()))
    at = [0.0]
    run = RunController(
        RunContext.from_request(request, HarnessConfig(enabled=True)),
        clock=lambda: at[0],
    )
    trace = RunTrace(
        Observability(
            Settings(_env_file=None, observability_enabled=False), key="test"
        ),
        request,
    )
    root, tool = Span(), Span()
    trace.span = root
    trace.child = lambda kind: tool
    run.queue()
    at[0] = 1.0
    run.start()
    trace.harness_summary(run.snapshot())
    assert not trace.harness
    public_id = str(uuid4())
    with run.activate():
        trace.tool_start(public_id, public_id)
        trace.tool_end(public_id)
    assert tool.metadata["tool_call_id"] == public_id
    assert tool.metadata["scope_id"] == run.context.scope_id
    model, _ = run.budget.reserve("model")
    run.budget.settle(model, reported=13, estimated=0)
    call, _ = run.budget.reserve("tool")
    run.budget.settle(call)
    run.record_mcp_status(1, 1, 0)
    trace.context_compaction("started")
    trace.context_compaction("succeeded")
    run.record_result("stop")
    at[0] = 3.0
    run.begin_cleanup()
    at[0] = 3.5
    run.finish()
    trace.harness_summary(run.snapshot(), progress_dropped=2)
    trace.finish(
        "completed", {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}
    )
    assert root.metadata["queue_ms"] == 1000
    assert root.metadata["execution_ms"] == 2000
    assert root.metadata["cleanup_ms"] == 500
    assert root.metadata["model_attempts"] == root.metadata["tool_calls"] == 1
    assert root.metadata["budget_reported_tokens"] == 13
    assert (
        root.metadata["budget_estimated_tokens"]
        == root.metadata["budget_active_reservations"]
        == 0
    )
    assert (
        root.metadata["stop_reason"] == "completed"
        and root.metadata["native_stop_reason"] == "stop"
    )
    assert (
        root.metadata["context_compactions_succeeded"]
        == root.metadata["mcp_connected"]
        == 1
    )
    assert root.metadata["progress_dropped_events"] == 2
    assert root.ends == tool.ends == 1 and not trace.tools
    trace.tool_start(str(uuid4()))
    trace.generation(SimpleNamespace(model=PRIVATE))
    trace.harness_summary(run.snapshot(), progress_dropped=999)
    trace.finish("failed")
    assert root.ends == tool.ends == 1 and not trace.tools
    assert root.metadata["progress_dropped_events"] == 2


def test_new_export_fields_are_fixed_enums_uuids_and_nonnegative_integers():
    public = str(uuid4())
    assert mask(
        data={
            "stop_reason": "loop_detected",
            "native_stop_reason": "max_iterations",
            "scope_id": public,
            "parent_scope_id": public,
            "tool_call_id": public,
            "tool_execution_id": public,
            "model_attempts": 2,
            "queue_ms": 3,
        }
    ) == {
        "stop_reason": "loop_detected",
        "native_stop_reason": "max_iterations",
        "scope_id": public,
        "parent_scope_id": public,
        "tool_call_id": public,
        "tool_execution_id": public,
        "model_attempts": 2,
        "queue_ms": 3,
    }
    assert (
        mask(
            data={
                "stop_reason": PRIVATE,
                "native_stop_reason": PRIVATE,
                "scope_id": PRIVATE,
                "tool_call_id": PRIVATE,
                "tool_execution_id": PRIVATE,
                "model_attempts": True,
                "queue_ms": -1,
                "decision_code": PRIVATE,
            }
        )
        is None
    )


def test_task_generation_export_accepts_only_bounded_canonical_values():
    assert task_generation(1) == task_generation("1") == "1"
    assert task_generation(2**32 - 1) == "4294967295"
    for value in (0, -1, True, 2**32, "01", "4294967296", PRIVATE):
        assert task_generation(value) is None


def test_legacy_provider_uuid_is_not_exported_as_a_public_tool_identifier():
    request = RunRequest("controlled", "session")
    trace = RunTrace(
        Observability(
            Settings(_env_file=None, observability_enabled=False), key="test"
        ),
        request,
    )
    span = Span()
    trace.child = lambda kind: span
    provider_id = str(uuid4())
    trace.tool_start(provider_id)
    trace.tool_end(provider_id)
    assert "tool_call_id" not in span.metadata


def test_real_harness_sdk_generations_tools_and_sanitized_otlp_wire(tmp_path):
    root = Path(__file__).resolve().parents[2]
    output = tmp_path / "wire.json"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/observability_baseline.py"),
            "--harness",
            "--wire",
            "--output",
            str(output),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PRIVATE-API-KEY" not in result.stdout + result.stderr
    report = json.loads(output.read_text())
    assert report["local_otlp_wire"]["status"] == "passed" and report["harness_enabled"]
    rows = {row["scenario"]: row for row in report["scenarios"]}
    assert rows["MCP-RESEARCH $business-research"]["generations"] == 3
    assert rows["MCP-RESEARCH $business-research"]["tools"] == 2
    assert rows["MCP-RESEARCH $business-research"]["budget_reported_tokens"] == 39
    assert rows["TOOL-BUDGET"]["generations"] == rows["TOOL-BUDGET"]["tools"] == 1
    assert rows["LOOP-TOOL"]["stop_reason"] == "loop_detected"
    assert rows["QUEUE-TIMEOUT"]["generations"] == 0
    assert rows["DISABLED"]["exported_spans"] == 0
    assert rows["DISABLED-TOOL-BUDGET"]["stop_reason"] == "budget_exceeded"
    assert rows["DISABLED-TOOL-BUDGET"]["exported_spans"] == 0
    assert report["privacy_assertions"] == report["context_cleanup"] == "passed"
