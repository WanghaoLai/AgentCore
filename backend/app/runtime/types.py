# 定义 AgentCore 自己的运行时输入及输出
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import SecretStr

if TYPE_CHECKING:
    from app.tasks.knowledge import TaskKnowledge


@dataclass(frozen=True)
class RuntimeConfig:
    tenant_id: str
    agent_id: str
    provider: str
    model: str
    base_url: str | None = None
    credential_ref: str | None = None
    temperature: float = 0.7
    max_tokens: int = 8192
    system_prompt: str = ""
    api_key: SecretStr | None = field(default=None, repr=False, compare=False)
    stateless_model_requests: bool = False


@dataclass(frozen=True, slots=True)
class HistoryMessage:
    role: Literal["user", "assistant"]
    content: str = field(repr=False)


@dataclass(frozen=True)
class RunRequest:
    message: str
    session_id: str
    run_id: str = field(default_factory=lambda: str(uuid4()))
    config: RuntimeConfig | None = None
    user_id: str | None = field(default=None, repr=False)
    visible_history: tuple[HistoryMessage, ...] = field(default=(), repr=False)
    task_id: str | None = None
    task_generation: int | None = None
    model_admission: Callable[[], Awaitable[None]] | None = field(
        default=None, repr=False, compare=False
    )
    native_turn_persisted: Callable[[], Awaitable[None]] | None = field(
        default=None, repr=False, compare=False
    )
    task_knowledge: "TaskKnowledge | None" = field(
        default=None, repr=False, compare=False
    )
    tool_execution: Callable[..., Awaitable[object]] | None = field(
        default=None, repr=False, compare=False
    )
    chat_admission: Callable[[], Awaitable[None]] | None = field(
        default=None, repr=False, compare=False
    )
    task_run_id: str | None = None
    step_execution_id: str | None = None
    model_execution: Callable[..., Awaitable[object]] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass
class RunResult:
    content: str

    session_id: str

    tools_used: list[str] = field(default_factory=list)

    usage: dict[str, Any] | None = None

    stop_reason: str | None = None
    run_id: str | None = None
    trace_id: str | None = None


EventType = Literal[
    "run.started",
    "text.delta",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "run.completed",
    "run.failed",
    "harness.decision",
    "harness.warning",
    "budget.updated",
]


@dataclass(frozen=True)
class RunEvent:
    """AgentCore public contract. SDK objects must never cross this boundary."""

    type: EventType
    run_id: str
    session_id: str
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def failed(cls, request: RunRequest) -> "RunEvent":
        return cls(
            "run.failed",
            request.run_id,
            request.session_id,
            {
                "code": "agent_execution_failed",
                "message": "Agent execution failed",
            },
        )

    @classmethod
    def command_denied(cls, request: RunRequest) -> "RunEvent":
        return cls(
            "run.failed",
            request.run_id,
            request.session_id,
            {
                "code": "command_not_available",
                "message": "Native commands are not available",
            },
        )

    @classmethod
    def stopped(cls, request: RunRequest, reason: str) -> "RunEvent":
        messages = {
            "loop_detected": "Execution stopped after repeated tool outcomes",
            "budget_exceeded": "Execution budget exceeded",
            "deadline_exceeded": "Execution deadline exceeded",
            "usage_unavailable": "Model usage is unavailable for budget enforcement",
            "queue_timeout": "Execution queue wait timed out",
            "cleanup_timeout": "Execution cleanup did not finish in time",
            "worker_unavailable": "Execution worker is unavailable",
        }
        if reason not in messages:
            return cls.failed(request)
        return cls(
            "run.failed",
            request.run_id,
            request.session_id,
            {"code": reason, "stop_reason": reason, "message": messages[reason]},
        )
