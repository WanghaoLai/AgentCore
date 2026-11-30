# ruff: noqa: BLE001, S110
# Telemetry must fail open; exception text can contain credentials and is never logged.
"""Reuse nanobot's native generations; own only run/tool lifecycle and privacy."""

import asyncio
import base64
import logging
import os
import threading
from contextlib import ExitStack, contextmanager, suppress
from time import perf_counter

from app.observability.privacy import (
    COMPACTION_PHASES,
    TOOL_BLOCK_REASONS,
    SafeExporter,
    alias,
    identifier,
    mask,
    task_generation,
)
from app.runtime.privacy import public_usage

logger = logging.getLogger(__name__)


def otlp_exporter(settings):
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    auth = base64.b64encode(
        f"{settings.langfuse_public_key}:{settings.langfuse_secret_key.get_secret_value()}".encode()
    ).decode()
    return OTLPSpanExporter(
        endpoint=settings.langfuse_base_url.rstrip("/") + "/api/public/otel/v1/traces",
        headers={"Authorization": "Basic " + auth},
        timeout=2,
    )


class Observability:
    def __init__(self, settings, *, key, exporter=None):
        self.client = None
        self.provider = None
        self.key = key
        self.active = set()
        self.pending = {}
        self._span_lock = threading.RLock()
        # Native integrations/exporters can log unsanitized provider exceptions.
        # Keep fixed AgentCore diagnostics; suppress those SDK loggers.
        for name in (
            "langfuse",
            "opentelemetry.exporter.otlp.proto.http.trace_exporter",
        ):
            logging.getLogger(name).disabled = True
        # These are process-wide SDK controls. Configure once, before any provider
        # client is built. Restart to enable/disable. Never upload native media.
        os.environ["LANGFUSE_MEDIA_UPLOAD_ENABLED"] = "false"
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
        if not settings.observability_enabled:
            return
        if not (
            settings.langfuse_public_key
            and settings.langfuse_secret_key.get_secret_value()
        ):
            logger.warning("Observability disabled: missing configuration")
            return
        try:
            from langfuse import Langfuse
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import SpanProcessor, TracerProvider

            owner = self

            class OpenSpans(SpanProcessor):
                def on_start(self, span, parent_context=None):
                    trace_id = span.context.trace_id
                    with owner._span_lock:
                        if trace_id in owner.active:
                            owner.pending.setdefault(trace_id, {})[
                                span.context.span_id
                            ] = span

                def on_end(self, span):
                    with owner._span_lock:
                        pending = owner.pending.get(span.context.trace_id, {})
                        pending.pop(span.context.span_id, None)

            secret = settings.langfuse_secret_key.get_secret_value()
            delegate = exporter if exporter is not None else otlp_exporter(settings)
            self.provider = TracerProvider(
                resource=Resource({"service.name": "agentcore"})
            )
            self.provider.add_span_processor(OpenSpans())
            os.environ["LANGFUSE_TRACING_ENABLED"] = "true"
            self.client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=secret,
                base_url=settings.langfuse_base_url,
                timeout=2,
                tracer_provider=self.provider,
                span_exporter=SafeExporter(delegate, key),
                mask=mask,
                should_export_span=lambda span: span.context.trace_id in self.active,
                flush_at=64,
                flush_interval=1,
            )
            # Native nanobot activates its existing OpenAI integration using this
            # variable. The initialized singleton above supplies masking/exporter.
            os.environ["LANGFUSE_SECRET_KEY"] = secret
        except Exception:
            os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
            self.client = None
            if self.provider is not None:
                try:
                    self.provider.shutdown()
                except Exception:
                    pass
            logger.warning("Observability disabled: initialization failed")

    def start(self, request):
        return RunTrace(self, request)

    async def aclose(self):
        if self.client is None:
            return
        # No per-request flush/network. Bound shutdown; exporter itself has a 2s timeout.
        try:
            await asyncio.wait_for(asyncio.to_thread(self.client.shutdown), timeout=3)
        except Exception:
            logger.warning("Observability shutdown incomplete")


