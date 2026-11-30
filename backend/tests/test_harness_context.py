"""Run identity, state ownership and actual SSE task-boundary integration."""

import asyncio
import json
import subprocess
import sys
import textwrap
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from types import SimpleNamespace

import anyio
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
from app.runtime import configured
from app.runtime.types import RunRequest, RuntimeConfig
from app.settings import Settings
from pydantic import SecretStr, ValidationError


def request(label="one"):
    return RunRequest(
        "private-input-" + label,
        "session-" + label,
        run_id="run-" + label,
        user_id="user-" + label,
        config=RuntimeConfig(
            "tenant-" + label,
            "agent-" + label,
            "custom",
            "private-model",
            system_prompt="private-system-prompt",
            api_key=SecretStr("private-model-key"),
        ),
    )


def controller(label="one", **kwargs):
    return RunController(
        RunContext.from_request(request(label), HarnessConfig(enabled=True)), **kwargs
    )


def test_configuration_is_strict_frozen_and_loaded_only_from_server_settings(
    monkeypatch,
):
    config = HarnessConfig()
    assert not config.enabled
    for invalid in ({"enabled": "true"}, {"max_tokens": 10}, {"enabled": 1}):
        with pytest.raises(ValidationError):
            HarnessConfig.model_validate(invalid)
    with pytest.raises(ValidationError):
        config.enabled = True
    monkeypatch.setenv("HARNESS", '{"enabled":true}')
    assert Settings(_env_file=None).harness == HarnessConfig(enabled=True)
    monkeypatch.setenv("HARNESS", '{"enabled":true,"future_budget":5}')
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_context_copies_identity_without_credentials_or_request_payloads():
    incoming = request()
    context = RunContext.from_request(incoming, HarnessConfig(enabled=True))
    with pytest.raises(FrozenInstanceError):
        incoming.user_id = "changed"
    assert context.user_id == "user-one"
    assert context.tenant_id == "tenant-one" and context.agent_id == "agent-one"
    assert "private" not in repr(context) + str(asdict(context))
    with pytest.raises(FrozenInstanceError):
        context.run_id = "other"
    child = context.child()
    grandchild = child.child()
    assert child.run_id == grandchild.run_id == context.run_id
    assert child.parent_scope_id == context.scope_id
    assert grandchild.parent_scope_id == child.scope_id
    assert len({context.scope_id, child.scope_id, grandchild.scope_id}) == 3


def test_state_transitions_success_is_final_only_after_cleanup():
    ticks = iter([1.0, 2.0, 3.0, 4.0, 5.0])
    run = controller(clock=lambda: next(ticks))
    assert run.snapshot().state == RunState.CREATED
    run.queue()
    run.queue()  # Both the transport and resource owner may observe queuing.
    run.start()
    run.record_result("max_iterations")
    assert run.snapshot().state == RunState.RUNNING
    run.begin_cleanup()
    assert run.snapshot().state == RunState.STOPPING
    assert run.snapshot().outcome is None
    outcome = run.finish()
    assert outcome.state == RunState.COMPLETED
    assert outcome.reason == StopReason.COMPLETED
    assert outcome.native_stop_reason == "max_iterations"
    snapshot = run.snapshot()
    assert (
        snapshot.created_at,
        snapshot.queued_at,
        snapshot.started_at,
        snapshot.stopping_at,
        snapshot.finished_at,
    ) == (1, 2, 3, 4, 5)
    assert run.finish() is outcome
    run.record_stop(StopReason.CLEANUP_FAILED)
    assert run.snapshot() == snapshot
    with pytest.raises(FrozenInstanceError):
        snapshot.state = RunState.RUNNING
    with pytest.raises(AttributeError):
        run.context = controller("other").context


@pytest.mark.parametrize(
    "reason,state",
    [
        (StopReason.CANCELLED, RunState.CANCELLED),
        (StopReason.SETUP_FAILED, RunState.FAILED),
        (StopReason.EXECUTION_FAILED, RunState.FAILED),
        (StopReason.STREAM_INCOMPLETE, RunState.FAILED),
        (StopReason.CLEANUP_FAILED, RunState.FAILED),
    ],
)
def test_first_stop_is_preserved_and_finish_is_idempotent(reason, state):
    run = controller()
    run.queue()
    run.record_stop(reason)
    run.record_stop(StopReason.CLEANUP_FAILED)
    assert run.finish().state == state
    assert run.finish().reason == reason
    with pytest.raises(RuntimeError):
        run.start()
    with pytest.raises(RuntimeError):
        run.record_result("stop")


