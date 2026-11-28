"""Optional tool observation; payloads never leave the execution boundary."""

import asyncio
from contextlib import suppress
from uuid import uuid4

from nanobot.agent.hook import AgentHook
from nanobot.agent.tools.registry import is_tool_error_result
from nanobot.events import ContextCompactionEvent

from app.observability.privacy import identifier


class ToolObservationHook(AgentHook):
    """Legacy path only; governed execution owns its own start and end."""

    def __init__(self, trace):
        super().__init__()
        self.trace = trace

    async def before_execute_tool(self, context, tool_call, tool, params):
        self.trace.tool_start(tool_call.id)

    async def after_execute_tool(self, context, tool_call, tool, params, result):
        self.trace.tool_end(tool_call.id)

    async def on_execute_tool_error(self, context, tool_call, tool, params, error):
        self.trace.tool_end(tool_call.id, "failed")


class ToolExecutionObserver:
    """Wrap an admitted Tool.execute, including direct Registry calls."""

    def __init__(self, trace, *, on_failure=lambda: None):
        self.trace = trace
        self.on_failure = on_failure

    def _notify(self, method, *args):
        try:
            getattr(self.trace, method)(*args)
        except Exception:  # noqa: BLE001 - Telemetry never determines permission.
            with suppress(Exception):
                self.on_failure()

    def blocked(self, reason):
        self._notify("tool_blocked", reason)

    async def execute(self, invoke, *, public_call_id=None, execution_id=None):
        # Governed public IDs are per invocation. Direct calls get a local UUID;
        # native/provider IDs never become exported correlation identifiers.
        ticket = identifier(public_call_id) or uuid4().hex
        if execution_id is None:
            self._notify("tool_start", ticket, ticket)
        else:
            self._notify("tool_start", ticket, ticket, execution_id)
        status = "failed"
        try:
            result = await invoke()
            status = "failed" if is_tool_error_result(result) else "completed"
            return result
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            self._notify("tool_end", ticket, status)


def context_recorder(trace, controller):
    """Observe the native bus output callback; no second event queue or spans."""

    def record(message):
        try:
            if isinstance(message.event, ContextCompactionEvent):
                trace.context_compaction(message.event.phase)
        except Exception:  # noqa: BLE001 - Observation cannot affect compaction.
            with suppress(Exception):
                controller.record_observer_failure()

    return record