class RunTrace:
    def __init__(self, service, request):
        self.service, self.request = service, request
        self.span = None
        self.tools = {}
        self.tool_blocks = {}
        self.compactions = {}
        self.mcp = {}
        self.harness = {}
        self.started = perf_counter()
        self.finished = False
        self.trace_id = None
        self.metadata = {
            k: v
            for k, v in {
                "run_id": identifier(request.run_id),
                "agent_id": identifier(request.config.agent_id)
                if request.config
                else None,
                "tenant_id": identifier(request.config.tenant_id)
                if request.config
                else None,
            }.items()
            if v is not None
        }
        if task_id := identifier(request.task_id):
            self.metadata["task_id"] = task_id
            if generation := task_generation(request.task_generation):
                self.metadata["task_generation"] = generation
            if task_run_id := identifier(request.task_run_id):
                self.metadata["task_run_id"] = task_run_id
            if step_execution_id := identifier(request.step_execution_id):
                self.metadata["step_execution_id"] = step_execution_id
        self.user_id = alias(service.key, request.user_id) if request.user_id else None
        if service.client is not None:
            try:
                from langfuse import propagate_attributes

                with propagate_attributes(
                    user_id=self.user_id,
                    session_id=identifier(request.session_id),
                    metadata=self.metadata,
                ):
                    self.span = service.client.start_observation(
                        name="agentcore.run", as_type="agent"
                    )
                self.trace_id = self.span.trace_id
                service.active.add(int(self.trace_id, 16))
            except Exception:
                logger.warning("Observability run initialization failed")

    @contextmanager
    def activate(self):
        # Enter and exit in the same task. In SSE this encloses run_streamed()
        # creation only: nanobot's create_task copies this context. No token lives
        # across an async generator yield or anext() task boundary.
        stack = ExitStack()
        if self.span is not None:
            try:
                from langfuse import propagate_attributes
                from opentelemetry.trace import (
                    NonRecordingSpan,
                    SpanContext,
                    TraceFlags,
                    use_span,
                )

                parent = NonRecordingSpan(
                    SpanContext(
                        int(self.trace_id, 16),
                        int(self.span.id, 16),
                        False,
                        TraceFlags(1),
                    )
                )
                stack.enter_context(
                    use_span(
                        parent,
                        end_on_exit=False,
                        record_exception=False,
                        set_status_on_exception=False,
                    )
                )
                stack.enter_context(
                    propagate_attributes(
                        user_id=self.user_id,
                        session_id=identifier(self.request.session_id),
                        metadata=self.metadata,
                    )
                )
            except Exception:
                with suppress(Exception):
                    stack.close()
                stack = ExitStack()
        try:
            yield
        finally:
            with suppress(Exception):
                stack.close()

    def child(self, kind):
        if self.span is None or self.finished:
            return None
        try:
            with self.activate():
                return self.service.client.start_observation(
                    name="agentcore." + kind, as_type=kind
                )
        except Exception:
            return None

    def tool_start(self, call_id, public_call_id=None, execution_id=None):
        if self.finished:
            return
        if call_id not in self.tools:
            span = self.child("tool")
            self.tools[call_id] = span
            if span is not None:
                from app.harness.controller import current_run_context

                context = current_run_context()
                metadata = {
                    "tool_call_id": identifier(public_call_id),
                    "tool_execution_id": identifier(execution_id),
                }
                if context:
                    metadata.update(
                        scope_id=identifier(context.scope_id),
                        parent_scope_id=identifier(context.parent_scope_id),
                    )
                metadata = {k: v for k, v in metadata.items() if v is not None}
                if metadata:
                    span.update(metadata=metadata)

    def tool_end(self, call_id, status="completed"):
        self.end_span(self.tools.pop(call_id, None), status)

    def tool_blocked(self, reason):
        if reason not in TOOL_BLOCK_REASONS or self.finished:
            return
        name = "tool_blocked_" + reason
        self.tool_blocks[name] = self.tool_blocks.get(name, 0) + 1

    def context_compaction(self, phase):
        if phase not in COMPACTION_PHASES or self.finished:
            return
        name = "context_compactions_" + phase
        self.compactions[name] = self.compactions.get(name, 0) + 1

    def mcp_status(self, configured, connected, failed):
        if self.finished:
            return
        if (
            all(type(n) is int and 0 <= n <= 8 for n in (configured, connected, failed))
            and connected + failed == configured
        ):
            self.mcp = {
                "mcp_configured": configured,
                "mcp_connected": connected,
                "mcp_failed": failed,
            }

    @staticmethod
    def end_span(span, status, usage=None, duration_ms=None, *, metadata=None):
        if span is None:
            return
        try:
            metadata = {
                **(metadata or {}),
                "status": status,
                **(public_usage(usage) or {}),
            }
            if duration_ms is not None:
                metadata["duration_ms"] = duration_ms
            span.update(
                metadata=metadata,
                level="ERROR" if status == "failed" else "DEFAULT",
                status_message="execution_failed" if status == "failed" else None,
            )
        except Exception:
            pass
        finally:
            with suppress(Exception):
                span.end()

    def harness_summary(self, snapshot, *, progress_dropped=0):
        """Final controller facts are metadata, never another billable generation."""
        if self.finished or snapshot.outcome is None or self.harness:
            return

        def elapsed(begin, finish):
            return (
                max(0, int((finish - begin) * 1000))
                if begin is not None and finish is not None
                else 0
            )

        self.harness = {
            "harness_enabled": 1,
            "scope_id": snapshot.context.scope_id,
            "parent_scope_id": snapshot.context.parent_scope_id,
            "stop_reason": snapshot.outcome.reason.value,
            "native_stop_reason": snapshot.outcome.native_stop_reason,
            "queue_ms": elapsed(
                snapshot.queued_at,
                snapshot.started_at
                if snapshot.started_at is not None
                else snapshot.stopping_at,
            ),
            "execution_ms": elapsed(snapshot.started_at, snapshot.stopping_at),
            "cleanup_ms": elapsed(snapshot.stopping_at, snapshot.finished_at),
            "model_attempts": snapshot.budget.model_attempts,
            "tool_calls": snapshot.budget.tool_calls,
            "budget_reported_tokens": snapshot.budget.reported_tokens,
            "budget_estimated_tokens": snapshot.budget.estimated_tokens,
            "budget_reserved_tokens": snapshot.budget.reserved_tokens,
            "budget_unknown_usage_calls": snapshot.budget.unknown_usage_calls,
            "budget_active_reservations": snapshot.budget.active_reservations,
            "loop_warnings": snapshot.loops.warnings,
            "loop_denials": snapshot.loops.denials,
            "loop_hard_stops": snapshot.loops.hard_stops,
            "loop_rejected_inputs": snapshot.loops.rejected_inputs,
            "loop_unknown_outcomes": snapshot.loops.unknown_outcomes,
            "observer_failures": snapshot.lifecycle.observer_failures,
            "progress_dropped_events": progress_dropped,
            "cleanup_failed": int(snapshot.cleanup_failed),
            "mcp_configured": snapshot.mcp.configured,
            "mcp_connected": snapshot.mcp.connected,
            "mcp_failed": snapshot.mcp.failed,
        }

    def generation(self, record):
        if self.span is None or self.finished:
            return
        try:
            import json

            with self.activate():
                span = self.service.provider.get_tracer("agentcore").start_span(
                    "agentcore.generation",
                    start_time=record.started_at_ms * 1_000_000,
                    attributes={
                        "langfuse.observation.type": "generation",
                        "langfuse.observation.model.name": record.model,
                        "langfuse.observation.usage_details": json.dumps(
                            public_usage(record.usage) or {}
                        ),
                        "langfuse.observation.metadata.duration_ms": record.duration_ms,
                        "langfuse.observation.level": "ERROR"
                        if record.finish_reason == "error"
                        else "DEFAULT",
                    },
                )
            span.end(end_time=(record.started_at_ms + record.duration_ms) * 1_000_000)
        except Exception:
            pass

    def finish(self, status, usage=None):
        if self.finished:
            return
        self.finished = True
        for call_id in list(self.tools):
            self.tool_end(call_id, "cancelled" if status == "cancelled" else "failed")
        # Native OpenAI streaming generators do not always end their generation
        # on cancellation. The SDK task is already drained before this point.
        # End existing spans, never manufacture a duplicate generation.
        if self.trace_id:
            trace_id = int(self.trace_id, 16)
            with self.service._span_lock:
                pending = list(self.service.pending.pop(trace_id, {}).values())
            for span in pending:
                try:
                    span.set_attribute("langfuse.observation.metadata.status", status)
                    span.end()
                except Exception:
                    pass
        self.end_span(
            self.span,
            status,
            usage,
            int((perf_counter() - self.started) * 1000),
            metadata={
                **self.tool_blocks,
                **self.compactions,
                **self.mcp,
                **self.harness,
            },
        )
        if self.trace_id:
            self.service.active.discard(int(self.trace_id, 16))
