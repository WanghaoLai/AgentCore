"""Shared ownership checks, DTO projections and explicit transaction helpers."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.schema import ChatSession, Message, Tenant, User


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def fields(row, names):
    result = {name: getattr(row, name) for name in names.split()}
    for name, value in result.items():
        if isinstance(value, datetime):
            result[name] = iso(value)
    return result


async def user_view(db, identity):
    user = await db.get(User, identity.user_id)
    tenant = await db.get(Tenant, identity.tenant_id)
    return {
        **fields(user, "id email display_name"),
        "role_code": identity.role,
        "tenant_id": tenant.id,
        "tenant_name": tenant.name,
    }


async def commit(db):
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Conflicting name or referenced resource") from None


async def resource(db, model, resource_id, identity, *, lock=False):
    query = select(model).where(
        model.id == str(resource_id), model.tenant_id == identity.tenant_id
    )
    if model is ChatSession:
        query = query.where(ChatSession.user_id == identity.user_id)
    if lock:
        query = query.with_for_update()
    row = (await db.execute(query)).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "Resource not found")
    return row


def model_view(row):
    return fields(
        row,
        "id name provider model base_url credential_ref temperature max_tokens is_enabled updated_at",
    )


def agent_view(row, identity):
    result = fields(
        row, "id name description category icon model_config_id is_enabled updated_at"
    )
    if identity.role in {"owner", "admin"}:
        result["system_prompt"] = row.system_prompt or ""
    return result


def session_view(row):
    return fields(row, "id title agent_id status starred created_at updated_at")


async def require_idle(db, session):
    running = await db.scalar(
        select(Message.id)
        .where(
            Message.tenant_id == session.tenant_id,
            Message.session_id == session.id,
            Message.status == "streaming",
        )
        .limit(1)
        .with_for_update()
    )
    if running:
        raise HTTPException(409, "Session has an active run")
