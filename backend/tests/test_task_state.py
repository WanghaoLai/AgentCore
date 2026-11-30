from itertools import product

import pytest
from app.tasks.state import (
    RUN_TERMINAL,
    TASK_TERMINAL,
    RunStatus,
    TaskAction,
    TaskConflict,
    TaskReason,
    TaskStatus,
    decide_transition,
)

ALLOWED = {
    ("queued", "queued", "claim"): ("running", "running", None),
    ("queued", "queued", "cancel"): ("cancelled", "cancelled", "user_cancelled"),
    ("queued", "queued", "timeout"): ("timed_out", "timed_out", "queue_timeout"),
    ("running", "running", "cancel"): ("cancelling", "cancelling", "user_cancelled"),
    ("running", "running", "timeout"): (
        "cancelling",
        "cancelling",
        "deadline_exceeded",
    ),
    ("running", "running", "succeed"): ("succeeded", "succeeded", None),
    ("running", "running", "fail"): ("failed", "failed", "execution_failed"),
    ("running", "running", "review_failure"): (
        "needs_review",
        "failed",
        "retryable_failure",
    ),
    ("running", "running", "interrupt"): (
        "needs_review",
        "interrupted",
        "lease_expired",
    ),
    ("cancelling", "cancelling", "interrupt"): (
        "needs_review",
        "interrupted",
        "lease_expired",
    ),
    ("cancelling", "cancelling", "stopped"): (
        "cancelled",
        "cancelled",
        "user_cancelled",
    ),
    ("needs_review", "failed", "retry"): ("queued", "queued", None),
    ("needs_review", "interrupted", "retry"): ("queued", "queued", None),
    ("needs_review", "failed", "close"): ("failed", "failed", None),
    ("needs_review", "interrupted", "close"): ("failed", "interrupted", None),
}


@pytest.mark.parametrize("task", TaskStatus)
def test_state_matrix(task):
    for run, action in product(RunStatus, TaskAction):
        expected = ALLOWED.get((task, run, action))
        kwargs = {}
        if task == TaskStatus.CANCELLING:
            kwargs["stop_intent"] = TaskReason.USER_CANCELLED
        if action == TaskAction.INTERRUPT:
            kwargs["interrupt_reason"] = TaskReason.LEASE_EXPIRED
        if expected is None:
            with pytest.raises(TaskConflict):
                decide_transition(task, run, action, **kwargs)
        else:
            decision = decide_transition(task, run, action, **kwargs)
            assert (decision.task, decision.run, decision.reason) == expected
            assert decision.event.startswith("task.")
    assert TASK_TERMINAL == {"succeeded", "failed", "cancelled", "timed_out"}
    assert RUN_TERMINAL == TASK_TERMINAL | {"interrupted"}


@pytest.mark.parametrize(
    ("stop_intent", "expected"),
    [
        (TaskReason.USER_CANCELLED, TaskStatus.CANCELLED),
        (TaskReason.DEADLINE_EXCEEDED, TaskStatus.TIMED_OUT),
    ],
)
def test_interruption_preserves_first_stop_intent(stop_intent, expected):
    stopped = decide_transition(
        TaskStatus.CANCELLING,
        RunStatus.CANCELLING,
        TaskAction.STOPPED,
        stop_intent=stop_intent,
    )
    assert (stopped.task, stopped.run, stopped.reason) == (
        expected,
        expected,
        stop_intent,
    )
    interrupted = decide_transition(
        TaskStatus.CANCELLING,
        RunStatus.CANCELLING,
        TaskAction.INTERRUPT,
        stop_intent=stop_intent,
        interrupt_reason=TaskReason.TOOL_EFFECT_UNKNOWN,
    )
    assert interrupted.reason == TaskReason.TOOL_EFFECT_UNKNOWN
    assert interrupted.stop_intent == stop_intent
    with pytest.raises(TaskConflict):
        decide_transition(
            interrupted.task, interrupted.run, TaskAction.RETRY, stop_intent=stop_intent
        )
    closed = decide_transition(
        interrupted.task, interrupted.run, TaskAction.CLOSE, stop_intent=stop_intent
    )
    assert (closed.task, closed.run, closed.stop_intent) == (
        expected,
        RunStatus.INTERRUPTED,
        stop_intent,
    )


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        (TaskAction.INTERRUPT, None),
        (TaskAction.INTERRUPT, TaskReason.USER_CANCELLED),
        (TaskAction.SUCCEED, TaskReason.LEASE_EXPIRED),
    ],
)
def test_rejects_missing_or_unexpected_interruption_reason(action, reason):
    with pytest.raises(TaskConflict):
        decide_transition(
            TaskStatus.RUNNING, RunStatus.RUNNING, action, interrupt_reason=reason
        )
