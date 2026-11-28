"""SSE framing and deterministic disconnect cleanup."""

import asyncio
import json
import re
from contextlib import suppress
from dataclasses import asdict

import anyio
from fastapi.responses import StreamingResponse

from app.runtime.base import AgentRuntime
from app.runtime.types import RunEvent, RunRequest


def encode_sse(event: RunEvent) -> str:
    return encode_sse_payload(event.type, asdict(event))


def encode_sse_payload(kind: str, payload: dict, *, event_id: int | None = None) -> str:
    if not re.fullmatch(r"[a-z0-9_.-]{1,64}", kind):
        raise ValueError("Invalid SSE event type")
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def event_stream(
    runtime: AgentRuntime, request: RunRequest, *, heartbeat: float = 15
):
    source = None
    pending = None
    try:
        source = runtime.stream(request)
        while True:
            pending = asyncio.create_task(anext(source))
            while not (await asyncio.wait({pending}, timeout=heartbeat))[0]:
                yield ": ping\n\n"
            try:
                event = pending.result()
            except StopAsyncIteration:
                yield encode_sse(RunEvent.failed(request))
                return
            pending = None
            yield encode_sse(event)
            if event.type in {"run.completed", "run.failed"}:
                return
    except Exception:  # noqa: BLE001 - Never send SDK exception details over SSE.
        yield encode_sse(RunEvent.failed(request))
    finally:
        with anyio.CancelScope(shield=True):
            if pending is not None:
                pending.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await pending
            if source is not None:
                await source.aclose()


class EventStreamingResponse(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(
        self, content, status_code: int = 200, on_close=None, *, no_store=False
    ):
        self.on_close = on_close
        super().__init__(
            content,
            status_code=status_code,
            media_type="text/event-stream",
            headers={
                "Cache-Control": ("no-store, " if no_store else "")
                + "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def __call__(self, scope, receive, send):
        # Watch disconnects even while the model/tool is idle, on every ASGI version.
        try:
            async with anyio.create_task_group() as tasks:

                async def stream():
                    try:
                        await self.stream_response(send)
                    except OSError:
                        pass
                    finally:
                        tasks.cancel_scope.cancel()

                tasks.start_soon(stream)
                await self.listen_for_disconnect(receive)
                tasks.cancel_scope.cancel()
        finally:
            # Also close a generator suspended at yield when a socket write fails.
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                finally:
                    if self.on_close is not None:
                        await self.on_close()


class ChatStreamingResponse(EventStreamingResponse):
    """SSE whose disconnect closes out the request-scoped chat run."""
