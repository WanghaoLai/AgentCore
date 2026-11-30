# ruff: noqa: BLE001, S110
# Telemetry must fail open; exception text can contain credentials and is never logged.
"""Final export boundary: never export model/tool payloads or exception text."""

import hashlib
import hmac
import json
import logging
import re
from uuid import UUID

from app.harness.controller import StopReason

TOOL_BLOCK_REASONS = frozenset({"policy", "loop", "input", "budget", "state"})
COMPACTION_PHASES = frozenset({"started", "succeeded", "failed", "cancelled"})
NUMBERS = (
    {
        "duration_ms",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "mcp_configured",
        "mcp_connected",
        "mcp_failed",
        "harness_enabled",
        "model_attempts",
        "tool_calls",
        "budget_reported_tokens",
        "budget_estimated_tokens",
        "budget_reserved_tokens",
        "budget_unknown_usage_calls",
        "budget_active_reservations",
        "queue_ms",
        "execution_ms",
        "cleanup_ms",
        "loop_warnings",
        "loop_denials",
        "loop_hard_stops",
        "loop_rejected_inputs",
        "loop_unknown_outcomes",
        "observer_failures",
        "progress_dropped_events",
        "cleanup_failed",
    }
    | {"tool_blocked_" + reason for reason in TOOL_BLOCK_REASONS}
    | {"context_compactions_" + phase for phase in COMPACTION_PHASES}
)
STATUSES = {"completed", "failed", "cancelled"}
ENUMS = {
    "status": STATUSES,
    "stop_reason": {r.value for r in StopReason},
    "native_stop_reason": {
        "stop",
        "length",
        "tool_calls",
        "max_iterations",
        "end_turn",
    },
}
IDENTIFIERS = {"scope_id", "parent_scope_id", "tool_call_id", "tool_execution_id"}


def task_generation(value):
    if type(value) is int and 1 <= value <= 2**32 - 1:
        return str(value)
    if (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,9}", value)
        and int(value) <= 2**32 - 1
    ):
        return value
    return None


def safe_metadata(name, value):
    if name in NUMBERS and type(value) is int and value >= 0:
        return value
    if name in ENUMS and isinstance(value, str) and value in ENUMS[name]:
        return value
    if name in IDENTIFIERS:
        return identifier(value)
    return None


def alias(key: str, value: str) -> str:
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()


def identifier(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def mask(*, data, **_kwargs):
    # Model input/output is dropped again at export, regardless of its shape.
    # Only status and numeric metadata can survive this early SDK mask.
    if not isinstance(data, dict):
        return None
    return {
        k: clean for k, v in data.items() if (clean := safe_metadata(k, v)) is not None
    } or None


def sanitize_span(span, key):
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import Status

    source = span.attributes or {}
    kind = source.get("langfuse.observation.type", "span")
    kind = kind if kind in {"agent", "tool", "generation", "span"} else "span"
    attrs = {"langfuse.observation.type": kind}
    user = source.get("user.id")
    if isinstance(user, str) and re.fullmatch(r"[a-f0-9]{64}", user):
        attrs["user.id"] = user
    if session := identifier(source.get("session.id")):
        attrs["session.id"] = session
    for name, value in source.items():
        suffix = name.rsplit(".", 1)[-1]
        if name in {
            "langfuse.trace.metadata.run_id",
            "langfuse.trace.metadata.agent_id",
            "langfuse.trace.metadata.tenant_id",
            "langfuse.trace.metadata.task_id",
            "langfuse.trace.metadata.task_run_id",
            "langfuse.trace.metadata.step_execution_id",
        } and (clean := identifier(value)):
            attrs[name] = clean
        if (
            name == "langfuse.trace.metadata.task_generation"
            and (clean := task_generation(value))
            and identifier(source.get("langfuse.trace.metadata.task_id"))
        ):
            attrs[name] = clean
        if (
            name == "langfuse.observation.metadata." + suffix
            and (clean := safe_metadata(suffix, value)) is not None
        ):
            attrs[name] = clean
    usage = source.get("langfuse.observation.usage_details")
    if usage:
        try:
            counts = json.loads(usage)
            counts = {
                target: value
                for target, names in {
                    "input": ("input", "input_tokens", "prompt_tokens"),
                    "output": ("output", "output_tokens", "completion_tokens"),
                    "total": ("total", "total_tokens"),
                }.items()
                if (
                    value := next(
                        (counts[name] for name in names if name in counts), None
                    )
                )
                is not None
                and type(value) is int
                and value >= 0
            }
            attrs["langfuse.observation.usage_details"] = json.dumps(counts)
        except (ValueError, TypeError, AttributeError):
            pass
    if model := source.get("langfuse.observation.model.name"):
        attrs["langfuse.observation.model.name"] = (
            "model_" + alias(key, str(model))[:16]
        )
    if source.get("langfuse.observation.level") == "ERROR":
        attrs["langfuse.observation.level"] = "ERROR"
        attrs["langfuse.observation.status_message"] = "execution_failed"
    # Drop events (including exception stack/message), links, model parameters,
    # HTTP headers, input/output, SDK resource data and arbitrary observation names.
    return ReadableSpan(
        name="agentcore." + kind,
        context=span.context,
        parent=span.parent,
        resource=Resource({"service.name": "agentcore", "service.version": "0.1.0"}),
        attributes=attrs,
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=InstrumentationScope("agentcore", version="0.1.0"),
    )


class SafeExporter:
    def __init__(self, delegate, key):
        self.delegate, self.key = delegate, key
        self._warned = False

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult

        try:
            result = self.delegate.export(
                [sanitize_span(span, self.key) for span in spans]
            )
        except Exception:
            result = SpanExportResult.FAILURE
        if result == SpanExportResult.FAILURE and not self._warned:
            logging.getLogger(__name__).warning(
                "Observability export failed; execution continues"
            )
            self._warned = True
        elif result == SpanExportResult.SUCCESS:
            self._warned = False
        return result

    def shutdown(self):
        try:
            self.delegate.shutdown()
        except Exception:
            pass

    def force_flush(self, timeout_millis=30000):
        try:
            return self.delegate.force_flush(timeout_millis)
        except Exception:
            return False
