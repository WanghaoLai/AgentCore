"""Exercise lifecycle adapters through the real pinned runner and SDK hooks."""

import asyncio
import json
from contextlib import nullcontext
from dataclasses import FrozenInstanceError, asdict
from types import SimpleNamespace
from typing import ClassVar

import pytest
from app.harness import (
    HarnessConfig,
    RunContext,
    RunController,
    RunState,
    StopReason,
    current_run_context,
    current_run_controller,
)
from app.harness import (
    LifecyclePhase as Phase,
)
from app.harness import hooks as integration
from app.runtime import configured
from app.runtime.types import RunRequest
from loguru import logger
from nanobot.agent.hook import (
    AgentHook,
    AgentRunHookContext,
    CompositeHook,
)
from nanobot.agent.runner import AgentRunner, AgentRunSpec
from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.turn_hooks import AgentTurnHookSpec, build_agent_turn_hook
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from nanobot.utils.llm_runtime import LLMRuntime
from pydantic import SecretStr

PRIVATE = "PRIVATE-CANARY prompt key argument result error provider-call-id"


def active_run(label="one"):
    incoming = RunRequest(PRIVATE, "session-" + label, user_id="user-" + label)
    run = RunController(RunContext.from_request(incoming, HarnessConfig(enabled=True)))
    run.queue()
    run.start()
    return incoming, run


class Provider(LLMProvider):
    def __init__(self, responses=None, *, on_call=None):
        super().__init__(provider_name="harness-test")
        self.responses = list(responses or [LLMResponse(content="safe-final")])
        self.calls = 0
        self.on_call = on_call

    async def chat(self, **kwargs):
        self.calls += 1
        if self.on_call:
            await self.on_call()
        response = self.responses.pop(0)
        response.usage = LLMUsage.reported(input_tokens=4, output_tokens=2)
        return response

    def get_default_model(self):
        return "harness-test-model"


class ProbeTool(Tool):
    name = "private_tool_name"
    description = PRIVATE
    parameters: ClassVar = {
        "type": "object",
        "properties": {"payload": {"type": "string"}},
    }
    read_only = True

    def __init__(self, mode="success"):
        self.mode = mode
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        await asyncio.sleep(0)
        if self.mode == "exception":
            raise RuntimeError(PRIVATE)
        return ToolResult.error(PRIVATE) if self.mode == "error" else PRIVATE


def tool_response(count=1):
    return LLMResponse(
        content=None,
        finish_reason="tool_calls",
        tool_calls=[
            ToolCallRequest(
                id=PRIVATE + str(index),
                name=ProbeTool.name,
                arguments={"payload": PRIVATE},
            )
            for index in range(count)
        ],
    )


def spec(run, provider, hooks, tools=None, *, session_key=None):
    async def unexpected_compaction(*args, **kwargs):
        raise AssertionError("small scripted requests must not require compaction")

    return AgentRunSpec(
        initial_messages=[{"role": "user", "content": PRIVATE}],
        tools=tools if tools is not None else ToolRegistry(),
        runtime=LLMRuntime.capture(provider, "test-model", context_window_tokens=20000),
        max_iterations=4,
        max_tool_result_chars=16000,
        session_key=session_key or f"agentcore:{run.context.session_id}",
        hook=CompositeHook(hooks),
        concurrent_tools=True,
        consolidate_history=unexpected_compaction,
    )


async def execute(run, provider, tools=None, *, extra_hooks=()):
    logger.disable("nanobot")  # Match ConfiguredNanobotRuntime's privacy policy.
    with run.activate():
        hooks = [*extra_hooks, *integration.prepare_run_hooks(run)]
        result = await AgentRunner().run(spec(run, provider, hooks, tools))
        assert run.snapshot().outcome is None
        run.record_result(None)
    run.begin_cleanup()
    await provider.aclose()
    run.finish()
    return result


