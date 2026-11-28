"""State transitions shared by task writers."""

from dataclasses import dataclass
from enum import StrEnum


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    NEEDS_REVIEW = "needs_review"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    INTERRUPTED = "interrupted"


class TaskAction(StrEnum):
    CLAIM = "claim"
    CANCEL = "cancel"
    TIMEOUT = "timeout"
    SUCCEED = "succeed"
    FAIL = "fail"
    REVIEW_FAILURE = "review_failure"
    STOPPED = "stopped"
    INTERRUPT = "interrupt"
    RETRY = "retry"
    CLOSE = "close"


class TaskReason(StrEnum):
    USER_CANCELLED = "user_cancelled"
    QUEUE_TIMEOUT = "queue_timeout"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    EXECUTION_FAILED = "execution_failed"
    RETRYABLE_FAILURE = "retryable_failure"
    LEASE_EXPIRED = "lease_expired"
    CLEANUP_TIMEOUT = "cleanup_timeout"
    TOOL_EFFECT_UNKNOWN = "tool_effect_unknown"
    CHECKPOINT_UNAVAILABLE = "checkpoint_unavailable"
    WORKER_SHUTDOWN = "worker_shutdown"


class TaskConflict(RuntimeError):
    """The requested change no longer applies to the current execution."""


class ToolOutcomeUnresolved(TaskConflict):
    """Run settlement requires review of a tool outcome."""


TASK_TERMINAL = frozenset(
    {
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.TIMED_OUT,
    }
)
RUN_TERMINAL = frozenset(
    {RunStatus(status) for status in TASK_TERMINAL} | {RunStatus.INTERRUPTED}
)
_INTERRUPT_REASONS = frozenset(
    {
        TaskReason.LEASE_EXPIRED,
        TaskReason.CLEANUP_TIMEOUT,
        TaskReason.TOOL_EFFECT_UNKNOWN,
        TaskReason.CHECKPOINT_UNAVAILABLE,
        TaskReason.WORKER_SHUTDOWN,
    }
)
_STOP_REASONS = {
    TaskReason.USER_CANCELLED: TaskStatus.CANCELLED,
    TaskReason.QUEUE_TIMEOUT: TaskStatus.TIMED_OUT,
    TaskReason.DEADLINE_EXCEEDED: TaskStatus.TIMED_OUT,
}
_CURRENT_RUN_STATES = {
    TaskStatus.QUEUED: {RunStatus.QUEUED},
    TaskStatus.RUNNING: {RunStatus.RUNNING},
    TaskStatus.CANCELLING: {RunStatus.CANCELLING},
    TaskStatus.NEEDS_REVIEW: {RunStatus.FAILED, RunStatus.INTERRUPTED},
}


@dataclass(frozen=True, slots=True)
class Transition:
    task: TaskStatus
    run: RunStatus
    event: str
    reason: TaskReason | None = None
    stop_intent: TaskReason | None = None


_TRANSITIONS = {
    (TaskStatus.QUEUED, TaskAction.CLAIM): Transition(
        TaskStatus.RUNNING, RunStatus.RUNNING, "task.claimed"
    ),
    (TaskStatus.QUEUED, TaskAction.CANCEL): Transition(
        TaskStatus.CANCELLED,
        RunStatus.CANCELLED,
        "task.cancelled",
        TaskReason.USER_CANCELLED,
        TaskReason.USER_CANCELLED,
    ),
    (TaskStatus.QUEUED, TaskAction.TIMEOUT): Transition(
        TaskStatus.TIMED_OUT,
        RunStatus.TIMED_OUT,
        "task.timed_out",
        TaskReason.QUEUE_TIMEOUT,
        TaskReason.QUEUE_TIMEOUT,
    ),
    (TaskStatus.RUNNING, TaskAction.CANCEL): Transition(
        TaskStatus.CANCELLING,
        RunStatus.CANCELLING,
        "task.cancellation_requested",
        TaskReason.USER_CANCELLED,
        TaskReason.USER_CANCELLED,
    ),
    (TaskStatus.RUNNING, TaskAction.TIMEOUT): Transition(
        TaskStatus.CANCELLING,
        RunStatus.CANCELLING,
        "task.timeout_requested",
        TaskReason.DEADLINE_EXCEEDED,
        TaskReason.DEADLINE_EXCEEDED,
    ),
    (TaskStatus.RUNNING, TaskAction.SUCCEED): Transition(
        TaskStatus.SUCCEEDED, RunStatus.SUCCEEDED, "task.succeeded"
    ),
    (TaskStatus.RUNNING, TaskAction.FAIL): Transition(
        TaskStatus.FAILED, RunStatus.FAILED, "task.failed", TaskReason.EXECUTION_FAILED
    ),
    (TaskStatus.RUNNING, TaskAction.REVIEW_FAILURE): Transition(
        TaskStatus.NEEDS_REVIEW,
        RunStatus.FAILED,
        "task.needs_review",
        TaskReason.RETRYABLE_FAILURE,
    ),
}


def decide_transition(
    task: TaskStatus,
    run: RunStatus,
    action: TaskAction,
    *,
    stop_intent: TaskReason | None = None,
    interrupt_reason: TaskReason | None = None,
) -> Transition:
    if run not in _CURRENT_RUN_STATES.get(task, ()):
        raise TaskConflict("Task and Run do not accept this change")
    if (
        (stop_intent is not None and stop_intent not in _STOP_REASONS)
        or (task == TaskStatus.CANCELLING and stop_intent is None)
        or (task in {TaskStatus.QUEUED, TaskStatus.RUNNING} and stop_intent is not None)
        or (action != TaskAction.INTERRUPT and interrupt_reason is not None)
    ):
        raise TaskConflict("Invalid task stop reason")

    transition = _TRANSITIONS.get((task, action))
    if transition is not None:
        return transition
    if action == TaskAction.INTERRUPT and task in {
        TaskStatus.RUNNING,
        TaskStatus.CANCELLING,
    }:
        if interrupt_reason not in _INTERRUPT_REASONS:
            raise TaskConflict("Invalid interruption reason")
        return Transition(
            TaskStatus.NEEDS_REVIEW,
            RunStatus.INTERRUPTED,
            "task.needs_review",
            interrupt_reason,
            stop_intent,
        )
    if action == TaskAction.STOPPED and task == TaskStatus.CANCELLING:
        status = _STOP_REASONS[stop_intent]
        return Transition(
            status, RunStatus(status), f"task.{status}", stop_intent, stop_intent
        )
    if (
        action == TaskAction.RETRY
        and task == TaskStatus.NEEDS_REVIEW
        and stop_intent is None
    ):
        return Transition(TaskStatus.QUEUED, RunStatus.QUEUED, "task.retry_queued")
    if action == TaskAction.CLOSE and task == TaskStatus.NEEDS_REVIEW:
        return Transition(
            _STOP_REASONS.get(stop_intent, TaskStatus.FAILED),
            run,
            "task.review_closed",
            stop_intent,
            stop_intent,
        )
    raise TaskConflict("Action is unavailable in the current state")
