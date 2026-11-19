import asyncio
from collections.abc import AsyncIterator
from contextlib import nullcontext
from typing import TYPE_CHECKING
from uuid import uuid4

import anyio

from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    public_stop_reason,
    public_usage,
)
from app.runtime.types import RunEvent, RunRequest, RunResult

if TYPE_CHECKING:
    from nanobot import Nanobot


class NanobotRuntimeAdapter:
    def __init__(
        self,
        bot: "Nanobot",
        *,
        secrets: set[str] | frozenset[str] = frozenset(),
        trace=None,
    ):
        self.bot = bot
        self._secrets = frozenset(secrets)
        # Streaming and non-streaming requests share the same single-run limit.
        self._lock = asyncio.Lock()
        self.trace = trace

    def _observation_kwargs(self):
        if self.trace is None or self.trace.span is None:
            return {}
        from app.observability.hooks import ToolObservationHook

        return {"hooks": [ToolObservationHook(self.trace)]}

    async def run(self, request: RunRequest) -> RunResult:
        async with self._lock:
            with self.trace.activate() if self.trace else nullcontext():
                result = await self.bot.run(
                    request.message,
                    session_key=f"agentcore:{request.session_id}",
                    **self._observation_kwargs(),
                )
            if result.error:
                raise RuntimeError("Agent execution failed")
            redactor = TextRedactor(self._secrets)
            return RunResult(
                content=redactor.redact(result.content),
                session_id=request.session_id,
                tools_used=[redactor.tool_name(name) for name in result.tools_used],
                usage=public_usage(result.usage),
                stop_reason=public_stop_reason(result.stop_reason),
            )

    async def stream(self, request: RunRequest) -> AsyncIterator[RunEvent]:
        def event(kind, data=None):
            return RunEvent(kind, request.run_id, request.session_id, data or {})

        redactor = TextRedactor(self._secrets)
        tool_ids: dict[str, str] = {}
        terminal = RunEvent.failed(request)
        # Assign the session immediately, including while queued.
        yield event("run.started")
        try:
            async with self._lock:
                with self.trace.activate() if self.trace else nullcontext():
                    handle = await self.bot.run_streamed(
                        request.message,
                        session_key=f"agentcore:{request.session_id}",
                        **self._observation_kwargs(),
                    )
                source = handle.stream_events()
                try:
                    finished = False
                    async for raw in source:
                        if finished:
                            continue
                        if raw.type == "text.delta":
                            delta = redactor.feed(raw.delta)
                            if delta:
                                yield event("text.delta", {"delta": delta})
                        elif raw.type in {
                            "tool.started",
                            "tool.completed",
                            "tool.failed",
                        }:
                            redactor.secrets.update(credential_values(raw.arguments))
                            # Never expose provider IDs, arguments, outputs, errors or metadata.
                            tool_id = tool_ids.setdefault(
                                raw.tool_call_id or "", str(uuid4())
                            )
                            data = {
                                "tool_call_id": tool_id,
                                "name": redactor.tool_name(raw.name),
                            }
                            if raw.type == "tool.failed":
                                data.update(
                                    code="tool_execution_failed",
                                    message="Tool execution failed",
                                )
                            yield event(raw.type, data)
                        elif raw.type == "run.completed":
                            result = raw.result
                            if result is None or not result.error:
                                remaining = redactor.feed("", final=True)
                                if remaining:
                                    yield event("text.delta", {"delta": remaining})
                                terminal = event(
                                    "run.completed",
                                    {
                                        "content": redactor.redact(
                                            result.content if result else raw.content
                                        ),
                                        "usage": public_usage(
                                            result.usage if result else raw.usage
                                        ),
                                        "stop_reason": public_stop_reason(
                                            result.stop_reason if result else None
                                        ),
                                    },
                                )
                            finished = True
                        elif raw.type == "run.failed":
                            finished = True
                        # Drop reasoning.*, text.completed and unknown events.
                    # Drain the SDK sentinel and let successful task cleanup finish normally.
                    await handle.wait()
                finally:
                    # Always await the handle, even if its task has already failed.
                    with anyio.CancelScope(shield=True):
                        try:
                            await source.aclose()
                        finally:
                            await handle.aclose()
        except Exception:  # noqa: BLE001 - Only the fixed public failure is safe to expose.
            terminal = RunEvent.failed(request)
        # Emit the terminal event after releasing the SDK stream and lock.
        yield terminal