def test_cleanup_failure_overrides_provisional_success_but_not_cancellation():
    run = controller()
    run.queue()
    run.start()
    run.record_result("stop")
    run.begin_cleanup()
    run.record_stop(StopReason.CLEANUP_FAILED)
    assert run.finish().reason == StopReason.CLEANUP_FAILED
    assert run.finish().state == RunState.FAILED
    assert controller().finish().reason == StopReason.SOURCE_CLOSED
    with pytest.raises(ValueError):
        controller().record_stop(StopReason.COMPLETED)
    with pytest.raises(RuntimeError):
        controller().start()


def test_concurrent_stop_and_finish_callbacks_cannot_reopen_a_terminal_run():
    from concurrent.futures import ThreadPoolExecutor

    run = controller()
    run.queue()
    run.start()
    run.record_stop(StopReason.CANCELLED)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(lambda _: run.record_stop(StopReason.EXECUTION_FAILED), range(20))
        )
        outcomes = list(pool.map(lambda _: run.finish(), range(20)))
    assert all(value is outcomes[0] for value in outcomes)
    assert outcomes[0].reason == StopReason.CANCELLED


def test_interleaved_task_bindings_child_scope_and_thread_context_are_isolated():
    async def scenario():
        arrived, release = asyncio.Event(), asyncio.Event()
        first, second = controller("one"), controller("two")

        async def one():
            with first.activate():
                arrived.set()
                await release.wait()
                assert current_run_context() is first.context
                child = first.context.child()
                with first.activate(child):
                    assert current_run_context() is child
                    assert current_run_controller() is first
                    copied = await asyncio.to_thread(current_run_context)
                    assert copied is child
                assert current_run_context() is first.context
            assert current_run_context() is None

        async def two():
            await arrived.wait()
            assert current_run_context() is None
            with second.activate():
                release.set()
                await asyncio.sleep(0)
                assert current_run_context() is second.context
                with pytest.raises(ValueError), first.activate(second.context):
                    pass
            assert current_run_controller() is None

        await asyncio.gather(one(), two())
        assert current_run_context() is None

    asyncio.run(scenario())