@pytest.mark.parametrize("mode", ["success", "error", "exception"])
def test_real_runner_lifecycle_order_tool_outcomes_and_private_payload_exclusion(mode):
    async def scenario():
        _, run = active_run()
        provider = Provider([tool_response(), LLMResponse(content="safe-final")])
        tool, registry = ProbeTool(mode), ToolRegistry()
        registry.register(tool)
        result = await execute(run, provider, registry)
        assert result.final_content == "safe-final" and tool.calls == 1
        facts = run.snapshot().lifecycle
        assert [record.phase for record in facts.records] == [
            Phase.BEFORE_RUN,
            Phase.BEFORE_ITERATION,
            Phase.MODEL_REQUEST,
            Phase.BEFORE_TOOLS,
            Phase.TOOL_ATTEMPT,
            Phase.TOOL_SUCCESS if mode == "success" else Phase.TOOL_ERROR,
            Phase.AFTER_ITERATION,
            Phase.BEFORE_ITERATION,
            Phase.MODEL_REQUEST,
            Phase.AFTER_ITERATION,
            Phase.AFTER_RUN,
            Phase.FINALLY,
        ]
        assert facts.count(Phase.MODEL_REQUEST) == provider.calls == 2
        assert facts.count(Phase.RUN_ERROR) == 0  # Tool errors are recoverable.
        wire = json.dumps(asdict(facts))
        assert PRIVATE not in wire and ProbeTool.name not in wire
        assert "safe-final" not in wire
        assert run.snapshot().outcome.state == RunState.COMPLETED
        assert current_run_context() is None

    asyncio.run(scenario())


def test_concurrent_native_tool_tasks_have_one_ordered_bounded_journal():
    async def scenario():
        _, run = active_run()
        provider = Provider([tool_response(2), LLMResponse(content="safe-final")])
        tool, registry = ProbeTool(), ToolRegistry()
        registry.register(tool)
        await execute(run, provider, registry)
        facts = run.snapshot().lifecycle
        assert facts.count(Phase.TOOL_ATTEMPT) == facts.count(Phase.TOOL_SUCCESS) == 2
        assert tool.calls == 2
        assert [record.sequence for record in facts.records] == list(
            range(1, len(facts.records) + 1)
        )
        assert {record.scope_id for record in facts.records} == {run.context.scope_id}

    asyncio.run(scenario())


def test_observer_callback_failure_is_private_and_does_not_stop_execution(
    monkeypatch, caplog
):
    async def scenario():
        _, run = active_run()

        def broken(*args, **kwargs):
            raise RuntimeError(PRIVATE)

        monkeypatch.setattr(run, "observe", broken)
        result = await execute(run, Provider())
        assert result.final_content == "safe-final"
        assert run.snapshot().lifecycle.observer_failures > 0
        assert run.snapshot().outcome.state == RunState.COMPLETED
        messages = [r.message for r in caplog.records if r.name == integration.__name__]
        assert messages == ["Harness lifecycle observation is unavailable"]
        assert PRIVATE not in caplog.text

    asyncio.run(scenario())


