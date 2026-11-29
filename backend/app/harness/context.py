"""Immutable, payload-free identity and server configuration for one execution."""

import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from app.runtime.types import RunRequest


class HarnessConfig(BaseModel):
    """Server-owned limits and optional loop and context tuning."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, hide_input_in_errors=True
    )

    enabled: bool = (
        False  # Optional tuning only. Admission and hard limits always apply.
    )
    denied_tools: tuple[str, ...] = ()
    context_window_tokens: int = Field(default=32768, ge=4096, le=2000000)
    max_tool_result_chars: int = Field(default=16000, ge=512, le=65536)
    disabled_skills: tuple[str, ...] = Field(default=(), max_length=128)
    loop_detection: bool = True
    loop_warn_after: int = Field(default=3, ge=2, le=14)
    loop_deny_after: int = Field(default=5, ge=3, le=15)
    loop_stop_after: int = Field(default=8, ge=4, le=16)
    max_model_attempts: int = Field(default=40, ge=0, le=10000)
    max_tool_calls: int = Field(default=100, ge=0, le=10000)
    max_total_tokens: int | None = Field(default=None, ge=1)
    queue_timeout_s: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    execution_timeout_s: float = Field(default=120.0, gt=0, allow_inf_nan=False)
    cleanup_timeout_s: float = Field(default=5.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def ordered_loop_thresholds(self):
        if not self.loop_warn_after < self.loop_deny_after < self.loop_stop_after:
            raise ValueError("Loop thresholds must satisfy warn < deny < stop")
        return self

    @field_validator("denied_tools", mode="before")
    @classmethod
    def normalize_denied_tools(cls, value):
        # Settings JSON arrays become immutable tuples; element types stay strict.
        return tuple(value) if isinstance(value, list) else value

    @field_validator("disabled_skills", mode="before")
    @classmethod
    def normalize_disabled_skills(cls, value):
        return tuple(value) if isinstance(value, list) else value

    @field_validator("disabled_skills")
    @classmethod
    def validate_disabled_skills(cls, value):
        if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) for name in value):
            raise ValueError("Invalid disabled skill name")
        return tuple(dict.fromkeys(value))


@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: str
    session_id: str
    tenant_id: str | None
    user_id: str | None
    agent_id: str | None
    policy: HarnessConfig
    task_id: str | None = None
    task_generation: int | None = None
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
            task_id=request.task_id,
            task_generation=request.task_generation,
        )

    def matches(self, request: "RunRequest") -> bool:
        config = request.config
        return (
            self.run_id == request.run_id
            and self.session_id == request.session_id
            and self.user_id == request.user_id
            and self.tenant_id == (config.tenant_id if config else None)
            and self.agent_id == (config.agent_id if config else None)
            and self.task_id == request.task_id
            and type(self.task_generation) is type(request.task_generation)
            and self.task_generation == request.task_generation
        )

    def child(self) -> "RunContext":
        """Allocate scope identity without starting a task or another agent loop."""
        return replace(self, scope_id=str(uuid4()), parent_scope_id=self.scope_id)
