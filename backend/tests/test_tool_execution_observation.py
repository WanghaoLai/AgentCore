"""Count real tool executions separately from governed refusals, without payloads."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from app.harness import HarnessConfig, RunContext, RunController, RunState
from app.harness.budget import BudgetLimitError
from app.harness.governance import LoopExecutionError, ToolGovernance
from app.observability.hooks import ToolExecutionObserver
from app.observability.service import Observability, RunTrace
from app.runtime.types import RunRequest
from app.settings import Settings
from nanobot.agent.tools.base import ToolResult
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolExecutionAborted

PRIVATE = "PRIVATE-TOOL-ARGUMENT-RESULT-EXCEPTION-CALL-ID"


class Span:
    def __init__(self):
        self.metadata = {}
        self.ends = 0

    def update(self, *, metadata, **kwargs):
        self.metadata.update(metadata)

    def end(self):
        self.ends += 1


@contextmanager
def observed(**options):
    request = RunRequest("controlled", "session")
    run = RunController(
        RunContext.from_request(request, HarnessConfig(enabled=True, **options))
    )
    run.queue()
    run.start()
    trace = RunTrace(
        Observability(
            Settings(_env_file=None, observability_enabled=False), key="test"
        ),
        request,
    )
    root, spans = Span(), []
    trace.span = root

    def child(_kind):
        span = Span()
        spans.append(span)
        return span

    trace.child = child
    governance = ToolGovernance(
        run,
        tool_observer=ToolExecutionObserver(
            trace, on_failure=run.record_observer_failure
        ),
    )
    with (
        run.activate(),
        request_context(
            RequestContext(
                channel="cli", chat_id="direct", session_key="agentcore:session"
            )
        ),
    ):
        registry = governance.registry()
        tool = MessageTool()
        registry.register(tool)
        try:
            yield run, registry, tool, trace, root, spans
        finally:
            if run.snapshot().state == RunState.RUNNING:
                run.record_result(None)
            outcome = run.finish()
            trace.finish(outcome.state.value)
            assert not trace.tools
            assert root.ends == 1


@pytest.mark.parametrize("mode", ["success", "result_error", "exception"])
def test_direct_registry_closes_exactly_one_execution_span_before_return(mode):
    async def scenario():
        with observed() as (run, registry, tool, trace, _root, spans):

            async def execute(**params):
                assert len(spans) == 1 and spans[0].ends == 0
                if mode == "exception":
                    raise ValueError(PRIVATE)
                return ToolResult.error(PRIVATE) if mode == "result_error" else PRIVATE

            tool.execute = execute
            await registry.execute("message", {"content": PRIVATE})
            assert len(spans) == 1 and spans[0].ends == 1
            assert spans[0].metadata["status"] == (
                "completed" if mode == "success" else "failed"
            )
            assert not trace.tools
            assert run.snapshot().budget.tool_calls == 1
            assert PRIVATE not in str(spans[0].metadata) + str(trace.tool_blocks)

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["policy", "input", "budget", "state", "loop"])
def test_refusals_never_create_execution_spans_and_root_counts_fixed_reason(reason):
    async def scenario():
        options = {"denied_tools": ("message",)} if reason == "policy" else {}
        if reason == "budget":
            options["max_tool_calls"] = 0
        with observed(**options) as (run, registry, tool, trace, root, spans):
            executed = []

            async def execute(**params):
                executed.append(True)
                return ToolResult.error(PRIVATE)

            tool.execute = execute
            if reason == "loop":
                for _ in range(5):
                    await registry.execute("message", {"content": PRIVATE})
            elif reason == "state":
                run.begin_cleanup()
            baseline = len(spans)
            if reason in {"budget", "state"}:
                with pytest.raises(ToolExecutionAborted):
                    await registry.execute("message", {"content": PRIVATE})
            else:
                result = await registry.execute(
                    "message",
                    {"content": "x" * 40000 if reason == "input" else PRIVATE},
                )
                assert result.is_error
            assert len(spans) == baseline
            assert trace.tool_blocks == {"tool_blocked_" + reason: 1}
            if reason == "loop":
                await registry.execute("message", {"content": PRIVATE})
                with pytest.raises(LoopExecutionError):
                    await registry.execute("message", {"content": PRIVATE})
                assert len(executed) == len(spans) == 5
                assert trace.tool_blocks == {"tool_blocked_loop": 3}
            else:
                assert not executed and not spans
        assert root.metadata == {
            "tool_blocked_" + reason: 3 if reason == "loop" else 1,
            "status": "failed"
            if reason in {"budget", "state", "loop"}
            else "completed",
            "duration_ms": root.metadata["duration_ms"],
        }

    asyncio.run(scenario())


def test_concurrent_calls_with_repeated_or_absent_native_ids_each_get_a_span():
    async def scenario():
        with observed() as (_run, registry, tool, trace, _root, spans):
            started, release = asyncio.Event(), asyncio.Event()
            calls = []

            async def execute(**params):
                calls.append(True)
                if len(calls) == 4:
                    started.set()
                await release.wait()
                return PRIVATE

            tool.execute = execute
            tasks = [
                asyncio.create_task(
                    registry.execute_prepared(
                        tool,
                        {"content": PRIVATE},
                        call_id=PRIVATE if index % 2 else None,
                    )
                )
                for index in range(4)
            ]
            await started.wait()
            assert len(spans) == len(trace.tools) == 4
            assert all(span.ends == 0 for span in spans)
            assert PRIVATE not in str(list(trace.tools))
            release.set()
            await asyncio.gather(*tasks)
            assert all(span.ends == 1 for span in spans)
            assert not trace.tools

    asyncio.run(scenario())


def test_cancellation_ends_actual_execution_span_once_and_releases_ticket():
    async def scenario():
        with observed() as (run, registry, tool, trace, _root, spans):
            started = asyncio.Event()

            async def execute(**params):
                started.set()
                await asyncio.Event().wait()

            tool.execute = execute
            task = asyncio.create_task(
                registry.execute("message", {"content": PRIVATE})
            )
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await run.resources.cleanup(lambda: asyncio.sleep(0))
            assert len(spans) == spans[0].ends == 1
            assert spans[0].metadata["status"] == "cancelled"
            assert not trace.tools and run.snapshot().loops.pending_calls == 0

    asyncio.run(scenario())


def test_deadline_between_reservation_and_invocation_has_no_execution_span(monkeypatch):
    async def scenario():
        with observed() as (run, registry, _tool, trace, _root, spans):
            remaining, calls = run.budget.remaining, []

            def expires_after_reservation():
                calls.append(True)
                if len(calls) > 1:
                    raise BudgetLimitError("deadline_exceeded")
                return remaining()

            monkeypatch.setattr(run.budget, "remaining", expires_after_reservation)
            with pytest.raises(ToolExecutionAborted):
                await registry.execute("message", {"content": PRIVATE})
            assert not spans and trace.tool_blocks == {"tool_blocked_budget": 1}
            assert run.snapshot().budget.tool_calls == 1
            assert run.snapshot().budget.active_reservations == 0
            assert run.snapshot().loops.pending_calls == 0

    asyncio.run(scenario())


def test_owner_closes_a_live_span_once_and_late_completion_cannot_reopen_it():
    async def scenario():
        with observed() as (run, _registry, _tool, trace, root, spans):
            started, release = asyncio.Event(), asyncio.Event()

            async def execute():
                started.set()
                await release.wait()
                return PRIVATE

            observer = ToolExecutionObserver(trace)
            task = asyncio.create_task(observer.execute(execute))
            await started.wait()
            run.finish()
            trace.finish("cancelled")
            assert root.ends == spans[0].ends == 1
            release.set()
            assert await task == PRIVATE
            assert spans[0].ends == 1 and not trace.tools

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["success", "exception", "cancelled"])
def test_broken_observation_never_changes_result_exception_or_cancellation(
    mode, caplog
):
    async def scenario():
        failures, calls = [], []

        def broken(*args):
            raise RuntimeError(PRIVATE)

        observer = ToolExecutionObserver(
            SimpleNamespace(tool_start=broken, tool_end=broken, tool_blocked=broken),
            on_failure=lambda: failures.append(True),
        )

        async def execute():
            calls.append(True)
            if mode == "exception":
                raise ValueError("original")
            if mode == "cancelled":
                raise asyncio.CancelledError()
            return PRIVATE

        observer.blocked("policy")
        if mode == "success":
            assert await observer.execute(execute) == PRIVATE
        else:
            with pytest.raises(
                ValueError if mode == "exception" else asyncio.CancelledError
            ):
                await observer.execute(execute)
        assert calls == [True] and len(failures) == 3
        assert PRIVATE not in caplog.text

    asyncio.run(scenario())
