"""Local Phase 1 platform APIs. Authorization always lives on the server."""

from uuid import UUID

import anyio
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.contracts import (
    AgentInput,
    LoginInput,
    MembershipUpdate,
    PasswordInput,
    ProfileInput,
    SessionInput,
    SessionUpdate,
    UserInput,
)
from app.auth import (
    DB,
    CurrentUser,
    Identity,
    hash_password,
    issue_token,
    require_manager,
    require_write,
    unauthorized,
    verify_password,
)
from app.db.schema import (
    Agent,
    ChatSession,
    Membership,
    Message,
    ModelConfig,
    Tenant,
    User,
)
from app.db.session_lifecycle import SessionDeletion
from app.services.resources import (
    agent_view,
    commit,
    fields,
    now,
    owned_scope,
    require_idle,
    require_resource_manager,
    resource,
    session_view,
    user_view,
)
from app.services.session_lifecycle import (
    delete_owned_session,
    deletion_view,
    owned_deletion,
    require_session_available,
)

router = APIRouter(prefix="/api/v1")


@router.post("/auth/login")
async def login(payload: LoginInput, request: Request, response: Response, db: DB):
    user = (
        await db.execute(select(User).where(User.email == payload.email))
    ).scalar_one_or_none()
    valid = await anyio.to_thread.run_sync(
        verify_password, user.password_hash if user else None, payload.password
    )
    if not valid or user.status != "active":
        raise unauthorized()
    membership = (
        await db.execute(
            select(Membership)
            .join(Tenant)
            .where(
                Membership.user_id == user.id,
                Membership.status == "active",
                Tenant.status == "active",
            )
            .order_by(Membership.tenant_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if membership is None:
        raise unauthorized()
    identity = Identity(user.id, membership.tenant_id, membership.role_code)
    user.last_login_at = now()
    await commit(db)
    token = issue_token(request, identity)
    response.set_cookie(
        "agentcore_access",
        token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/api/v1",
        max_age=request.app.state.settings.auth_token_minutes * 60,
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": await user_view(db, identity),
    }


@router.get("/auth/session")
async def restore_session(
    request: Request, response: Response, identity: CurrentUser, db: DB
):
    response.headers["Cache-Control"] = "no-store"
    token = request.headers.get("authorization", "").removeprefix(
        "Bearer "
    ) or request.cookies.get("agentcore_access")
    return {"access_token": token, "user": await user_view(db, identity)}


@router.post("/auth/logout", status_code=204)
async def logout(response: Response):
    response.delete_cookie(
        "agentcore_access", path="/api/v1", httponly=True, samesite="strict"
    )


@router.get("/users/me")
async def me(identity: CurrentUser, db: DB):
    return await user_view(db, identity)


@router.patch("/users/me")
async def profile(payload: ProfileInput, identity: CurrentUser, db: DB):
    user = await db.get(User, identity.user_id)
    user.display_name = payload.display_name
    user.updated_at = now()
    await commit(db)
    return await user_view(db, identity)


@router.post("/users/me/password", status_code=204)
async def change_password(payload: PasswordInput, identity: CurrentUser, db: DB):
    user = await db.get(User, identity.user_id)
    if not await anyio.to_thread.run_sync(
        verify_password, user.password_hash, payload.current_password
    ):
        raise unauthorized()
    user.password_hash = await hash_password(payload.new_password)
    await commit(db)
    return Response(status_code=204)


@router.get("/users")
async def users(identity: CurrentUser, db: DB):
    require_manager(identity)
    rows = (
        await db.execute(
            select(User, Membership.role_code)
            .join(Membership)
            .where(Membership.tenant_id == identity.tenant_id)
        )
    ).all()
    return [
        {**fields(user, "id email display_name status"), "role_code": role}
        for user, role in rows
    ]


@router.post("/users", status_code=201)
async def create_user(payload: UserInput, identity: CurrentUser, db: DB):
    require_manager(identity)
    if payload.role_code == "admin" and identity.role != "owner":
        raise HTTPException(403, "Owner permission required")
    user = User(
        email=payload.email,
        display_name=payload.display_name,
        password_hash=await hash_password(payload.password),
    )
    db.add(user)
    try:
        await db.flush()
        db.add(
            Membership(
                tenant_id=identity.tenant_id,
                user_id=user.id,
                role_code=payload.role_code,
            )
        )
        await commit(db)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Conflicting user") from None
    return {
        **fields(user, "id email display_name status"),
        "role_code": payload.role_code,
    }


@router.patch("/memberships/{user_id}")
async def update_membership(
    user_id: UUID, payload: MembershipUpdate, identity: CurrentUser, db: DB
):
    require_manager(identity)
    row = await db.get(
        Membership, (identity.tenant_id, str(user_id)), with_for_update=True
    )
    if row is None:
        raise HTTPException(404, "Resource not found")
    if row.role_code == "owner" or row.user_id == identity.user_id:
        raise HTTPException(403, "Owner/self membership changes are not supported")
    if identity.role != "owner" and (
        row.role_code == "admin" or payload.role_code == "admin"
    ):
        raise HTTPException(403, "Owner permission required")
    for key, value in payload.model_dump(exclude_none=True).items():
        setattr(row, key, value)
    row.updated_at = now()
    await commit(db)
    return fields(row, "user_id tenant_id role_code status")


@router.get("/agents")
async def agents(identity: CurrentUser, db: DB):
    rows = (
        await db.scalars(
            select(Agent)
            .where(Agent.tenant_id == identity.tenant_id, owned_scope(Agent, identity))
            .order_by(Agent.created_at)
        )
    ).all()
    return [agent_view(row, identity) for row in rows]


async def save_agent(payload, identity, db, resource_id=None):
    require_write(identity)
    model = (
        await resource(db, ModelConfig, payload.model_config_id, identity)
        if payload.model_config_id
        else None
    )
    row = (
        await resource(db, Agent, resource_id, identity)
        if resource_id
        else Agent(tenant_id=identity.tenant_id, owner_user_id=identity.user_id)
    )
    require_resource_manager(row, identity)
    if (
        row.owner_user_id is None
        and model is not None
        and model.owner_user_id is not None
    ):
        raise HTTPException(
            409,
            "Shared Agents cannot use a private credential; create a personal Agent",
        )
    for key, value in payload.model_dump().items():
        setattr(row, key, str(value) if isinstance(value, UUID) else value)
    row.updated_at = now()
    db.add(row)
    await commit(db)
    return agent_view(row, identity)


@router.post("/agents", status_code=201)
async def create_agent(payload: AgentInput, identity: CurrentUser, db: DB):
    return await save_agent(payload, identity, db)


@router.patch("/agents/{resource_id}")
async def update_agent(
    resource_id: UUID, payload: AgentInput, identity: CurrentUser, db: DB
):
    return await save_agent(payload, identity, db, resource_id)


@router.delete("/agents/{resource_id}", status_code=204)
async def delete_agent(resource_id: UUID, identity: CurrentUser, db: DB):
    require_write(identity)
    row = await resource(db, Agent, resource_id, identity)
    require_resource_manager(row, identity)
    await db.delete(row)
    await commit(db)
    return Response(status_code=204)


@router.get("/sessions")
async def sessions(identity: CurrentUser, db: DB):
    rows = (
        await db.execute(
            select(ChatSession, SessionDeletion.status)
            .outerjoin(SessionDeletion, SessionDeletion.session_id == ChatSession.id)
            .where(
                ChatSession.tenant_id == identity.tenant_id,
                ChatSession.user_id == identity.user_id,
                ChatSession.execution_mode == "chat",
            )
            .order_by(ChatSession.updated_at.desc())
        )
    ).all()
    return [session_view(row, deletion_status) for row, deletion_status in rows]


@router.post("/sessions", status_code=201)
async def create_session(payload: SessionInput, identity: CurrentUser, db: DB):
    require_write(identity)
    agent = await resource(db, Agent, payload.agent_id, identity)
    if not agent.is_enabled or not agent.model_config_id:
        raise HTTPException(409, "Agent needs an enabled model configuration")
    model = await resource(db, ModelConfig, agent.model_config_id, identity)
    if not model.is_enabled:
        raise HTTPException(409, "Model is disabled")
    row = ChatSession(
        tenant_id=identity.tenant_id, user_id=identity.user_id, agent_id=agent.id
    )
    db.add(row)
    await commit(db)
    return session_view(row)


@router.patch("/sessions/{resource_id}")
async def update_session(
    resource_id: UUID, payload: SessionUpdate, identity: CurrentUser, db: DB
):
    require_write(identity)
    row = await resource(db, ChatSession, resource_id, identity, lock=True)
    await require_session_available(db, row)
    await require_idle(db, row)
    for key, value in payload.model_dump(exclude_none=True).items():
        setattr(row, key, value)
    row.updated_at = now()
    await commit(db)
    return session_view(row)


@router.delete(
    "/sessions/{resource_id}",
    status_code=204,
    responses={
        202: {
            "description": "Deletion recorded; native cleanup is pending or retryable"
        }
    },
)
async def delete_session(
    resource_id: UUID, request: Request, identity: CurrentUser, db: DB
):
    require_write(identity)
    state = request.app.state
    result = await delete_owned_session(
        db, state.db_sessions, state.settings.data_dir, identity, str(resource_id)
    )
    headers = {"Cache-Control": "no-store"}
    if result["status"] == "completed":
        return Response(status_code=204, headers=headers)
    headers["Location"] = f"/api/v1/sessions/{resource_id}/deletion"
    return JSONResponse(result, status_code=202, headers=headers)


@router.get("/sessions/{resource_id}/deletion")
async def session_deletion_status(
    resource_id: UUID, response: Response, identity: CurrentUser, db: DB
):
    intent = await owned_deletion(db, identity, str(resource_id))
    if intent is None:
        raise HTTPException(404, "Deletion not found")
    response.headers["Cache-Control"] = "no-store"
    return deletion_view(intent)


@router.get("/sessions/{resource_id}/messages")
async def messages(
    resource_id: UUID, response: Response, identity: CurrentUser, db: DB
):
    session = await resource(db, ChatSession, resource_id, identity, lock=True)
    await require_session_available(db, session)
    response.headers["Cache-Control"] = "no-store"
    rows = (
        await db.scalars(
            select(Message)
            .where(Message.session_id == str(resource_id))
            .order_by(Message.sequence)
        )
    ).all()
    return [
        fields(
            row,
            "id run_id role content status created_at error_code stop_reason input_tokens output_tokens total_tokens",
        )
        for row in rows
    ]