@pytest.fixture
def runtime_factory(monkeypatch, tmp_path, sdk):
    """Use actual RunStream ownership; only the provider-facing bot is controlled."""
    bots, created, observed = [], [], []
    root_controller = configured.RunController

    def capture(context):
        run = root_controller(context)
        created.append(run)
        return run

    monkeypatch.setattr(configured, "RunController", capture)

    class Bot:
        def __init__(
            self, *, mode="success", close_error=False, handle_close_error=False
        ):
            self.mode = mode
            self.close_error = close_error
            self.handle_close_error = handle_close_error
            self.started, self.release = asyncio.Event(), asyncio.Event()
            self.tasks = []
            self.closed = False
            self.calls = 0

        def observe(self, phase):
            observed.append((phase, current_run_context(), current_run_controller()))

        async def run(self, message, *, session_key, hooks=None):
            self.calls += 1
            self.observe("sdk-run")
            self.started.set()
            if self.mode == "stall":
                await self.release.wait()
            if self.mode == "error":
                raise RuntimeError("private-sdk-error")
            return sdk.RunResult(content="answer", stop_reason="stop")

        async def run_streamed(self, message, *, session_key, hooks=None):
            self.calls += 1
            self.observe("sdk-create")
            if self.mode == "startup-error":
                raise RuntimeError("private-startup-error")
            queue = asyncio.Queue(maxsize=8)
            emitter = sdk.SDKStreamEmitter(queue)

            async def produce():
                self.observe("sdk-task")
                self.started.set()
                try:
                    if self.mode == "error":
                        raise RuntimeError("private-provider-error")
                    if self.mode == "eof":
                        return sdk.RunResult(content="incomplete")
                    if self.mode == "failed":
                        await emitter.emit(sdk.StreamEvent(type="run.failed"))
                    else:
                        await emitter.emit(
                            sdk.StreamEvent(type="text.delta", delta="answer")
                        )
                        if self.mode == "stall":
                            await self.release.wait()
                        await emitter.emit(
                            sdk.StreamEvent(
                                type="run.completed",
                                result=sdk.RunResult(
                                    content="answer", stop_reason="stop"
                                ),
                            )
                        )
                    return sdk.RunResult(content="answer")
                finally:
                    self.observe("sdk-task-cleanup")
                    await emitter.close()

            task = asyncio.create_task(produce())
            self.tasks.append(task)
            if self.handle_close_error:

                class FailingClose(sdk.RunStream):
                    async def aclose(self):
                        await super().aclose()
                        raise RuntimeError("private-handle-cleanup-error")

                return FailingClose(task, queue)
            return sdk.RunStream(task, queue)

        async def aclose(self):
            self.observe("bot-close")
            if current_run_controller():
                snapshot = current_run_controller().snapshot()
                assert snapshot.state == RunState.STOPPING and snapshot.outcome is None
            assert all(task.done() for task in self.tasks)
            await asyncio.sleep(0)
            self.closed = True
            if self.close_error:
                raise RuntimeError("private-cleanup-error")

    next_options = {}

    def build(*args, **kwargs):
        if kwargs.get("governance") is not None:
            kwargs["governance"].bind_commands(lambda text: None)
        bot = Bot(**next_options)
        bot.observe("build")
        bots.append(bot)
        return bot

    monkeypatch.setattr(configured, "build_bot", build)

    def make(*, enabled=True, **options):
        next_options.clear()
        next_options.update(options)
        return configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=enabled)
        )

    return SimpleNamespace(make=make, bots=bots, runs=created, observed=observed)


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_runtime_context_lifetime_and_public_contract(
    runtime_factory, streaming, enabled
):
    async def scenario():
        runtime = runtime_factory.make(enabled=enabled)
        incoming = request()
        if streaming:
            source = runtime.stream(incoming)
            output = []
            while True:
                try:
                    # Match SSE: every anext is executed in a fresh Task.
                    output.append(await asyncio.create_task(anext(source)))
                except StopAsyncIteration:
                    break
                assert current_run_context() is None
            assert [
                event.type
                for event in output
                if event.type
                not in {"budget.updated", "harness.decision", "harness.warning"}
            ] == [
                "run.started",
                "text.delta",
                "run.completed",
            ]
            wire = json.dumps([asdict(event) for event in output])
        else:
            result = await runtime.run(incoming)
            assert result.content == "answer"
            assert result.run_id == incoming.run_id
            wire = json.dumps(asdict(result))
        assert current_run_context() is None and current_run_controller() is None
        assert runtime_factory.bots[0].closed and not runtime._lock.locked()
        assert "private" not in wire and "tenant-one" not in wire
        assert len(runtime_factory.runs) == 1
        run = runtime_factory.runs[0]
        assert run.context.policy.loop_detection is enabled
        assert run.snapshot().outcome.state == RunState.COMPLETED
        assert run.snapshot().outcome.native_stop_reason == "stop"
        assert all(
            ctx is run.context and owned is run
            for _, ctx, owned in runtime_factory.observed
        )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("error", StopReason.EXECUTION_FAILED),
        ("startup-error", StopReason.EXECUTION_FAILED),
        ("failed", StopReason.EXECUTION_FAILED),
        ("eof", StopReason.STREAM_INCOMPLETE),
    ],
)
def test_stream_failure_state_and_single_safe_terminal(runtime_factory, mode, reason):
    async def scenario():
        runtime = runtime_factory.make(mode=mode)
        output = [event async for event in runtime.stream(request())]
        assert [
            event.type
            for event in output
            if event.type
            not in {"budget.updated", "harness.decision", "harness.warning"}
        ] == ["run.started", "run.failed"]
        assert "private" not in json.dumps([asdict(event) for event in output])
        assert runtime_factory.runs[0].snapshot().outcome.reason == reason
        assert runtime_factory.bots[0].closed and not runtime._lock.locked()
        assert current_run_context() is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("failed", StopReason.EXECUTION_FAILED),
        ("error", StopReason.EXECUTION_FAILED),
        ("eof", StopReason.STREAM_INCOMPLETE),
    ],
)
def test_sdk_failure_is_recorded_before_secondary_handle_cleanup_failure(
    runtime_factory, mode, reason
):
    async def scenario():
        runtime = runtime_factory.make(mode=mode, handle_close_error=True)
        events = [event async for event in runtime.stream(request())]
        assert [
            event.type
            for event in events
            if event.type
            not in {"budget.updated", "harness.decision", "harness.warning"}
        ] == ["run.started", "run.failed"]
        snapshot = runtime_factory.runs[0].snapshot()
        assert snapshot.outcome.reason == reason and snapshot.cleanup_failed
        assert runtime_factory.bots[0].closed and not runtime._lock.locked()
        assert current_run_context() is None
        from app.harness.resources import WorkerUnavailable

        assert runtime._quarantine is runtime_factory.runs[0].resources
        assert runtime._quarantine._resources
        with pytest.raises(WorkerUnavailable):
            await runtime.run(request("blocked-after-handle-failure"))
        assert len(runtime_factory.bots) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
