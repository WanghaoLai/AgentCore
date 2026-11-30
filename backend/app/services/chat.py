import asyncio
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial

import anyio
from fastapi import HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.api.contracts import ChatRequest
from app.auth import (
    DB,
    CurrentUser,
    active_writer,
    require_current_writer,
    require_write,
)
from app.db.schema import ChatSession, Message
from app.db.session_lifecycle import SessionDeletion
from app.harness.budget import BudgetLimitError
from app.runtime.lifecycle_storage import (
    ChatStorage,
    StorageBusy,
    StorageUnsafe,
    quarantine_storage_lock,
)
from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    public_error_code,
    public_stop_reason,
)
from app.runtime.storage import HISTORY_CHARS, HISTORY_MESSAGE_CHARS, HISTORY_MESSAGES
from app.runtime.types import HistoryMessage, RunEvent, RunRequest
from app.services.credentials import model_secret
from app.services.resources import commit, now, require_idle, resource
from app.services.runtime_config import agent_runtime_config
from app.services.session_lifecycle import require_session_available

logger = logging.getLogger(__name__)


async def admit_chat(factory, identity):
    try:
        async with factory() as db:
            allowed = await active_writer(
                db, identity.tenant_id, identity.user_id, lock=True
            )
    except SQLAlchemyError:
        raise BudgetLimitError("worker_unavailable") from None
    if not allowed:
        raise BudgetLimitError("worker_unavailable")


@dataclass
class ChatRun:
    runtime: object
    request: RunRequest
    factory: object = None
    terminal: bool = False
    content: str = ""
    storage: ChatStorage | None = None
    session_lock: object = field(default=None, repr=False)
    queue_timeout_s: float = 30.0
    _finish_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def finish(
        self, status, *, content=None, usage=None, error_code=None, stop_reason=None
    ):
        async with self._finish_lock:
            if self.terminal:
                return
            if self.factory is not None:
                async with self.factory() as db:
                    values = {
                        "status": status,
                        "content": self.content if content is None else content,
                        "finished_at": now(),
                        "updated_at": now(),
                        "stop_reason": public_stop_reason(stop_reason)
                        if status == "completed"
                        else public_error_code(error_code)
                        if status == "failed"
                        else "client_disconnected",
                        "error_code": {
                            "failed": public_error_code(error_code),
                            "cancelled": "client_disconnected",
                        }.get(status),
                    }
                    if usage:
                        values.update(
                            {
                                k: usage[k]
                                for k in (
                                    "input_tokens",
                                    "output_tokens",
                                    "total_tokens",
                                )
                                if k in usage
                            }
                        )
                    await db.execute(
                        update(Message)
                        .where(
                            Message.session_id == self.request.session_id,
                            Message.run_id == self.request.run_id,
                            Message.role == "assistant",
                            Message.status == "streaming",
                        )
                        .values(**values)
                    )
                    await db.commit()
            self.terminal = True

    async def close(self):
        with anyio.CancelScope(shield=True):
            try:
                await self.finish("cancelled")
            finally:
                if self.session_lock is not None:
                    self.session_lock.close()
                    self.session_lock = None

    @asynccontextmanager
    async def _execution(self):
        if self.storage is None:
            yield
            return
        if self.terminal or self.session_lock is None or self.session_lock.closed:
            raise BudgetLimitError("execution_failed")
        try:
            async with asyncio.timeout(self.queue_timeout_s):
                while (lock := self.storage.workspace_lock()) is None:
                    await asyncio.sleep(0.05)
        except TimeoutError:
            raise BudgetLimitError("queue_timeout") from None
        except (OSError, StorageUnsafe):
            raise BudgetLimitError("execution_failed") from None
        was_quarantined = getattr(self.runtime, "quarantined", False)
        try:
            try:
                self.storage.check_runtime_admission()
            except (StorageBusy, StorageUnsafe, OSError):
                raise BudgetLimitError("worker_unavailable") from None
            if self.terminal or self.session_lock is None or self.session_lock.closed:
                raise BudgetLimitError("execution_failed")
            async with self.factory() as db:
                current = await db.scalar(
                    select(Message.id)
                    .join(ChatSession, Message.session_id == ChatSession.id)
                    .where(
                        Message.tenant_id == self.request.config.tenant_id,
                        Message.session_id == self.request.session_id,
                        Message.run_id == self.request.run_id,
                        Message.role == "assistant",
                        Message.status == "streaming",
                        ChatSession.user_id == self.request.user_id,
                        ChatSession.execution_mode == "chat",
                        ChatSession.status == "active",
                        ~select(SessionDeletion.session_id)
                        .where(SessionDeletion.session_id == ChatSession.id)
                        .exists(),
                    )
                )
            if current is None:
                raise BudgetLimitError("execution_failed")
            await self.request.chat_admission()
            yield
        finally:
            if not was_quarantined and getattr(self.runtime, "quarantined", False):
                quarantine_storage_lock(lock)
            else:
                lock.close()

    async def run(self):
        try:
            async with self._execution():
                result = await self.runtime.run(self.request)
            await self.finish(
                "completed",
                content=result.content,
                usage=result.usage,
                stop_reason=result.stop_reason,
            )
            return result
        except Exception as error:
            await self.finish(
                "cancelled"
                if getattr(error, "reason", None) == "cancelled"
                else "failed",
                error_code=getattr(error, "reason", None),
            )
            raise
        finally:
            await self.close()

    async def stream(self, _request):
        try:
            async with self._execution():
                source = self.runtime.stream(self.request)
                try:
                    async for event in source:
                        if event.type == "text.delta":
                            self.content += event.data.get("delta", "")
                        elif event.type == "run.completed":
                            await self.finish(
                                "completed",
                                content=event.data.get("content", self.content),
                                usage=event.data.get("usage"),
                                stop_reason=event.data.get("stop_reason"),
                            )
                        elif event.type == "run.failed":
                            await self.finish(
                                "failed", error_code=event.data.get("code")
                            )
                        yield event
                finally:
                    with anyio.CancelScope(shield=True):
                        await source.aclose()
            if not self.terminal:
                await self.finish("failed")
                yield RunEvent.failed(self.request)
        except BudgetLimitError as error:
            await self.finish("failed", error_code=error.reason)
            yield RunEvent.stopped(self.request, error.reason)
        finally:
            await self.close()


