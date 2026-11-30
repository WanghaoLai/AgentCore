"""MCP registry administration and Agent selection; no raw execution endpoints."""

from uuid import UUID

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field

from app.api.contracts import Input
from app.auth import DB, CurrentUser, require_manager
from app.db.schema import Agent
from app.harness.managers import (
    CustomSkillContent,
    MCPConfigError,
    MCPManager,
    MCPServerSpec,
    SkillName,
    server_view,
)
from app.harness.skills import SkillManager
from app.services.resources import can_manage, require_resource_manager, resource

router = APIRouter(prefix="/api/v1")


class ServerInput(MCPServerSpec):
    expected_revision: int = Field(ge=0)


class MCPSelectionInput(Input):
    expected_revision: int = Field(ge=0, strict=True)
    server_ids: list[UUID] = Field(max_length=8)


async def operation(invoke):
    try:
        return await anyio.to_thread.run_sync(invoke)
    except MCPConfigError as error:
        status = {
            "revision_conflict": 409,
            "unknown_server": 404,
            "invalid_reference": 422,
            "limit": 422,
            "unknown_skill": 404,
            "skill_conflict": 409,
            "invalid_skill_name": 422,
            "incomplete_skill": 422,
            "invalid_skill": 422,
            "skill_too_large": 422,
            "skill_limit": 422,
        }.get(error.code, 503)
        detail = (
            {"code": error.code}
            if status != 503
            and error.code not in {"unknown_server", "invalid_reference", "limit"}
            else "MCP configuration is unavailable"
        )
        raise HTTPException(status, detail) from None
    except (OSError, ValueError):
        raise HTTPException(503, "MCP configuration is unavailable") from None


def manager(request):
    return MCPManager(request.app.state.settings.data_dir)


@router.get("/mcp/servers")
async def servers(request: Request, identity: CurrentUser):
    require_manager(identity)
    document = await operation(lambda: manager(request).read(identity.tenant_id))
    return {
        "revision": document.revision,
        "servers": [server_view(s) for s in document.servers],
    }


async def _save_server(
    payload: ServerInput,
    request: Request,
    identity: CurrentUser,
    server_id: UUID | None = None,
):
    require_manager(identity)
    revision, server = await operation(
        lambda: manager(request).save(
            identity.tenant_id,
            payload.expected_revision,
            MCPServerSpec.model_validate(
                payload.model_dump(exclude={"expected_revision"})
            ),
            server_id.hex if server_id else None,
        )
    )
    return {"revision": revision, "server": server_view(server)}


@router.post("/mcp/servers", status_code=201)
async def save_server(payload: ServerInput, request: Request, identity: CurrentUser):
    return await _save_server(payload, request, identity)


@router.put("/mcp/servers/{server_id}")
async def update_server(
    server_id: UUID, payload: ServerInput, request: Request, identity: CurrentUser
):
    return await _save_server(payload, request, identity, server_id)


@router.delete("/mcp/servers/{server_id}")
async def delete_server(
    server_id: UUID,
    request: Request,
    identity: CurrentUser,
    revision: int = Query(ge=0),
):
    require_manager(identity)
    updated = await operation(
        lambda: manager(request).delete(identity.tenant_id, revision, server_id.hex)
    )
    return {"revision": updated}


@router.get("/agents/{agent_id}/mcp")
async def agent_mcp(agent_id: UUID, request: Request, identity: CurrentUser, db: DB):
    agent = await resource(db, Agent, agent_id, identity)
    document = await operation(lambda: manager(request).read(identity.tenant_id))
    selected = document.selections.get(agent.id, ())
    available = {s.id for s in document.servers if s.enabled}
    return {
        "revision": document.revision,
        "server_ids": list(selected),
        "can_manage": can_manage(agent, identity),
        "configuration_status": (
            "unavailable" if any(s not in available for s in selected) else "configured"
        )
        if selected
        else "unselected",
        "requires_harness": True,
        "servers": [
            {"id": s.id, "name": s.name, "enabled": s.enabled} for s in document.servers
        ],
    }


@router.put("/agents/{agent_id}/mcp")
async def select_agent_mcp(
    agent_id: UUID,
    payload: MCPSelectionInput,
    request: Request,
    identity: CurrentUser,
    db: DB,
):
    agent = await resource(db, Agent, agent_id, identity)
    require_resource_manager(agent, identity)
    updated = await operation(
        lambda: manager(request).select(
            identity.tenant_id,
            agent.id,
            payload.expected_revision,
            tuple(s.hex for s in payload.server_ids),
        )
    )
    return {
        "revision": updated,
        "server_ids": list(dict.fromkeys(s.hex for s in payload.server_ids)),
    }


class SkillPublishInput(Input):
    expected_revision: int = Field(ge=0, strict=True)
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    enabled: bool = Field(default=True, strict=True)


class CustomSkillInput(Input):
    expected_revision: int = Field(ge=0, strict=True)
    content: CustomSkillContent
    publish: bool = Field(default=False, strict=True)


class NewCustomSkillInput(CustomSkillInput):
    name: SkillName


class SkillSelectionInput(Input):
    expected_revision: int = Field(ge=0, strict=True)
    names: list[SkillName] = Field(max_length=16)


class CapabilitySelectionInput(MCPSelectionInput):
    names: list[SkillName] = Field(max_length=16)


