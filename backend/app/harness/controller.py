"""Execution bookkeeping, independent of SDK objects, transport and telemetry."""

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock
from time import monotonic

from app.harness.budget import BudgetLedger, BudgetSnapshot
from app.harness.context import RunContext
from app.harness.loops import LoopDetector, LoopSnapshot
from app.harness.progress import RunProgress
from app.harness.resources import RunResources


class RunState(StrEnum):
    CREATED = "created"
    QUEUED = "queued"
    RUNNING = "running"
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StopReason(StrEnum):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    SOURCE_CLOSED = "source_closed"
    SETUP_FAILED = "setup_failed"
    EXECUTION_FAILED = "execution_failed"
    STREAM_INCOMPLETE = "stream_incomplete"
    CLEANUP_FAILED = "cleanup_failed"
    POLICY_DENIED = "policy_denied"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    USAGE_UNAVAILABLE = "usage_unavailable"
    QUEUE_TIMEOUT = "queue_timeout"
    CLEANUP_TIMEOUT = "cleanup_timeout"
    WORKER_UNAVAILABLE = "worker_unavailable"
    LOOP_DETECTED = "loop_detected"


class LifecyclePhase(StrEnum):
    BEFORE_RUN = "before_run"
    BEFORE_ITERATION = "before_iteration"
    MODEL_REQUEST = "model_request"
    BEFORE_TOOLS = "before_tools"
    TOOL_ATTEMPT = "tool_attempt"
    TOOL_SUCCESS = "tool_success"
    TOOL_ERROR = "tool_error"
    AFTER_ITERATION = "after_iteration"
    AFTER_RUN = "after_run"
    RUN_ERROR = "run_error"
    RUN_CANCELLED = "run_cancelled"
    FINALLY = "finally"


@dataclass(frozen=True, slots=True)
class LifecycleRecord:
    sequence: int
    phase: LifecyclePhase
    scope_id: str
    iteration: int | None


@dataclass(frozen=True, slots=True)
class LifecycleSnapshot:
    records: tuple[LifecycleRecord, ...]
    counts: tuple[tuple[LifecyclePhase, int], ...]
    dropped: int
    observer_failures: int

    def count(self, phase: LifecyclePhase) -> int:
        return dict(self.counts).get(phase, 0)


@dataclass(frozen=True, slots=True)
class RunOutcome:
    state: RunState
    reason: StopReason
    native_stop_reason: str | None


@dataclass(frozen=True, slots=True)
class MCPConnectionSnapshot:
    configured: int = 0
    connected: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    context: RunContext
    state: RunState
    created_at: float
    queued_at: float | None
    started_at: float | None
    stopping_at: float | None
    finished_at: float | None
    outcome: RunOutcome | None
    cleanup_failed: bool
    lifecycle: LifecycleSnapshot
    budget: BudgetSnapshot
    stop_reason: StopReason | None
    loops: LoopSnapshot
    mcp: MCPConnectionSnapshot


# The binding is per Task; the root controller is explicitly shared by child
# scopes. No token may remain active across an async generator's yield.
_CURRENT: ContextVar[tuple["RunController", RunContext] | None] = ContextVar(
    "agentcore_run", default=None
)


def current_run_context() -> RunContext | None:
    binding = _CURRENT.get()
    return binding[1] if binding is not None else None


def current_run_controller() -> "RunController | None":
    binding = _CURRENT.get()
    return binding[0] if binding is not None else None