async def prepare_chat(
    payload: ChatRequest, request: Request, identity: CurrentUser, db: DB
):
    require_write(identity)
    if payload.session_id:
        session = await resource(
            db, ChatSession, payload.session_id, identity, lock=True
        )
        await require_session_available(db, session)
        if payload.agent_id and str(payload.agent_id) != session.agent_id:
            raise HTTPException(409, "Session Agent cannot be changed")
    else:
        if not payload.agent_id:
            raise HTTPException(422, "agent_id is required for a new session")
        session = ChatSession(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            agent_id=str(payload.agent_id),
            title="新会话",
            next_message_sequence=1,
            status="active",
        )
        db.add(session)
    if session.status != "active":
        raise HTTPException(409, "Session is archived")
    if session.execution_mode == "durable":
        raise HTTPException(409, "Session belongs to a durable task")
    _, _, config, key = await agent_runtime_config(
        db, identity, session.agent_id, partial(model_secret, request=request)
    )
    await require_idle(db, session)
    await require_current_writer(db, identity)
    await db.flush()
    history = []
    remaining = HISTORY_CHARS
    # Session ownership was checked above. Do not read raw shared native stores,
    # summaries, tool results, keys or memory when continuing a legacy session.
    rows = await db.execute(
        select(Message.role, func.left(Message.content, HISTORY_MESSAGE_CHARS))
        .where(
            Message.session_id == session.id,
            Message.tenant_id == identity.tenant_id,
            Message.status == "completed",
            Message.role.in_(("user", "assistant")),
        )
        .order_by(Message.sequence.desc())
        .limit(HISTORY_MESSAGES)
    )
    for role, content in rows:
        if remaining <= 0:
            break
        content = content[:remaining]
        history.append(HistoryMessage(role, content))
        remaining -= len(content)
    run = RunRequest(
        payload.message,
        session.id,
        config=config,
        user_id=identity.user_id,
        visible_history=tuple(reversed(history)),
        chat_admission=partial(admit_chat, request.app.state.db_sessions, identity),
    )
    sequence = session.next_message_sequence
    redactor = TextRedactor(
        request.app.state.runtime.secrets | credential_values(dict(os.environ))
    )
    if key:
        redactor.secrets.add(key)
    visible = redactor.redact(payload.message)
    db.add_all(
        [
            Message(
                tenant_id=identity.tenant_id,
                session_id=session.id,
                run_id=run.run_id,
                sequence=sequence,
                role="user",
                content=visible,
                status="completed",
                finished_at=now(),
            ),
            Message(
                tenant_id=identity.tenant_id,
                session_id=session.id,
                run_id=run.run_id,
                sequence=sequence + 1,
                role="assistant",
                content="",
                status="streaming",
            ),
        ]
    )
    session.next_message_sequence += 2
    session.last_message_at = session.updated_at = now()
    if sequence == 1:
        session.title = visible[:80] or "新会话"
    settings = request.app.state.settings
    storage = ChatStorage.for_session(settings.data_dir, session)
    try:
        lock = storage.session_lock()
    except (OSError, StorageUnsafe):
        raise HTTPException(503, "Session storage is unavailable") from None
    if lock is None:
        raise HTTPException(409, "Session has an active run")
    try:
        await commit(db)  # Release row lock before waiting on an external provider.
    except BaseException:
        lock.close()
        raise
    return ChatRun(
        request.app.state.runtime,
        run,
        request.app.state.db_sessions,
        storage=storage,
        session_lock=lock,
        queue_timeout_s=settings.harness.queue_timeout_s,
    )


async def recover_interrupted(factory, data_dir):
    """Only recover chat runs whose cross-process ownership is gone."""
    async with factory() as db:
        interrupted = (
            await db.execute(
                select(ChatSession, Message.id)
                .join(Message, Message.session_id == ChatSession.id)
                .where(
                    ChatSession.execution_mode == "chat", Message.status == "streaming"
                )
            )
        ).all()
    for session, message_id in interrupted:
        try:
            lock = ChatStorage.for_session(data_dir, session).session_lock()
        except (OSError, StorageUnsafe):
            logger.warning("Session recovery could not verify its storage")
            continue
        if lock is None:
            continue
        with lock:
            async with factory.begin() as db:
                await db.execute(
                    update(Message)
                    .where(Message.id == message_id, Message.status == "streaming")
                    .values(
                        status="failed",
                        error_code="server_shutdown",
                        stop_reason="server_shutdown",
                        finished_at=now(),
                        updated_at=now(),
                    )
                )
