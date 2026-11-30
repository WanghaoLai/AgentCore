"""Authorized deletion intent and compensable native/SQL settlement."""

import asyncio
import logging
import os
import sqlite3

from fastapi import HTTPException
from sqlalchemy import delete, select

from app.auth import require_current_writer
from app.db.schema import ChatSession, Message
from app.db.session_lifecycle import SessionDeletion
from app.runtime.lifecycle_storage import (
    ChatStorage,
    StorageBusy,
    StorageUnsafe,
    erase_chat_history,
)
from app.services.resources import fields, now, require_idle

logger = logging.getLogger(__name__)


def owned_session(session_id, identity):
    return select(ChatSession).where(
        ChatSession.id == session_id,
        ChatSession.tenant_id == identity.tenant_id,
        ChatSession.user_id == identity.user_id,
    )


async def owned_deletion(db, identity, session_id, *, lock=False):
    query = select(SessionDeletion).where(
        SessionDeletion.session_id == session_id,
        SessionDeletion.tenant_id == identity.tenant_id,
        SessionDeletion.user_id == identity.user_id,
    )
    return await db.scalar(query.with_for_update() if lock else query)


def deletion_view(intent):
    return fields(
        intent,
        "session_id status attempts requested_at attempted_at completed_at error_code",
    )


async def require_session_available(db, session):
    state = await db.scalar(
        select(SessionDeletion.status)
        .where(SessionDeletion.session_id == session.id)
        .with_for_update()
    )
    if state is not None:
        raise HTTPException(
            409,
            {
                "code": "session_deletion_pending",
                "message": "Session deletion is in progress",
            },
        )


async def _request_deletion(db, identity, session_id):
    # All writers take the session row first. The audit row survives the session.
    session = await db.scalar(owned_session(session_id, identity).with_for_update())
    intent = await owned_deletion(db, identity, session_id, lock=True)
    await require_current_writer(db, identity)
    if session is None:
        if intent is not None and intent.status == "completed":
            return intent
        raise HTTPException(404, "Resource not found")
    if session.execution_mode != "chat":
        raise HTTPException(409, "Session belongs to a durable task")
    if intent is None:
        await require_idle(db, session)
        intent = SessionDeletion(
            session_id=session.id,
            tenant_id=session.tenant_id,
            user_id=session.user_id,
            agent_id=session.agent_id,
            status="pending",
        )
        db.add(intent)
        await db.flush()
        await db.refresh(intent)
    return intent


async def delete_owned_session(db, factory, data_dir, identity, session_id):
    intent = await _request_deletion(db, identity, session_id)
    result = deletion_view(intent)
    await db.commit()
    if intent.status == "completed":
        return result
    scope = ChatStorage(
        data_dir, intent.tenant_id, intent.agent_id, intent.user_id, intent.session_id
    )

    try:
        lock = scope.workspace_lock()
    except (StorageUnsafe, OSError):
        lock = None
        lock_error = "storage_unsafe"
    else:
        if lock is None:
            return result
        lock_error = None
    try:
        return await _attempt(factory, identity, scope, lock, lock_error)
    finally:
        if lock is not None:
            lock.close()


async def _erase_with_lock(scope, lock):
    # flock belongs to the shared open file description. A cancelled HTTP task
    # cannot release it while the executor still has a duplicate descriptor.
    worker_lock = os.fdopen(os.dup(lock.fileno()), "rb")

    def erase():
        with worker_lock:
            erase_chat_history(scope)

    try:
        operation = asyncio.get_running_loop().run_in_executor(None, erase)
    except BaseException:
        worker_lock.close()
        raise
    try:
        await asyncio.shield(operation)
    except asyncio.CancelledError:
        operation.add_done_callback(_observe_cleanup)
        raise


def _observe_cleanup(operation):
    if not operation.cancelled():
        operation.exception()


async def _attempt(factory, identity, scope, lock, lock_error):
    async with factory.begin() as db:
        intent = await owned_deletion(db, identity, scope.session_id, lock=True)
        if intent.status == "completed":
            return deletion_view(intent)
        intent.attempts += 1
        intent.attempted_at = now()
        intent.status = "pending"
        intent.error_code = None
    error = lock_error
    if error is None:
        try:
            await _erase_with_lock(scope, lock)
        except StorageBusy:
            error = "workspace_cleanup_pending"
        except (StorageUnsafe, UnicodeError):
            error = "storage_unsafe"
        except (OSError, sqlite3.Error):
            error = "storage_cleanup_failed"
    async with factory.begin() as db:
        session = await db.scalar(
            owned_session(scope.session_id, identity).with_for_update()
        )
        intent = await owned_deletion(db, identity, scope.session_id, lock=True)
        if intent.status == "completed":
            return deletion_view(intent)
        if session is None:
            raise HTTPException(409, "Session state is unavailable")
        if error is not None:
            intent.status = "failed"
            intent.error_code = error
            logger.warning("Session cleanup could not complete (%s)", error)
        else:
            await db.execute(
                delete(Message).where(
                    Message.tenant_id == session.tenant_id,
                    Message.session_id == session.id,
                )
            )
            await db.delete(session)
            intent.status = "completed"
            intent.completed_at = now()
            intent.error_code = None
        return deletion_view(intent)
