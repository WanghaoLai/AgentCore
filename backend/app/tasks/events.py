"""Durable text batching and tenant-scoped replay over committed MySQL events."""

import asyncio
import re
from contextlib import suppress
from time import monotonic, time

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.streaming import encode_sse_payload
from app.auth import active_identity
from app.db.task_schema import Task, TaskEvent
from app.runtime.privacy import TextRedactor
from app.services.resources import iso
from app.tasks.repository import TEXT_EVENT_CHARS, TaskRepository
from app.tasks.state import TASK_TERMINAL

_FLUSH_INTERVAL = 0.2
_BATCH_SIZE = 64
POLL_INTERVAL = 0.5
HEARTBEAT_INTERVAL = 15
CONNECTION_LIMIT = 300


class TaskTextWriter:
    def __init__(self, sessions, target, worker_id, secrets, *, ensure_active=None):
        self.sessions = sessions
        self.target = target
        self.worker_id = worker_id
        self.redactor = TextRedactor(secrets)
        self.ensure_active = ensure_active
        self.buffer = ""
        self.flush_at = None

    def time_until_flush(self):
        return None if self.flush_at is None else max(0.0, self.flush_at - monotonic())

    async def push(self, delta: str):
        await self._buffer(self.redactor.feed(delta))

    async def finish(self, *, completed: bool):
        if completed:
            await self._buffer(self.redactor.feed("", final=True))
        await self.flush()

    async def _buffer(self, text: str):
        if not text:
            return
        self.buffer += text
        if self.flush_at is None:
            self.flush_at = monotonic() + _FLUSH_INTERVAL
        if len(self.buffer) >= TEXT_EVENT_CHARS:
            await self.flush()

    async def flush(self):
        if not self.buffer:
            return
        batch_size = TEXT_EVENT_CHARS * 16
        for start in range(0, len(self.buffer), batch_size):
            if self.ensure_active is not None:
                self.ensure_active()
            async with self.sessions.begin() as db:
                await TaskRepository(db).append_text(
                    self.target,
                    worker_id=self.worker_id,
                    delta=self.buffer[start : start + batch_size],
                )
        self.buffer = ""
        self.flush_at = None


async def runtime_events(source, writer):
    """Flush an idle text batch without cancelling the in-flight SDK read."""
    pending = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(source))
            if not (await asyncio.wait({pending}, timeout=writer.time_until_flush()))[
                0
            ]:
                await writer.flush()
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                return
            finally:
                pending = None
            yield event
    finally:
        if pending is not None:
            pending.cancel()
            with (
                anyio.CancelScope(shield=True),
                suppress(asyncio.CancelledError, Exception),
            ):
                await pending


async def _task_state(db, identity, task_id):
    state = (
        await db.execute(
            select(Task.session_id, Task.status, Task.next_event_seq).where(
                Task.tenant_id == identity.tenant_id,
                Task.user_id == identity.user_id,
                Task.id == task_id,
            )
        )
    ).one_or_none()
    if state is None:
        raise HTTPException(404, "Task not found")
    return state


def _event_query(identity, task_id):
    return select(TaskEvent).where(
        TaskEvent.tenant_id == identity.tenant_id, TaskEvent.task_id == task_id
    )


async def validate_cursor(db, identity, task_id: str, last_event_id: str | None):
    state = await _task_state(db, identity, task_id)
    latest = state.next_event_seq - 1
    if last_event_id is None:
        cursor = 0
    elif re.fullmatch(r"[0-9]{1,20}", last_event_id):
        cursor = int(last_event_id)
    else:
        raise HTTPException(422, "Invalid Last-Event-ID")
    if cursor > latest:
        raise HTTPException(422, "Last-Event-ID is ahead of this task")

    query = _event_query(identity, task_id).with_only_columns(TaskEvent.seq)
    first = await db.scalar(query.order_by(TaskEvent.seq).limit(1))
    available = first if first is not None else latest + 1
    if cursor < available - 1:
        raise HTTPException(
            410,
            headers={"Cache-Control": "no-store"},
            detail={
                "code": "event_cursor_expired",
                "min_available_id": str(available),
                "last_event_id": str(latest),
            },
        )
    return cursor, cursor == latest and state.status in TASK_TERMINAL


async def task_event_stream(
    sessions, identity, task_id: str, cursor: int, *, expires_at: int
):
    deadline = monotonic() + CONNECTION_LIMIT
    next_heartbeat = monotonic() + HEARTBEAT_INTERVAL

    def remaining():
        return min(deadline - monotonic(), expires_at - time())

    try:
        while remaining() > 0:
            # Both the committed high-water mark and its page come from the same
            # snapshot. Close the DB scope before yielding to a slow consumer.
            async with sessions() as db:
                if (
                    await active_identity(db, identity.tenant_id, identity.user_id)
                    is None
                ):
                    return
                state = await _task_state(db, identity, task_id)
                latest = state.next_event_seq - 1
                rows = (
                    await db.scalars(
                        _event_query(identity, task_id)
                        .where(TaskEvent.seq > cursor, TaskEvent.seq <= latest)
                        .order_by(TaskEvent.seq)
                        .limit(_BATCH_SIZE)
                    )
                ).all()
            for row in rows:
                if remaining() <= 0 or row.seq != cursor + 1:
                    return
                cursor = row.seq
                yield encode_sse_payload(
                    row.event_type,
                    {
                        "type": row.event_type,
                        "task_id": task_id,
                        "session_id": state.session_id,
                        "run_id": row.run_id,
                        "generation": row.generation,
                        "seq": str(row.seq),
                        "schema_version": row.schema_version,
                        "created_at": iso(row.created_at),
                        "data": row.payload,
                    },
                    event_id=cursor,
                )
                next_heartbeat = monotonic() + HEARTBEAT_INTERVAL
            if cursor == latest and state.status in TASK_TERMINAL:
                return
            if cursor < latest:
                if not rows:
                    return
                continue
            if monotonic() >= next_heartbeat:
                yield ": ping\n\n"
                next_heartbeat = monotonic() + HEARTBEAT_INTERVAL
            await asyncio.sleep(max(0, min(POLL_INTERVAL, remaining())))
    except (HTTPException, SQLAlchemyError):
        # Close observation. The caller can reconnect at its last delivered ID.
        return