class RunController:
    """One root run's state, with immutable snapshots and first-stop-wins semantics.

    State methods contain no awaits and hold a short lock, including for SDK
    callbacks that arrive through a copied context in a worker thread. Recording
    a stop is bookkeeping here, not a cancellation or enforcement mechanism.
    """

    def __init__(self, context: RunContext, *, clock: Callable[[], float] = monotonic):
        self._context = context
        self._clock = clock
        self.budget = BudgetLedger(context.policy, clock=clock)
        self.resources = RunResources(self)
        self.loops = LoopDetector(context.policy, clock=clock)
        self.progress = RunProgress(context)
        self._lock = Lock()
        self._state = RunState.CREATED
        self._created_at = clock()
        self._queued_at: float | None = None
        self._started_at: float | None = None
        self._stopping_at: float | None = None
        self._finished_at: float | None = None
        self._stop_reason: StopReason | None = None
        self._native_stop_reason: str | None = None
        self._result_completed = False
        self._outcome: RunOutcome | None = None
        self._cleanup_failed = False
        self._lifecycle: deque[LifecycleRecord] = deque(maxlen=128)
        self._lifecycle_counts: dict[LifecyclePhase, int] = {}
        self._lifecycle_sequence = 0
        self._observer_failures = 0
        self._mcp = MCPConnectionSnapshot()

    @property
    def context(self) -> RunContext:
        return self._context

    def queue(self) -> None:
        with self._lock:
            if self._state == RunState.QUEUED:
                return
            if self._state != RunState.CREATED:
                raise RuntimeError("Run cannot enter the queue from its current state")
            self._state = RunState.QUEUED
            self._queued_at = self._clock()
            self.budget.queue(self._queued_at)

    def start(self) -> None:
        with self._lock:
            if self._state != RunState.QUEUED:
                raise RuntimeError("Only a queued run can start")
            self._state = RunState.RUNNING
            self._started_at = self._clock()
            self.budget.start(self._started_at)
        self.progress_fact("budget", self.budget.snapshot())

    def progress_fact(self, method, *args):
        try:
            return getattr(self.progress, method)(*args)
        except Exception:  # noqa: BLE001 - UI observation never determines execution.
            self.record_observer_failure()
            return None

    def record_result(self, native_stop_reason: str | None) -> None:
        with self._lock:
            if self._state != RunState.RUNNING:
                raise RuntimeError("Only a running execution can report a result")
            self._result_completed = True
            self._native_stop_reason = native_stop_reason

    def record_stop(self, reason: StopReason) -> None:
        if not isinstance(reason, StopReason) or reason == StopReason.COMPLETED:
            raise ValueError("A stop requires a non-success reason")
        with self._lock:
            if self._outcome is not None:
                return
            if reason in {StopReason.CLEANUP_FAILED, StopReason.CLEANUP_TIMEOUT}:
                self._cleanup_failed = True
            if self._stop_reason is not None:
                return
            self._stop_reason = reason
            self._begin_stopping()

    def _begin_stopping(self) -> None:
        if self._state != RunState.STOPPING:
            self._state = RunState.STOPPING
            self._stopping_at = self._clock()

    def begin_cleanup(self) -> None:
        with self._lock:
            if self._outcome is None:
                self._begin_stopping()

    def finish(self) -> RunOutcome:
        """The resource owner calls this after cleanup, never an observation Hook."""
        with self._lock:
            if self._outcome is not None:
                return self._outcome
            self._begin_stopping()
            reason = self._stop_reason or (
                StopReason.COMPLETED
                if self._result_completed
                else StopReason.SOURCE_CLOSED
            )
            if reason == StopReason.COMPLETED:
                state = RunState.COMPLETED
            elif reason in {StopReason.CANCELLED, StopReason.SOURCE_CLOSED}:
                state = RunState.CANCELLED
            else:
                state = RunState.FAILED
            self._state = state
            self._finished_at = self._clock()
            self.budget.close()
            self.loops.close()
            self._outcome = RunOutcome(state, reason, self._native_stop_reason)
            outcome = self._outcome
        self.progress_fact("settle_requests", "state")
        self.progress_fact("budget", self.budget.snapshot())
        self.progress_fact("close")
        return outcome

    def snapshot(self) -> RunSnapshot:
        with self._lock:
            return RunSnapshot(
                self.context,
                self._state,
                self._created_at,
                self._queued_at,
                self._started_at,
                self._stopping_at,
                self._finished_at,
                self._outcome,
                self._cleanup_failed,
                LifecycleSnapshot(
                    tuple(self._lifecycle),
                    tuple(
                        (phase, self._lifecycle_counts[phase])
                        for phase in LifecyclePhase
                        if phase in self._lifecycle_counts
                    ),
                    self._lifecycle_sequence - len(self._lifecycle),
                    self._observer_failures,
                ),
                self.budget.snapshot(),
                self._stop_reason,
                self.loops.snapshot(),
                self._mcp,
            )

    def record_mcp_status(self, configured: int, connected: int, failed: int) -> None:
        if (
            any(
                type(n) is not int or n < 0 or n > 8
                for n in (configured, connected, failed)
            )
            or connected + failed != configured
        ):
            raise ValueError("Invalid MCP readiness status")
        with self._lock:
            if self._outcome is None:
                self._mcp = MCPConnectionSnapshot(configured, connected, failed)

    def observe(self, phase: LifecyclePhase, iteration: int | None = None) -> None:
        """Record bounded native lifecycle facts, never SDK payloads or IDs."""
        if not isinstance(phase, LifecyclePhase):
            raise TypeError("Unknown lifecycle phase")
        if iteration is not None and (type(iteration) is not int or iteration < 0):
            raise ValueError("Iteration must be a non-negative integer")
        binding = _CURRENT.get()
        if binding is None or binding[0] is not self:
            raise RuntimeError("Lifecycle observation has no matching run binding")
        with self._lock:
            if self._outcome is not None:
                return
            self._lifecycle_sequence += 1
            self._lifecycle_counts[phase] = self._lifecycle_counts.get(phase, 0) + 1
            self._lifecycle.append(
                LifecycleRecord(
                    self._lifecycle_sequence, phase, binding[1].scope_id, iteration
                )
            )

    def record_observer_failure(self) -> None:
        with self._lock:
            if self._outcome is None:
                self._observer_failures += 1

    @contextmanager
    def activate(self, context: RunContext | None = None) -> Iterator[RunContext]:
        scope = context or self.context
        if (
            scope.run_id != self.context.run_id
            or scope.session_id != self.context.session_id
            or scope.tenant_id != self.context.tenant_id
            or scope.user_id != self.context.user_id
            or scope.agent_id != self.context.agent_id
            or scope.task_id != self.context.task_id
            or type(scope.task_generation) is not type(self.context.task_generation)
            or scope.task_generation != self.context.task_generation
            or scope.policy != self.context.policy
        ):
            raise ValueError("Scope does not belong to this run")
        token = _CURRENT.set((self, scope))
        try:
            yield scope
        finally:
            _CURRENT.reset(token)
