# 定义 AgentCore 自己的运行时输入及输出
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4


@dataclass
class RunRequest:
    message: str
    session_id: str
    run_id: str = field(default_factory=lambda: str(uuid4()))


@dataclass
class RunResult:
    content: str

    session_id: str

    tools_used: list[str] = field(default_factory=list)

    usage: dict[str, Any] | None = None

    stop_reason: str | None = None


EventType = Literal[
    "run.started",
    "text.delta",
    "tool.started",
    "tool.completed",
    "tool.failed",
    "run.completed",
    "run.failed",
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
