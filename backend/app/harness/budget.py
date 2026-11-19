"""Root-run reservations and usage facts; independent of SDK objects and spans."""

from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from app.harness.context import HarnessConfig


class BudgetLimitError(RuntimeError):
    def __init__(self, reason: str):
        super().__init__("Execution stopped by configured limits")
        self.reason = reason


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    model_attempts: int
    tool_calls: int
    active_reservations: int
    reserved_tokens: int
    reported_tokens: int
    estimated_tokens: int
    unknown_usage_calls: int
    total_tokens: int | None
    execution_deadline: float | None


class BudgetLedger:
    def __init__(
        self, policy: HarnessConfig, *, clock: Callable[[], float] = monotonic
    ):
        self.policy = policy
        self.clock = clock
        self._lock = Lock()
        self._queued_at: float | None = None
        self._deadline: float | None = None
        self._closed = False
        self._sequence = 0
        self._active: dict[int, tuple[str, int]] = {}
        self._models = self._tools = self._reported = self._estimated = (
            self._unknown
        ) = 0

    def queue(self, at: float) -> None:
        self._queued_at = at

    def start(self, at: float) -> None:
        self._deadline = at + self.policy.execution_timeout_s

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def queue_remaining(self) -> float:
        return (
            max(0.0, self.policy.queue_timeout_s - (self.clock() - self._queued_at))
            if self._queued_at is not None
            else self.policy.queue_timeout_s
        )

    def remaining(self) -> float:
        if self._deadline is None or self._closed:
            raise BudgetLimitError("execution_failed")
        remaining = self._deadline - self.clock()
        if remaining <= 0:
            raise BudgetLimitError("deadline_exceeded")
        return remaining

    def reserve(
        self, kind: str, *, input_tokens: int | None = None, max_output: int = 0
    ) -> tuple[int, int]:
        with self._lock:
            self.remaining()
            if kind not in {"model", "tool"}:
                raise ValueError("Unknown reservation kind")
            if (kind == "model" and self._models >= self.policy.max_model_attempts) or (
                kind == "tool" and self._tools >= self.policy.max_tool_calls
            ):
                raise BudgetLimitError("budget_exceeded")
            reserved = 0
            output = max_output
            if kind == "model" and self.policy.max_total_tokens is not None:
                if (
                    self._unknown
                    or type(input_tokens) is not int
                    or input_tokens <= 0
                    or type(max_output) is not int
                    or max_output <= 0
                ):
                    raise BudgetLimitError("usage_unavailable")
                available = (
                    self.policy.max_total_tokens
                    - self._reported
                    - self._estimated
                    - sum(value[1] for value in self._active.values())
                )
                output = min(max_output, available - input_tokens)
                if output <= 0:
                    raise BudgetLimitError("budget_exceeded")
                reserved = input_tokens + output
            self._sequence += 1
            self._active[self._sequence] = (kind, reserved)
            if kind == "model":
                self._models += 1
            else:
                self._tools += 1
            return self._sequence, output

    def settle(
        self,
        reservation: int,
        *,
        reported: int | None = None,
        estimated: int | None = None,
    ) -> None:
        with self._lock:
            entry = self._active.pop(reservation, None)
            if entry is None:
                return
            if entry[0] == "model":
                if (
                    type(reported) is int
                    and type(estimated) is int
                    and reported >= 0
                    and estimated >= 0
                    and reported + estimated > 0
                ):
                    self._reported += reported
                    self._estimated += estimated
                else:
                    self._unknown += 1

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            return BudgetSnapshot(
                self._models,
                self._tools,
                len(self._active),
                sum(value[1] for value in self._active.values()),
                self._reported,
                self._estimated,
                self._unknown,
                None
                if self._unknown
                or any(kind == "model" for kind, _ in self._active.values())
                else self._reported + self._estimated,
                self._deadline,
            )
