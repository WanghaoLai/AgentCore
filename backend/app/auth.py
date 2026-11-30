from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

import anyio
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.async_engine import get_db
from app.db.schema import Membership, Tenant, User

password_hasher = PasswordHasher()  # argon2-cffi defaults to Argon2id.
_dummy_hash = password_hasher.hash("agentcore-invalid-login-placeholder")
bearer = HTTPBearer(auto_error=False)
DB = Annotated[AsyncSession, Depends(get_db)]
WRITE_ROLES = frozenset({"owner", "admin", "member"})


def verify_password(encoded: str | None, password: str) -> bool:
    try:
        valid = password_hasher.verify(encoded or _dummy_hash, password)
        return bool(encoded) and valid
    except (VerificationError, InvalidHashError):
        return False


@dataclass(frozen=True)
class Identity:
    user_id: str
    tenant_id: str
    role: str


def unauthorized():
    return HTTPException(
        401, "Invalid or expired credentials", headers={"WWW-Authenticate": "Bearer"}
    )


def issue_token(request: Request, identity: Identity) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": identity.user_id,
            "tenant": identity.tenant_id,
            "iat": now,
            "exp": now
            + timedelta(minutes=request.app.state.settings.auth_token_minutes),
            "iss": "agentcore",
            "aud": "agentcore-local",
        },
        request.app.state.signing_key,
        algorithm="HS256",
    )


async def current_user(
    request: Request,
    db: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Identity:
    token = credentials.credentials if credentials else None
    if token is None and request.method == "GET":
        token = request.cookies.get("agentcore_access")
    if not token:
        raise unauthorized()
    try:
        claims = jwt.decode(
            token,
            request.app.state.signing_key,
            algorithms=["HS256"],
            issuer="agentcore",
            audience="agentcore-local",
            options={"require": ["sub", "tenant", "iat", "exp"]},
        )
        if not isinstance(claims["sub"], str) or not isinstance(claims["tenant"], str):
            raise unauthorized()
    except jwt.InvalidTokenError:
        raise unauthorized() from None
    identity = await active_identity(db, claims["tenant"], claims["sub"])
    if identity is None:
        raise unauthorized()
    request.state.auth_expires_at = int(claims["exp"])
    return identity


async def active_identity(
    db, tenant_id: str, user_id: str, *, lock=False
) -> Identity | None:
    query = (
        select(Membership)
        .join(User, User.id == Membership.user_id)
        .join(Tenant)
        .where(
            Membership.user_id == user_id,
            Membership.tenant_id == tenant_id,
            Membership.status == "active",
            User.status == "active",
            Tenant.status == "active",
        )
    )
    if lock:
        # A locking read sees a committed revocation even after a snapshot read.
        query = query.with_for_update(read=True).execution_options(
            populate_existing=True
        )
    membership = await db.scalar(query)
    if membership is None:
        return None
    return Identity(membership.user_id, membership.tenant_id, membership.role_code)


CurrentUser = Annotated[Identity, Depends(current_user)]


async def active_writer(db, tenant_id: str, user_id: str, *, lock=False) -> bool:
    identity = await active_identity(db, tenant_id, user_id, lock=lock)
    return identity is not None and identity.role in WRITE_ROLES


async def require_current_writer(db, identity: Identity):
    if not await active_writer(db, identity.tenant_id, identity.user_id, lock=True):
        raise HTTPException(403, "Write permission required")


def require_write(identity: Identity):
    if identity.role not in WRITE_ROLES:
        raise HTTPException(403, "Write permission required")


def require_manager(identity: Identity):
    if identity.role not in {"owner", "admin"}:
        raise HTTPException(403, "Management permission required")


async def hash_password(password: str):
    return await anyio.to_thread.run_sync(password_hasher.hash, password)
