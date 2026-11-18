from collections.abc import AsyncIterator
from typing import Protocol

from app.runtime.types import RunEvent, RunRequest, RunResult


class AgentRuntime(Protocol):
    async def run(self, request: RunRequest) -> RunResult: ...

    def stream(self, request: RunRequest) -> AsyncIterator[RunEvent]: ...