class ServerEnabledInput(Input):
    expected_revision: int = Field(ge=0, strict=True)
    enabled: bool = Field(strict=True)


@router.get("/harness/config")
async def harness_config(request: Request, identity: CurrentUser):
    policy = request.app.state.settings.harness
    return {
        # Keep the response key for compatible clients. It reports optional tuning.
        "enabled": policy.enabled,
        "child_agents_enabled": False,
        "limits": policy.model_dump(
            include={
                "max_model_attempts",
                "max_tool_calls",
                "max_total_tokens",
                "execution_timeout_s",
            }
        ),
    }


@router.put("/agents/{agent_id}/capabilities")
async def select_capabilities(
    agent_id: UUID,
    payload: CapabilitySelectionInput,
    request: Request,
    identity: CurrentUser,
    db: DB,
):
    agent = await resource(db, Agent, agent_id, identity)
    require_resource_manager(agent, identity)
    revision = await operation(
        lambda: manager(request).select(
            identity.tenant_id,
            agent.id,
            payload.expected_revision,
            tuple(s.hex for s in payload.server_ids),
            skill_names=payload.names,
        )
    )
    return {"revision": revision}


@router.patch("/mcp/servers/{server_id}")
async def enable_server(
    server_id: UUID,
    payload: ServerEnabledInput,
    request: Request,
    identity: CurrentUser,
):
    require_manager(identity)

    def update():
        store = manager(request)
        current = next(
            (
                s
                for s in store.read(identity.tenant_id).servers
                if s.id == server_id.hex
            ),
            None,
        )
        if current is None:
            raise MCPConfigError("unknown_server")
        return store.save(
            identity.tenant_id,
            payload.expected_revision,
            MCPServerSpec.model_validate(
                {**current.model_dump(exclude={"id"}), "enabled": payload.enabled}
            ),
            current.id,
        )

    revision, server = await operation(update)
    return {"revision": revision, "server": server_view(server)}


@router.get("/skills")
async def skills(request: Request, identity: CurrentUser):
    require_manager(identity)
    store = SkillManager(request.app.state.settings.data_dir)
    document = await operation(lambda: store.store.read(identity.tenant_id))
    catalog = await operation(lambda: store.catalog(document))
    return {
        "revision": document.revision,
        "catalog": catalog,
        "releases": [s.model_dump() for s in document.skills],
    }


@router.get("/skills/custom/{name}")
async def custom_skill(
    name: SkillName, request: Request, response: Response, identity: CurrentUser
):
    require_manager(identity)
    document = await operation(lambda: manager(request).read(identity.tenant_id))
    content = document.custom_skills.get(name)
    if content is None:
        raise HTTPException(404, {"code": "unknown_skill"})
    response.headers["Cache-Control"] = "no-store"
    return {"revision": document.revision, "content": content}


async def _save_custom_skill(request, identity, name, payload, *, create):
    require_manager(identity)
    revision = await operation(
        lambda: SkillManager(request.app.state.settings.data_dir).save_custom(
            identity.tenant_id,
            payload.expected_revision,
            name,
            payload.content,
            create=create,
            publish=payload.publish,
        )
    )
    return {"revision": revision, "name": name}


@router.post("/skills/custom", status_code=201)
async def create_custom_skill(
    payload: NewCustomSkillInput, request: Request, identity: CurrentUser
):
    return await _save_custom_skill(
        request, identity, payload.name, payload, create=True
    )


@router.put("/skills/custom/{name}")
async def update_custom_skill(
    name: SkillName, payload: CustomSkillInput, request: Request, identity: CurrentUser
):
    return await _save_custom_skill(request, identity, name, payload, create=False)


@router.post("/skills/publish")
async def publish_skill(
    payload: SkillPublishInput, request: Request, identity: CurrentUser
):
    require_manager(identity)
    updated, release = await operation(
        lambda: SkillManager(request.app.state.settings.data_dir).publish(
            identity.tenant_id, payload.expected_revision, payload.name, payload.enabled
        )
    )
    return {"revision": updated, "release": release.model_dump()}


@router.get("/agents/{agent_id}/skills")
async def agent_skills(agent_id: UUID, request: Request, identity: CurrentUser, db: DB):
    agent = await resource(db, Agent, agent_id, identity)
    store = SkillManager(request.app.state.settings.data_dir)
    document = await operation(lambda: store.store.read(identity.tenant_id))
    entries = await operation(
        lambda: store.view(
            identity.tenant_id,
            agent.id,
            document,
            request.app.state.settings.harness.disabled_skills,
        )
    )
    return {
        "revision": document.revision,
        "names": list(document.skill_selections.get(agent.id, ())),
        "skills": entries,
        "can_manage": can_manage(agent, identity),
        "requires_harness": True,
    }


@router.put("/agents/{agent_id}/skills")
async def select_agent_skills(
    agent_id: UUID,
    payload: SkillSelectionInput,
    request: Request,
    identity: CurrentUser,
    db: DB,
):
    agent = await resource(db, Agent, agent_id, identity)
    require_resource_manager(agent, identity)
    updated = await operation(
        lambda: SkillManager(request.app.state.settings.data_dir).select(
            identity.tenant_id, agent.id, payload.expected_revision, payload.names
        )
    )
    return {"revision": updated, "names": list(dict.fromkeys(payload.names))}
