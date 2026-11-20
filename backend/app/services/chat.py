import asyncio
import os
from dataclasses import dataclass, field

import anyio
from fastapi import HTTPException, Request
from sqlalchemy import func, select, update

from app.api.contracts import ChatRequest
from app.auth import DB, CurrentUser, require_write
from app.db.schema import Agent, ChatSession, Message, ModelConfig
from app.runtime.configured import resolved_key
from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    public_error_code,
    public_stop_reason,
)
from app.runtime.storage import HISTORY_CHARS, HISTORY_MESSAGE_CHARS, HISTORY_MESSAGES
from app.runtime.types import HistoryMessage, RunEvent, RunRequest, RuntimeConfig
from app.services.credentials import model_secret
from app.services.resources import commit, now, require_idle, resource


@dataclass
class ChatRun:
    runtime: object
    request: RunRequest
    factory: object = None
    terminal: bool = False
    content: str = ""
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
            await self.finish("cancelled")

    async def run(self):
        try:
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
                    await self.finish("failed", error_code=event.data.get("code"))
                yield event
            if not self.terminal:
                await self.finish("failed")
                yield RunEvent.failed(self.request)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await source.aclose()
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
    agent = await resource(db, Agent, session.agent_id, identity)
    if not agent.is_enabled or not agent.model_config_id:
        raise HTTPException(409, "Agent is unavailable")
    model = await resource(db, ModelConfig, agent.model_config_id, identity)
    if not model.is_enabled:
        raise HTTPException(409, "Model is disabled")
    config = RuntimeConfig(
        identity.tenant_id,
        agent.id,
        model.provider,
        model.model,
        model.base_url,
        model.credential_ref,
        float(model.temperature) if model.temperature is not None else 0.7,
        model.max_tokens or 8192,
        agent.system_prompt or "",
        api_key=await model_secret(db, model, identity, request),
    )
    try:
        resolved_key(config)
    except ValueError:
        raise HTTPException(409, "Model credentials need local configuration") from None
    await require_idle(db, session)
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
    )
    sequence = session.next_message_sequence
    redactor = TextRedactor(
        request.app.state.runtime.secrets | credential_values(dict(os.environ))
    )
    key = resolved_key(config)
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
    await commit(db)  # Release row lock before waiting on an external provider.
    return ChatRun(request.app.state.runtime, run, request.app.state.db_sessions)


async def recover_interrupted(factory):
    """Single-worker startup recovery after a process kill; don't leave permanent busy sessions."""
    async with factory() as db:
        await db.execute(
            update(Message)
            .where(Message.status == "streaming")
            .values(
                status="failed",
                error_code="server_shutdown",
                stop_reason="server_shutdown",
                finished_at=now(),
                updated_at=now(),
            )
        )
        await db.commit()
