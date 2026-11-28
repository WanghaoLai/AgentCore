"""Resolve an authorized Agent and its current model for either execution mode."""

from fastapi import HTTPException

from app.db.schema import Agent, ModelConfig
from app.runtime.configured import resolved_key
from app.runtime.types import RuntimeConfig
from app.services.resources import resource


async def agent_runtime_config(db, identity, agent_id, model_key):
    agent = await resource(db, Agent, agent_id, identity)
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
        api_key=await model_key(db, model, identity),
    )
    try:
        key = resolved_key(config)
    except ValueError:
        raise HTTPException(409, "Model credentials need local configuration") from None
    return agent, model, config, key