def test_cleanup_failure_prevents_a_successful_terminal(runtime_factory, streaming):
    async def scenario():
        runtime = runtime_factory.make(close_error=True)
        if streaming:
            events = [event async for event in runtime.stream(request())]
            assert events[-1].type == "run.failed"
            assert sum(event.type == "run.failed" for event in events) == 1
        else:
            with pytest.raises(RuntimeError):
                await runtime.run(request())
        outcome = runtime_factory.runs[0].snapshot().outcome
        assert outcome.reason == StopReason.CLEANUP_FAILED
        assert outcome.state == RunState.FAILED
        assert not runtime._lock.locked() and current_run_context() is None

    asyncio.run(scenario())


def test_closing_at_first_stream_event_does_not_create_bot(runtime_factory):
    async def scenario():
        runtime = runtime_factory.make()
        stream = runtime.stream(request())
        assert (await asyncio.create_task(anext(stream))).type == "run.started"
        run = runtime_factory.runs[0]
        assert run.snapshot().state == RunState.QUEUED
        await asyncio.create_task(stream.aclose())
        assert run.snapshot().outcome.state == RunState.CANCELLED
        assert run.snapshot().started_at is None
        assert not runtime_factory.bots and current_run_context() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("queued_stream", [False, True])
def test_cancel_queued_run_preserves_active_context_and_does_not_build_bot(
    runtime_factory, queued_stream
):
    async def scenario():
        runtime = runtime_factory.make(mode="stall")
        first = runtime.stream(request("one"))
        await anext(first)
        await asyncio.create_task(anext(first))
        if queued_stream:
            second = runtime.stream(request("two"))
            await anext(second)
            pending = asyncio.create_task(anext(second))
        else:
            pending = asyncio.create_task(runtime.run(request("two")))
        await asyncio.sleep(0)
        assert len(runtime_factory.runs) == 2 and len(runtime_factory.bots) == 1
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        queued = runtime_factory.runs[1].snapshot()
        assert queued.outcome.state == RunState.CANCELLED and queued.started_at is None
        assert runtime_factory.runs[0].snapshot().state == RunState.RUNNING
        assert runtime._lock.locked()
        await asyncio.create_task(first.aclose())
        assert runtime_factory.bots[0].closed
        assert runtime_factory.runs[0].snapshot().outcome.state == RunState.CANCELLED
        assert not runtime._lock.locked() and current_run_context() is None

    asyncio.run(scenario())


def test_setup_failure_finishes_state_and_keeps_error_off_wire(
    runtime_factory, monkeypatch
):
    async def scenario():
        def broken(*args, **kwargs):
            raise RuntimeError("private-assembly-error")

        monkeypatch.setattr(configured, "build_bot", broken)
        runtime = runtime_factory.make()
        events = [event async for event in runtime.stream(request())]
        assert [
            event.type
            for event in events
            if event.type
            not in {"budget.updated", "harness.decision", "harness.warning"}
        ] == ["run.started", "run.failed"]
        assert (
            runtime_factory.runs[0].snapshot().outcome.reason == StopReason.SETUP_FAILED
        )
        assert not runtime._lock.locked() and current_run_context() is None

    asyncio.run(scenario())


def test_cancellation_uses_shielded_cleanup_before_finishing_state(runtime_factory):
    async def scenario():
        runtime = runtime_factory.make(mode="stall")
        with anyio.CancelScope() as scope:

            async def cancel_when_started():
                while not runtime_factory.bots:
                    await asyncio.sleep(0)
                await runtime_factory.bots[0].started.wait()
                scope.cancel()

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(cancel_when_started)
                await runtime.run(request())
        run = runtime_factory.runs[0]
        assert run.snapshot().outcome.state == RunState.CANCELLED
        assert runtime_factory.bots[0].closed
        assert not runtime._lock.locked() and current_run_context() is None

    asyncio.run(scenario())


