"""Bound waits without abandoning ownership or crossing generator task scopes."""

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import TYPE_CHECKING, TypeVar

from app.harness.budget import BudgetLimitError

if TYPE_CHECKING:
    from app.harness.controller import RunController

T = TypeVar("T")


class CleanupTimeoutError(RuntimeError):
    reason = "cleanup_timeout"

    def __init__(self):
        super().__init__("Execution cleanup did not finish in time")


class WorkerUnavailable(RuntimeError):
    reason = "worker_unavailable"

    def __init__(self):
        super().__init__("Execution worker is unavailable")


class RunResources:
    def __init__(self, controller: "RunController"):
        self.controller = controller
        self._tasks: dict[asyncio.Task, bool] = {}
        self._resources: list[object] = []
        self._cleanup_deadline: float | None = None

    def retain(self, resource: object) -> None:
        self._resources.append(resource)

    @property
    def pending(self) -> int:
        return sum(not task.done() for task in self._tasks)

    def release(self) -> None:
        if self.pending:
            raise RuntimeError("Pending execution still owns resources")
        self._resources.clear()

    def _finished(self, task):
        self._tasks.pop(task, None)
        if not task.cancelled():
            task.exception()  # Consume late errors without logging private details.

    def _cleanup_remaining(self) -> float:
        if self._cleanup_deadline is None:
            self._cleanup_deadline = (
                monotonic() + self.controller.context.policy.cleanup_timeout_s
            )
        return max(0.0, self._cleanup_deadline - monotonic())

    def _cleanup_expired(self):
        from app.harness.controller import StopReason

        self.controller.record_stop(StopReason.CLEANUP_TIMEOUT)
        raise CleanupTimeoutError()

    async def execute(self, operation: Callable[[], Awaitable[T]]) -> T:
        return await self._wait(operation, cleanup=False)

    async def _wait(self, operation, *, cleanup):
        from app.harness.controller import StopReason

        try:
            remaining = (
                self._cleanup_remaining()
                if cleanup
                else self.controller.budget.remaining()
            )
        except BudgetLimitError as error:
            self.controller.record_stop(StopReason(error.reason))
            raise
        if remaining <= 0:
            self._cleanup_expired()

        async def invoke():
            return await operation()

        task = asyncio.create_task(invoke())
        self._tasks[task] = cleanup
        task.add_done_callback(self._finished)
        while True:
            try:
                done, _ = await asyncio.wait({task}, timeout=remaining)
                break
            except asyncio.CancelledError:
                self.controller.record_stop(StopReason.CANCELLED)
                if not cleanup:
                    task.cancel()
                    raise
                # Repeated cancellation cannot reset the cleanup deadline.
                remaining = self._cleanup_remaining()
                if remaining <= 0:
                    task.cancel()
                    self._cleanup_expired()
        if not done:
            if not cleanup:
                self.controller.record_stop(StopReason.DEADLINE_EXCEEDED)
            task.cancel()
            if cleanup:
                self._cleanup_expired()
            raise BudgetLimitError("deadline_exceeded")
        return task.result()

    async def cleanup(self, operation: Callable[[], Awaitable[T]]) -> T:
        # First stop and join owned execution, then close resources. Native SDK
        # and Loop close may wait indefinitely; those waits share this deadline.
        active = {
            task
            for task, cleanup in self._tasks.items()
            if not cleanup and not task.done()
        }
        for task in active:
            task.cancel()
        if active:

            async def drain():
                await asyncio.gather(*active, return_exceptions=True)

            await self._wait(drain, cleanup=True)
        return await self._wait(operation, cleanup=True)
