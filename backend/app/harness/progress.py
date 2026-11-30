"""Bounded, payload-free progress facts; never an execution authority."""

import asyncio
from collections import deque
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4

from app.runtime.privacy import TextRedactor
from app.runtime.types import RunEvent

CAPACITY = 256
PHASES = frozenset(
    {"requested", "running", "completed", "failed", "cancelled", "blocked"}
)
REASONS = frozenset(
    {
        "allowed",
        "policy",
        "budget",
        "loop",
        "input",
        "state",
        "validation",
        "execution",
        "cancelled",
    }
)


@dataclass(slots=True)
class ToolProgress:
    public_id: str
    name: str
    phase: str = "requested"


class RunProgress:
    def __init__(self, context):
        self.context = context
        self._records = deque(maxlen=CAPACITY)
        self._lock = Lock()
        self._sequence = self.dropped = 0
        self._loop = self._wake = None
        self._requests = {}
        self._bindings = {}
        self._redactor = TextRedactor()
        self._closed = False
        self._last_budget = None

    def set_secrets(self, secrets):
        self._redactor.secrets.update(secrets)

    def emit(self, kind, **data):
        with self._lock:
            if self._closed:
                return
            self._sequence += 1
            if len(self._records) == CAPACITY:
                self.dropped += 1
            record = {
                "schema_version": 1,
                "sequence": self._sequence,
                "scope_id": self.context.scope_id,
                "parent_scope_id": self.context.parent_scope_id,
                **data,
            }
            self._records.append((kind, record))
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._wake.set)

    def requests(self, calls):
        for call in calls[:128]:
            ticket = ToolProgress(str(uuid4()), self._redactor.tool_name(call.name))
            self._requests[id(call)] = ticket
            self.transition(ticket, "requested", "allowed")
        if len(calls) > 128:
            self.dropped += len(calls) - 128

    def bind(self, call):
        if ticket := self._requests.get(id(call)):
            self._bindings[id(asyncio.current_task())] = ticket

    def claim(self, name):
        if self._closed:
            return None
        ticket = self._bindings.pop(id(asyncio.current_task()), None)
        if ticket is None:
            ticket = ToolProgress(str(uuid4()), self._redactor.tool_name(name))
            self.transition(ticket, "requested", "allowed")
        return ticket

    def transition(self, ticket, phase, reason):
        if ticket is None or phase not in PHASES or reason not in REASONS:
            return
        ticket.phase = phase
        self.emit(
            "harness.decision",
            tool_call_id=ticket.public_id,
            name=ticket.name,
            phase=phase,
            reason=reason,
        )

    def settle_requests(self, reason="validation"):
        for ticket in self._requests.values():
            if ticket.phase == "requested":
                self.transition(ticket, "blocked", reason)
        self._requests.clear()
        self._bindings.clear()

    def warning(self):
        self.emit("harness.warning", reason="loop_warning")

    def budget(self, snapshot):
        policy = self.context.policy
        data = {
            "model_attempts": snapshot.model_attempts,
            "tool_calls": snapshot.tool_calls,
            "reported_tokens": snapshot.reported_tokens,
            "estimated_tokens": snapshot.estimated_tokens,
            "reserved_tokens": snapshot.reserved_tokens,
            "unknown_usage_calls": snapshot.unknown_usage_calls,
            "max_model_attempts": policy.max_model_attempts,
            "max_tool_calls": policy.max_tool_calls,
            "max_total_tokens": policy.max_total_tokens,
            "dropped_events": self.dropped,
        }
        if data != self._last_budget:
            self.emit("budget.updated", **data)
            self._last_budget = data

    def close(self):
        with self._lock:
            self._closed = True
            self._requests.clear()
            self._bindings.clear()

    def drain(self):
        with self._lock:
            values = list(self._records)
            self._records.clear()
            return values

    async def wait(self):
        with self._lock:
            self._loop = asyncio.get_running_loop()
            if self._wake is None:
                self._wake = asyncio.Event()
            if self._records:
                return
            self._wake.clear()
        await self._wake.wait()

    def detach(self):
        with self._lock:
            self._loop = self._wake = None


async def merge_progress(source, progress, request):
    """One pending anext, one wake; cancellation drains both before source close."""
    pending = wake = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(source))
            if wake is None:
                wake = asyncio.create_task(progress.wait())
            await asyncio.wait({pending, wake}, return_when=asyncio.FIRST_COMPLETED)
            for kind, data in progress.drain():
                yield RunEvent(kind, request.run_id, request.session_id, data)
            if wake.done():
                wake.result()
                wake = None
            if pending.done():
                try:
                    event = pending.result()
                except StopAsyncIteration:
                    return
                pending = None
                yield event
                if event.type in {"run.completed", "run.failed"}:
                    return
    finally:
        cleanup_error = None
        for task in (pending, wake):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as error:  # noqa: BLE001 - Drain both owners, then rethrow the first failure.
                    cleanup_error = cleanup_error or error
        progress.detach()
        try:
            await source.aclose()
        finally:
            if cleanup_error is not None:
                raise cleanup_error