def test_cleanup_error_during_generator_close_never_emits_another_terminal(
    runtime_factory,
):
    async def scenario():
        runtime = runtime_factory.make(mode="stall", close_error=True)
        source = runtime.stream(request())
        await anext(source)
        while (event := await asyncio.create_task(anext(source))).type != "text.delta":
            assert event.type in {
                "budget.updated",
                "harness.decision",
                "harness.warning",
            }
        with pytest.raises(RuntimeError, match="private-cleanup-error"):
            await asyncio.create_task(source.aclose())
        snapshot = runtime_factory.runs[0].snapshot()
        assert snapshot.outcome.state == RunState.CANCELLED
        assert snapshot.outcome.reason == StopReason.CANCELLED
        assert snapshot.cleanup_failed
        assert not runtime._lock.locked() and current_run_context() is None

    asyncio.run(scenario())


def run_real_sdk(program):
    root = Path(__file__).resolve().parents[2]
    preamble = (
        "import sys\nfrom pathlib import Path\n"
        f"sys.path.insert(0, {str(root / 'backend')!r})\n"
        "import nanobot\n"
        f"assert Path(nanobot.__file__).resolve() == Path({str(root / 'references/nanobot/nanobot/__init__.py')!r})\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", preamble + textwrap.dedent(program)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_real_sdk_task_inherits_context_and_original_session_history_continues():
    run_real_sdk(
        """
        import asyncio
        import json
        import tempfile
        from pydantic import SecretStr
        from app.harness import HarnessConfig, LifecyclePhase, RunState, current_run_context, current_run_controller
        from app.runtime.configured import ConfiguredNanobotRuntime
        from app.runtime.types import RunRequest, RuntimeConfig
        from nanobot.providers import factory
        from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage

        providers = []
        class Provider(LLMProvider):
            def __init__(self):
                super().__init__(provider_name="custom")
                self.context = current_run_context()
                self.controller = current_run_controller()
                self.messages = []
                self.closed = False
            async def chat(self, **kwargs):
                assert current_run_context() is self.context
                await asyncio.sleep(0)
                assert current_run_context() is self.context
                assert current_run_controller().snapshot().state == RunState.RUNNING
                self.messages = kwargs["messages"]
                return LLMResponse(content="safe-answer", usage=LLMUsage.reported(input_tokens=7, output_tokens=2))
            def get_default_model(self):
                return "audit-model"
            async def aclose(self):
                assert current_run_context() is self.context
                assert self.controller.snapshot().state == RunState.STOPPING
                assert self.controller.snapshot().outcome is None
                self.closed = True
        def make(settings):
            provider = Provider()
            providers.append(provider)
            return provider
        factory.make_provider = make

        async def scenario():
            with tempfile.TemporaryDirectory(prefix="agentcore-harness-sdk-") as tmp:
                runtime = ConfiguredNanobotRuntime(Path(tmp), harness=HarnessConfig(enabled=True))
                config = RuntimeConfig("tenant", "agent", "custom", "audit-model", api_key=SecretStr("synthetic-key"))
                first = RunRequest("first-user-message", "same-session", config=config, user_id="owner")
                result = await runtime.run(first)
                assert result.content == "safe-answer" and result.run_id == first.run_id
                second = RunRequest("second-user-message", "same-session", config=config, user_id="owner")
                source, events = runtime.stream(second), []
                while True:
                    try:
                        events.append(await asyncio.create_task(anext(source)))
                    except StopAsyncIteration:
                        break
                    assert current_run_context() is None
                assert events[0].type == "run.started" and events[-1].type == "run.completed"
                assert events[-1].data["content"] == "safe-answer"
                assert len(providers) == 2
                assert providers[0].context.run_id == first.run_id
                assert providers[1].context.run_id == second.run_id
                assert providers[0].context.scope_id != providers[1].context.scope_id
                assert "first-user-message" in json.dumps(providers[1].messages)
                for provider in providers:
                    assert provider.closed
                    snapshot = provider.controller.snapshot()
                    assert snapshot.outcome.state == RunState.COMPLETED
                    assert snapshot.lifecycle.count(LifecyclePhase.BEFORE_RUN) == 1
                    assert snapshot.lifecycle.count(LifecyclePhase.FINALLY) == 1
                    assert snapshot.lifecycle.count(LifecyclePhase.MODEL_REQUEST) == 1
                    assert snapshot.lifecycle.observer_failures == 0
                assert not runtime._lock.locked() and current_run_controller() is None
        asyncio.run(scenario())
        """
    )


@pytest.mark.parametrize("stage", ["loop", "facade"])
def test_partial_real_sdk_assembly_closes_the_last_successful_owner(stage):
    run_real_sdk(
        textwrap.dedent("""
        import asyncio
        import tempfile
        from unittest.mock import patch
        from pydantic import SecretStr
        from app.harness import HarnessConfig, RunState, StopReason, current_run_context, current_run_controller
        from app.runtime.configured import ConfiguredNanobotRuntime
        from app.runtime.types import RunRequest, RuntimeConfig
        from nanobot.providers import factory

        resources = []
        class Provider:
            def __init__(self):
                self.controller = current_run_controller()
                self.closed = False
            def set_llm_call_interceptor(self, interceptor):
                self.interceptor = interceptor
            async def aclose(self):
                assert current_run_context() is self.controller.context
                assert self.controller.snapshot().state == RunState.STOPPING
                self.closed = True
        class Loop:
            def __init__(self, provider):
                from nanobot.command.router import CommandRouter
                self.commands = CommandRouter()
                self.provider, self.closed = provider, False
            def register_runtime_context_provider(self, provider):
                self.runtime_context_provider = provider
            async def aclose(self):
                self.closed = True
                await self.provider.aclose()
        def make(settings):
            provider = Provider()
            resources.append(provider)
            return provider
        factory.make_provider = make
        """)
        + f"\nstage = {stage!r}\n"
        + """
async def scenario():
    with tempfile.TemporaryDirectory(prefix="agentcore-partial-sdk-") as tmp:
        runtime = ConfiguredNanobotRuntime(Path(tmp), harness=HarnessConfig(enabled=True))
        incoming = RunRequest("never-call-a-model", "session", user_id="owner", config=RuntimeConfig(
            "tenant", "agent", "custom", "audit-model", api_key=SecretStr("synthetic-key"),
        ))
        if stage == "loop":
            with patch("nanobot.agent.loop.AgentLoop.from_config", side_effect=RuntimeError("synthetic-failure")):
                events = [event async for event in runtime.stream(incoming)]
        else:
            loop = Loop(None)
            def from_config(*args, **kwargs):
                loop.provider = kwargs["provider"]
                return loop
            with patch("nanobot.agent.loop.AgentLoop.from_config", side_effect=from_config), \
                 patch("nanobot.Nanobot", side_effect=RuntimeError("synthetic-failure")):
                events = [event async for event in runtime.stream(incoming)]
            assert loop.closed
        assert [event.type for event in events if event.type not in {"budget.updated", "harness.decision", "harness.warning"}] == ["run.started", "run.failed"]
        assert len(resources) == 1 and resources[0].closed
        assert resources[0].controller.snapshot().outcome.reason == StopReason.SETUP_FAILED
        assert not runtime._lock.locked() and current_run_context() is None
asyncio.run(scenario())
"""
    )


def test_adapter_rejects_a_mismatched_request_before_invoking_sdk(runtime_factory):
    async def scenario():
        runtime = runtime_factory.make()
        incoming = request()
        async with runtime.adapter(incoming) as adapter:
            with pytest.raises(RuntimeError, match="context does not match"):
                await adapter.run(replace(incoming, user_id="different-owner"))
        assert runtime_factory.bots[0].calls == 0
        assert runtime_factory.runs[0].snapshot().outcome.state == RunState.FAILED
        assert current_run_context() is None and not runtime._lock.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["sync", "stream"])
