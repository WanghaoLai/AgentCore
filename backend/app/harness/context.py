"""Immutable, payload-free identity and server configuration for one execution."""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator

if TYPE_CHECKING:
    from app.runtime.types import RunRequest


class HarnessConfig(BaseModel):
    """Server-owned implemented capabilities; request bodies cannot override them."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, hide_input_in_errors=True
    )

    enabled: bool = False
    denied_tools: tuple[str, ...] = ()

    @field_validator("denied_tools", mode="before")
    @classmethod
    def normalize_denied_tools(cls, value):
        # Settings JSON arrays become immutable tuples; element types stay strict.
        return tuple(value) if isinstance(value, list) else value


@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: str
    session_id: str
    tenant_id: str | None
    user_id: str | None
    agent_id: str | None
    policy: HarnessConfig
    scope_id: str = field(default_factory=lambda: str(uuid4()))
    parent_scope_id: str | None = None

    @classmethod
    def from_request(cls, request: "RunRequest", policy: HarnessConfig) -> "RunContext":
        # Copy only identifiers. Never retain the request, prompt, credentials,
        # provider settings, ORM objects or mutable message/metadata dictionaries.
        return cls(
            run_id=request.run_id,
            session_id=request.session_id,
            tenant_id=request.config.tenant_id if request.config else None,
            user_id=request.user_id,
            agent_id=request.config.agent_id if request.config else None,
            policy=policy.model_copy(),
        )

    def child(self) -> "RunContext":
        """Allocate scope identity without starting a task or another agent loop."""
        return replace(self, scope_id=str(uuid4()), parent_scope_id=self.scope_id)
