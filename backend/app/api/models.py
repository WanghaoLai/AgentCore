"""Model configuration and write-only personal API keys."""

from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from app.api.contracts import ModelInput, ModelProbe
from app.auth import DB, CurrentUser, require_manager, require_write
from app.db.schema import ModelConfig, ModelCredential
from app.runtime.types import RuntimeConfig
from app.services.credentials import model_secret, vault
from app.services.model_providers import base_url, catalog, discover, test_connection
from app.services.resources import (
    commit,
    model_view,
    now,
    owned_scope,
    require_resource_manager,
    resource,
)

router = APIRouter(prefix="/api/v1")


@router.get("/model-providers")
async def providers(identity: CurrentUser):
    return catalog()


@router.get("/model-configs")
async def models(identity: CurrentUser, db: DB):
    rows = (
        await db.execute(
            select(ModelConfig, ModelCredential.key_hint)
            .outerjoin(ModelCredential, ModelCredential.id == ModelConfig.credential_id)
            .where(
                ModelConfig.tenant_id == identity.tenant_id,
                owned_scope(ModelConfig, identity),
            )
            .order_by(ModelConfig.created_at)
        )
    ).all()
    return [model_view(row, identity, hint) for row, hint in rows]


async def save_model(payload, identity, db, request, resource_id=None):
    require_write(identity)
    row = (
        await resource(db, ModelConfig, resource_id, identity, lock=True)
        if resource_id
        else ModelConfig(tenant_id=identity.tenant_id, owner_user_id=identity.user_id)
    )
    require_resource_manager(row, identity)
    new_key = payload.api_key.get_secret_value().strip() if payload.api_key else ""
    if payload.clear_api_key and new_key:
        raise HTTPException(422, "Cannot replace and clear a credential together")
    if payload.credential_ref:
        # Legacy admin-managed env references remain compatible, never readable by arbitrary members.
        require_manager(identity)
    base = base_url(payload.provider, payload.base_url)
    old = (
        await db.get(ModelCredential, row.credential_id) if row.credential_id else None
    )
    if (
        old
        and not new_key
        and not payload.clear_api_key
        and (row.provider != payload.provider or row.base_url != base)
    ):
        raise HTTPException(409, {"code": "credential_endpoint_changed"})
    if new_key and payload.credential_ref:
        raise HTTPException(422, "Choose an API key or an environment reference")
    if new_key:
        if row.owner_user_id is None:
            raise HTTPException(409, {"code": "shared_config_private_key"})
        credential = old or ModelCredential(
            id=str(uuid4()),
            tenant_id=identity.tenant_id,
            owner_user_id=identity.user_id,
        )
        credential.ciphertext = vault(request).encrypt(
            new_key,
            tenant=identity.tenant_id,
            owner=identity.user_id,
            credential=credential.id,
        )
        credential.key_hint = "••••" + (new_key[-4:] if len(new_key) >= 8 else "")
        db.add(credential)
        await db.flush()
        row.credential_id = credential.id
        row.credential_ref = None
    elif payload.clear_api_key:
        row.credential_id = None
        row.credential_ref = None
    elif not old:
        row.credential_ref = payload.credential_ref
    elif payload.credential_ref:
        raise HTTPException(
            422, "Clear the stored credential before using an environment reference"
        )
    for key, value in payload.model_dump(
        exclude={"api_key", "clear_api_key", "credential_ref"}
    ).items():
        setattr(row, key, value)
    if payload.clear_api_key and row.provider != "ollama":
        row.is_enabled = False
    if (
        row.is_enabled
        and row.provider != "ollama"
        and not row.credential_id
        and not row.credential_ref
    ):
        raise HTTPException(422, {"code": "api_key_required"})
    row.base_url = base
    row.updated_at = now()
    db.add(row)
    await db.flush()
    if old and payload.clear_api_key:
        await db.delete(old)
    await commit(db)
    return model_view(
        row,
        identity,
        ("••••" + new_key[-4:] if len(new_key) >= 8 else "••••")
        if new_key
        else old.key_hint
        if old and not payload.clear_api_key
        else None,
    )


@router.post("/model-configs", status_code=201)
async def create_model(
    payload: ModelInput, identity: CurrentUser, db: DB, request: Request
):
    return await save_model(payload, identity, db, request)


@router.patch("/model-configs/{resource_id}")
async def update_model(
    resource_id: UUID,
    payload: ModelInput,
    identity: CurrentUser,
    db: DB,
    request: Request,
):
    return await save_model(payload, identity, db, request, resource_id)


@router.delete("/model-configs/{resource_id}", status_code=204)
async def delete_model(resource_id: UUID, identity: CurrentUser, db: DB):
    require_write(identity)
    row = await resource(db, ModelConfig, resource_id, identity, lock=True)
    require_resource_manager(row, identity)
    credential = (
        await db.get(ModelCredential, row.credential_id) if row.credential_id else None
    )
    await db.delete(row)
    await db.flush()
    if credential:
        await db.delete(credential)
    await commit(db)
    return Response(status_code=204)


async def probe_config(payload, identity, db, request, resource_id=None):
    require_write(identity)
    key = (
        payload.api_key
        if payload.api_key and payload.api_key.get_secret_value().strip()
        else None
    )
    base = base_url(payload.provider, payload.base_url)
    reference = None
    if payload.clear_api_key and not key and payload.provider != "ollama":
        raise HTTPException(422, {"code": "api_key_required"})
    if resource_id:
        row = await resource(db, ModelConfig, resource_id, identity)
        require_resource_manager(row, identity)
        if not key:
            if (
                row.provider != payload.provider
                or base_url(row.provider, row.base_url) != base
            ):
                raise HTTPException(409, {"code": "credential_endpoint_changed"})
            key = await model_secret(db, row, identity, request)
            reference = row.credential_ref
    if not key and not reference and payload.provider != "ollama":
        raise HTTPException(422, {"code": "api_key_required"})
    return RuntimeConfig(
        identity.tenant_id,
        str(resource_id or uuid4()),
        payload.provider,
        payload.model,
        base,
        reference,
        payload.temperature if payload.temperature is not None else 0.7,
        payload.max_tokens or 8192,
        api_key=key,
    )


@router.post("/model-configs/discover")
async def discover_new(
    payload: ModelProbe, identity: CurrentUser, db: DB, request: Request
):
    return await discover(await probe_config(payload, identity, db, request))


@router.post("/model-configs/test")
async def test_new(
    payload: ModelInput, identity: CurrentUser, db: DB, request: Request
):
    return await test_connection(await probe_config(payload, identity, db, request))


@router.post("/model-configs/{resource_id}/discover")
async def discover_saved(
    resource_id: UUID,
    payload: ModelProbe,
    identity: CurrentUser,
    db: DB,
    request: Request,
):
    return await discover(
        await probe_config(payload, identity, db, request, resource_id)
    )


@router.post("/model-configs/{resource_id}/test")
async def test_saved(
    resource_id: UUID,
    payload: ModelInput,
    identity: CurrentUser,
    db: DB,
    request: Request,
):
    return await test_connection(
        await probe_config(payload, identity, db, request, resource_id)
    )