@pytest.mark.parametrize("invalid", ["owner", "generation", "worker", "knowledge"])
def test_configured_runtime_requires_trusted_execution_before_assembly(
    runtime_factory, mode, invalid
):
    async def scenario():
        runtime = runtime_factory.make(enabled=False)
        incoming = request()
        match invalid:
            case "owner":
                incoming = replace(incoming, user_id=None)
            case "generation":
                incoming = replace(incoming, task_generation=1)
            case "worker":
                incoming = replace(incoming, task_id="task", task_generation=2)
            case "knowledge":
                from app.tasks.knowledge import TaskKnowledge

                async def unexpected(*args, **kwargs):
                    pytest.fail("Foreign snapshot must never admit external work")

                incoming = replace(
                    incoming,
                    task_id="task",
                    task_generation=2,
                    model_admission=unexpected,
                    tool_execution=unexpected,
                    task_knowledge=TaskKnowledge.load(
                        runtime.data_dir, incoming.config.tenant_id, "other-agent"
                    ),
                )
        if mode == "sync":
            with pytest.raises(RuntimeError, match="governance is unavailable"):
                await runtime.run(incoming)
        else:
            events = [event async for event in runtime.stream(incoming)]
            assert [
                event.type for event in events if event.type != "budget.updated"
            ] == ["run.started", "run.failed"]
            assert events[-1].data["code"] == "agent_execution_failed"
        assert not runtime_factory.bots
        assert not runtime._lock.locked()

    asyncio.run(scenario())