@pytest.mark.parametrize("invalid", [False, True])
def test_optional_observer_construction_failure_keeps_required_checkpoint(
    monkeypatch, invalid
):
    async def scenario():
        _, run = active_run()

        def broken(*args):
            if invalid:
                return
            raise RuntimeError(PRIVATE)

        monkeypatch.setattr(integration, "LifecycleObservationHook", broken)
        result = await execute(run, Provider())
        assert result.final_content == "safe-final"
        assert run.snapshot().lifecycle.observer_failures == 1
        assert run.snapshot().lifecycle.records == ()

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("invalid", [False, True])
def test_required_checkpoint_factory_failure_never_calls_sdk(
    monkeypatch, tmp_path, streaming, invalid
):
    async def scenario():
        captured = []

        class Bot:
            calls = 0
            closed = False

            async def run(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("SDK must not start")

            run_streamed = run

            async def aclose(self):
                self.closed = True

        bot = Bot()

        def build(*args, **kwargs):
            if kwargs.get("governance") is not None:
                kwargs["governance"].bind_commands(lambda text: None)
            captured.append(current_run_controller())
            return bot

        def broken(*args):
            if invalid:
                return
            raise RuntimeError(PRIVATE)

        from app.runtime.types import RuntimeConfig

        monkeypatch.setattr(configured, "build_bot", build)
        monkeypatch.setattr(integration, "ExecutionContextHook", broken)
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=True)
        )
        incoming = RunRequest(
            "private",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        if streaming:
            events = [event async for event in runtime.stream(incoming)]
            assert [
                event.type
                for event in events
                if event.type
                not in {"budget.updated", "harness.decision", "harness.warning"}
            ] == ["run.started", "run.failed"]
            assert PRIVATE not in json.dumps([asdict(event) for event in events])
        else:
            with pytest.raises(integration.HookPreparationError) as error:
                await runtime.run(incoming)
            assert PRIVATE not in str(error.value)
        assert captured[0].snapshot().outcome.reason == StopReason.SETUP_FAILED
        assert bot.calls == 0 and bot.closed and not runtime._lock.locked()
        assert current_run_context() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("mismatch", ["binding", "session"])
def test_native_checkpoint_rejects_lost_context_before_model_call(mismatch):
    async def scenario():
        _, run = active_run()
        provider = Provider()
        with run.activate():
            prepared = integration.prepare_run_hooks(run)
        kwargs = {"session_key": "agentcore:wrong"} if mismatch == "session" else {}
        if mismatch == "binding":
            with pytest.raises(integration.HookContextError):
                await AgentRunner().run(spec(run, provider, prepared, **kwargs))
        else:
            with run.activate(), pytest.raises(integration.HookContextError):
                await AgentRunner().run(spec(run, provider, prepared, **kwargs))
        assert provider.calls == 0
        assert run.snapshot().outcome is None
        assert run.finish().state == RunState.FAILED

    asyncio.run(scenario())


def test_native_tool_batch_checkpoint_stops_after_context_run_has_been_stopped():
    async def scenario():
        _, run = active_run()

        async def stopped_during_model():
            run.record_stop(StopReason.CANCELLED)

        provider = Provider([tool_response()], on_call=stopped_during_model)
        tool, registry = ProbeTool(), ToolRegistry()
        registry.register(tool)
        with run.activate():
            hooks = integration.prepare_run_hooks(run)
            with pytest.raises(integration.HookContextError):
                await AgentRunner().run(spec(run, provider, hooks, registry))
        assert provider.calls == 1 and tool.calls == 0
        assert run.finish().reason == StopReason.CANCELLED

    asyncio.run(scenario())


def test_native_finally_on_cancellation_is_once_and_does_not_finish_owner_state():
    async def scenario():
        _, run = active_run()
        started = asyncio.Event()

        async def blocked():
            started.set()
            await asyncio.Event().wait()

        provider = Provider(on_call=blocked)
        with run.activate():
            prepared = integration.prepare_run_hooks(run)
            task = asyncio.create_task(AgentRunner().run(spec(run, provider, prepared)))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        facts = run.snapshot().lifecycle
        assert facts.count(Phase.RUN_CANCELLED) == facts.count(Phase.FINALLY) == 1
        assert facts.count(Phase.AFTER_RUN) == facts.count(Phase.RUN_ERROR) == 0
        assert (
            run.snapshot().state == RunState.RUNNING and run.snapshot().outcome is None
        )
        with run.activate():
            await prepared[0].on_finally(
                AgentRunHookContext(messages=[], stop_reason="cancelled")
            )
        assert run.snapshot().lifecycle == facts
        run.record_stop(StopReason.CANCELLED)
        assert run.finish().state == RunState.CANCELLED
        assert current_run_context() is None

    asyncio.run(scenario())


def test_native_composite_isolates_secondary_observer_finally_failure():
    class BrokenObserver(AgentHook):
        async def on_finally(self, context):
            raise RuntimeError(PRIVATE)

    async def scenario():
        _, run = active_run()
        result = await execute(run, Provider(), extra_hooks=[BrokenObserver()])
        assert result.final_content == "safe-final"
        assert run.snapshot().lifecycle.count(Phase.FINALLY) == 1
        assert run.snapshot().outcome.state == RunState.COMPLETED

    asyncio.run(scenario())


def test_lifecycle_storage_is_bounded_immutable_and_counts_outlive_eviction():
    _, run = active_run()
    with run.activate():
        for iteration in range(300):
            run.observe(Phase.BEFORE_ITERATION, iteration)
        child = run.context.child()
        with run.activate(child):
            run.observe(Phase.MODEL_REQUEST)
    facts = run.snapshot().lifecycle
    assert len(facts.records) == 128 and facts.dropped == 173
    assert facts.count(Phase.BEFORE_ITERATION) == 300
    assert facts.records[-1].scope_id == child.scope_id
    with pytest.raises(FrozenInstanceError):
        facts.dropped = 0
    run.finish()
    with run.activate():
        run.observe(Phase.MODEL_REQUEST)
        run.record_observer_failure()
    assert run.snapshot().lifecycle == facts


def test_native_ephemeral_policy_still_skips_extra_hooks_unless_explicitly_requested():
    async def scenario():
        _, run = active_run()
        with run.activate():
            prepared = integration.prepare_run_hooks(run)
            skipped = build_agent_turn_hook(
                AgentTurnHookSpec(
                    ephemeral=True,
                    turn_hooks=prepared,
                )
            )
            await skipped.before_run(AgentRunHookContext(messages=[]))
            assert run.snapshot().lifecycle.records == ()
            enabled = build_agent_turn_hook(
                AgentTurnHookSpec(
                    ephemeral=True,
                    run_extra_hooks_for_ephemeral=True,
                    turn_hooks=prepared,
                )
            )
            await enabled.before_run(AgentRunHookContext(messages=[]))
            assert run.snapshot().lifecycle.count(Phase.BEFORE_RUN) == 1

    asyncio.run(scenario())


def test_interleaved_root_runs_keep_lifecycle_records_isolated():
    async def scenario():
        async def one(label):
            _, run = active_run(label)

            async def interleave():
                await asyncio.sleep(0)
                assert current_run_controller() is run

            await execute(run, Provider(on_call=interleave))
            return run

        left, right = await asyncio.gather(one("left"), one("right"))
        for run in (left, right):
            facts = run.snapshot().lifecycle
            assert facts.count(Phase.BEFORE_RUN) == facts.count(Phase.FINALLY) == 1
            assert {record.scope_id for record in facts.records} == {
                run.context.scope_id
            }
            assert facts.observer_failures == 0
        assert current_run_controller() is None

    asyncio.run(scenario())


def test_single_tool_checkpoint_rechecks_state_after_batch_checkpoint():
    async def scenario():
        _, run = active_run()

        class StopBeforeTool(AgentHook):
            async def before_execute_tool(self, *args):
                run.record_stop(StopReason.CANCELLED)

        tool, registry = ProbeTool(), ToolRegistry()
        registry.register(tool)
        with run.activate():
            hooks = [StopBeforeTool(), *integration.prepare_run_hooks(run)]
            with pytest.raises(integration.HookContextError):
                await AgentRunner().run(
                    spec(run, Provider([tool_response()]), hooks, registry)
                )
        assert tool.calls == 0
        facts = run.snapshot().lifecycle
        assert facts.count(Phase.BEFORE_TOOLS) == facts.count(Phase.TOOL_ATTEMPT) == 1
        assert facts.count(Phase.TOOL_SUCCESS) == 0
        assert run.finish().reason == StopReason.CANCELLED

    asyncio.run(scenario())


def test_native_finally_failure_preserves_primary_checkpoint_exception():
    async def scenario():
        _, run = active_run()

        class BrokenFinally(AgentHook):
            async def on_finally(self, context):
                raise RuntimeError(PRIVATE)

        with run.activate():
            hooks = [BrokenFinally(), *integration.prepare_run_hooks(run)]
            with pytest.raises(integration.HookContextError, match="execution context"):
                await AgentRunner().run(
                    spec(run, Provider(), hooks, session_key="wrong")
                )
        assert run.snapshot().lifecycle.count(Phase.RUN_ERROR) == 1
        assert run.snapshot().lifecycle.count(Phase.FINALLY) == 1
        assert run.snapshot().outcome is None
        assert run.finish().state == RunState.FAILED

    asyncio.run(scenario())


def test_tool_observation_construction_failure_keeps_harness_and_business_result(
    monkeypatch, caplog
):
    from app.observability import hooks as telemetry
    from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
    from nanobot.sdk.types import RunResult

    async def scenario():
        incoming, run = active_run()
        captured = []

        def broken(trace, **kwargs):
            raise RuntimeError(PRIVATE)

        class Bot:
            async def run(self, message, *, session_key, hooks):
                captured.extend(hooks)
                composite = CompositeHook(hooks)
                context = AgentRunHookContext(messages=[])
                await composite.before_run(context)
                await composite.after_run(context)
                await composite.on_finally(context)
                return RunResult(content="safe-final")

        monkeypatch.setattr(telemetry, "ToolExecutionObserver", broken)
        trace = SimpleNamespace(span=object(), activate=nullcontext)
        from app.harness.governance import ToolGovernance

        governance = ToolGovernance(
            run, tool_observer=configured._tool_observer(trace, run)
        )
        governance.bind_commands(lambda text: None)
        result = await NanobotRuntimeAdapter(
            Bot(), controller=run, trace=trace, governance=governance
        ).run(incoming)
        assert result.content == "safe-final"
        assert [type(hook) for hook in captured] == [
            integration.LifecycleObservationHook,
            integration.ExecutionContextHook,
        ]
        assert run.snapshot().lifecycle.observer_failures == 1
        assert run.snapshot().lifecycle.count(Phase.FINALLY) == 1
        assert run.snapshot().outcome is None
        assert run.finish().state == RunState.COMPLETED
        assert PRIVATE not in caplog.text

    asyncio.run(scenario())