def test_context_binds_task_generation_and_rejects_foreign_scope():
    incoming = replace(request(), task_id="task", task_generation=2)
    context = RunContext.from_request(incoming, HarnessConfig())
    assert (context.task_id, context.task_generation) == ("task", 2)
    assert context.matches(incoming)
    assert not context.matches(replace(incoming, task_generation=1))
    with (
        pytest.raises(ValueError, match="Scope does not belong"),
        RunController(context).activate(replace(context, task_generation=1)),
    ):
        pytest.fail("stale task generation was activated")


def test_resource_release_failure_keeps_runtime_quarantined(
    runtime_factory, monkeypatch
):
    from app.harness.resources import RunResources, WorkerUnavailable

    def release(_):
        raise RuntimeError("fixture resource still owned")

    async def scenario():
        monkeypatch.setattr(RunResources, "release", release)
        runtime = runtime_factory.make(enabled=False)
        with pytest.raises(RuntimeError, match="fixture resource still owned"):
            await runtime.run(request())
        assert runtime_factory.bots[0].closed
        assert runtime.quarantined
        assert runtime_factory.runs[0].finish().reason == StopReason.CLEANUP_FAILED
        with pytest.raises(WorkerUnavailable):
            await runtime.run(request("other"))
        assert len(runtime_factory.bots) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("close_error", [False, True])
def test_trace_finishes_once_after_resources_and_uses_controller_outcome(
    runtime_factory, close_error
):
    from contextlib import nullcontext

    async def scenario():
        runtime = runtime_factory.make(mode="stall", close_error=close_error)
        traces = []

        class Trace:
            span = None
            trace_id = None

            def __init__(self):
                self.finished = []

            def activate(self):
                return nullcontext()

            def finish(self, status, usage):
                assert runtime_factory.bots[0].closed
                assert runtime_factory.runs[0].snapshot().outcome is not None
                self.finished.append(status)

        def start(incoming):
            trace = Trace()
            traces.append(trace)
            return trace

        runtime.observability = SimpleNamespace(start=start)
        source = runtime.stream(request())
        await anext(source)
        await asyncio.create_task(anext(source))
        if close_error:
            with pytest.raises(RuntimeError, match="private-cleanup-error"):
                await source.aclose()
        else:
            await source.aclose()
        assert traces[0].finished == ["cancelled"]

    asyncio.run(scenario())


def test_real_observability_wire_baseline_also_passes_with_harness_enabled():
    run_real_sdk(
        """
        import json
        import runpy
        import tempfile
        from functools import partial
        from app.harness import HarnessConfig
        from app.runtime import configured

        original = configured.ConfiguredNanobotRuntime
        configured.ConfiguredNanobotRuntime = partial(original, harness=HarnessConfig(enabled=True))
        root = Path.cwd()
        with tempfile.TemporaryDirectory(prefix="agentcore-harness-otlp-") as tmp:
            output = Path(tmp) / "baseline.json"
            sys.argv = [str(root / "scripts/observability_baseline.py"), "--output", str(output)]
            runpy.run_path(sys.argv[0], run_name="__main__")
            report = json.loads(output.read_text())
            assert report["privacy_assertions"] == "passed"
            assert report["context_cleanup"] == "passed"
            assert {row["scenario"] for row in report["scenarios"]} >= {
                "NORMAL", "SSE", "TOOL", "ANTHROPIC", "ANTHROPIC-SSE",
                "FAIL", "DISCONNECT", "EXPORT-FAIL", "DISABLED", "TOOL-DENIED",
            }
        """
    )
