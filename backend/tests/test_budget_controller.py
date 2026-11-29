"""Real native attempt admission, root accounting and bounded resource ownership."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError

import pytest
from app.harness import (
    HarnessConfig,
    RunContext,
    RunController,
    StopReason,
    current_run_controller,
)
from app.harness.budget import BudgetLedger, BudgetLimitError
from app.harness.governance import BudgetExecutionError, ToolGovernance
from app.harness.resources import CleanupTimeoutError, WorkerUnavailable
from app.runtime import configured
from app.runtime.types import RunRequest, RuntimeConfig
from loguru import logger
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.message import MessageTool
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage
from pydantic import SecretStr, ValidationError

logger.disable("nanobot")
PRIVATE = "PRIVATE-PROMPT-KEY-ERROR-RESULT"


@contextmanager
def active(**options):
    request = RunRequest(PRIVATE, "session", user_id="owner")
    run = RunController(
        RunContext.from_request(request, HarnessConfig(enabled=True, **options))
    )
    run.queue()
    run.start()
    governance = ToolGovernance(run)
    with run.activate():
        yield run, governance


class Provider(LLMProvider):
    _CHAT_RETRY_DELAYS = (0, 0)

    def __init__(self, responses=None, on_call=None):
        super().__init__(provider_name="custom")
        self.responses = list(
            responses
            or [
                LLMResponse(
                    content="answer",
                    usage=LLMUsage.reported(input_tokens=5, output_tokens=2),
                )
            ]
        )
        self.on_call = on_call
        self.calls = []
        self.closed = False
        self.controller = current_run_controller()

    def get_default_model(self):
        return "test-model"

    async def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.on_call:
            await self.on_call()
        return self.responses.pop(0)

    async def aclose(self):
        self.closed = True


def incoming(text="prompt", session="session"):
    return RunRequest(
        text,
        session,
        user_id="owner",
        config=RuntimeConfig(
            "tenant",
            "agent",
            "custom",
            "test-model",
            api_key=SecretStr("synthetic-key"),
        ),
    )


def runtime_with(monkeypatch, tmp_path, options, make=None, *, enabled=True):
    from nanobot.providers import factory

    providers = []

    def create(settings):
        provider = make() if make else Provider()
        providers.append(provider)
        return provider

    monkeypatch.setattr(factory, "make_provider", create)
    runtime = configured.ConfiguredNanobotRuntime(
        tmp_path, harness=HarnessConfig(enabled=enabled, **options)
    )
    return runtime, providers


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_model_attempts", -1),
        ("max_tool_calls", True),
        ("max_total_tokens", 0),
        ("max_total_tokens", "10"),
        ("execution_timeout_s", 0),
        ("execution_timeout_s", float("nan")),
        ("cleanup_timeout_s", float("inf")),
        ("queue_timeout_s", False),
    ],
)
def test_budget_configuration_rejects_invalid_or_ambiguous_limits(field, value):
    with pytest.raises(ValidationError):
        HarnessConfig(**{field: value})


@pytest.mark.parametrize("kind", ["model", "tool"])
def test_threads_competing_for_last_attempt_get_exactly_one_reservation(kind):
    ledger = BudgetLedger(
        HarnessConfig(max_model_attempts=1, max_tool_calls=1), clock=lambda: 0
    )
    ledger.start(0)

    def reserve(_):
        try:
            return ledger.reserve(kind)[0]
        except BudgetLimitError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        tickets = list(pool.map(reserve, range(24)))
    assert len([ticket for ticket in tickets if ticket is not None]) == 1
    assert ledger.snapshot().active_reservations == 1
    ledger.settle(1)
    ledger.settle(1, reported=100, estimated=0)
    assert ledger.snapshot().active_reservations == 0
    assert (
        ledger.snapshot().model_attempts
        if kind == "model"
        else ledger.snapshot().tool_calls
    ) == 1


def test_token_reservations_clamp_output_share_capacity_and_settle_once():
    ledger = BudgetLedger(HarnessConfig(max_total_tokens=100), clock=lambda: 0)
    ledger.start(0)
    ticket, output = ledger.reserve("model", input_tokens=30, max_output=90)
    assert output == 70 and ledger.snapshot().reserved_tokens == 100
    assert ledger.snapshot().total_tokens is None
    with pytest.raises(BudgetLimitError, match="configured"):
        ledger.reserve("model", input_tokens=1, max_output=1)
    ledger.settle(ticket, reported=15, estimated=5)
    ledger.settle(ticket, reported=500, estimated=0)
    assert ledger.snapshot().total_tokens == 20
    second, output = ledger.reserve("model", input_tokens=10, max_output=90)
    assert output == 70
    ledger.settle(second, reported=90, estimated=0)
    assert ledger.snapshot().total_tokens == 110  # Usage may exceed a local estimate.
    with pytest.raises(BudgetLimitError):
        ledger.reserve("model", input_tokens=1, max_output=1)
    with pytest.raises(FrozenInstanceError):
        ledger.snapshot().model_attempts = 0


@pytest.mark.parametrize("known", [False, True])
def test_unknown_usage_never_turns_into_zero_and_blocks_next_token_limited_call(known):
    ledger = BudgetLedger(HarnessConfig(max_total_tokens=100), clock=lambda: 0)
    ledger.start(0)
    ticket, _ = ledger.reserve("model", input_tokens=10, max_output=10)
    ledger.settle(
        ticket, reported=10 if known else None, estimated=0 if known else None
    )
    facts = ledger.snapshot()
    assert facts.total_tokens == (10 if known else None)
    assert facts.unknown_usage_calls == (0 if known else 1)
    if not known:
        with pytest.raises(BudgetLimitError) as error:
            ledger.reserve("model", input_tokens=10, max_output=10)
        assert error.value.reason == "usage_unavailable"


def test_execution_deadline_starts_at_admission_not_queue_time_and_closes_admission():
    now = [10.0]
    ledger = BudgetLedger(
        HarnessConfig(execution_timeout_s=2.0, queue_timeout_s=3.0),
        clock=lambda: now[0],
    )
    ledger.queue(10)
    now[0] = 12
    assert ledger.queue_remaining() == 1
    ledger.start(12)
    assert ledger.remaining() == 2
    now[0] = 14
    with pytest.raises(BudgetLimitError) as error:
        ledger.reserve("model")
    assert error.value.reason == "deadline_exceeded"
    assert ledger.snapshot().model_attempts == 0
    ledger.close()
    with pytest.raises(BudgetLimitError):
        ledger.reserve("tool")


@pytest.mark.parametrize("streaming", [False, True])
def test_native_retry_cannot_spend_another_attempt_and_does_not_replace_observer(
    streaming,
):
    async def scenario():
        with active(max_model_attempts=1) as (run, governance):
            error = LLMResponse(
                content=PRIVATE,
                finish_reason="error",
                error_kind="connection",
                error_should_retry=True,
            )
            provider, records = (
                Provider([error, LLMResponse(content="must-not-call")]),
                [],
            )
            provider.set_llm_call_observer(records.append)
            provider.set_llm_call_interceptor(governance.model_attempt)
            call = (
                provider.chat_stream_with_retry
                if streaming
                else provider.chat_with_retry
            )
            with pytest.raises(BudgetExecutionError) as failure:
                await call(messages=[{"role": "user", "content": PRIVATE}])
            assert failure.value.reason == "budget_exceeded" and PRIVATE not in str(
                failure.value
            )
            assert len(provider.calls) == len(records) == 1
            facts = run.snapshot().budget
            assert facts.model_attempts == facts.unknown_usage_calls == 1
            assert facts.active_reservations == facts.reserved_tokens == 0
            assert run.snapshot().stop_reason == StopReason.BUDGET_EXCEEDED
            await run.resources.cleanup(provider.aclose)
            assert provider.closed

    asyncio.run(scenario())


def test_actual_native_usage_partitions_are_settled_without_new_spans_or_observers():
    async def scenario():
        with active() as (run, governance):
            provider = Provider(
                [
                    LLMResponse(
                        content="answer",
                        usage=LLMUsage.estimated(input_tokens=5, output_tokens=2),
                    )
                ]
            )
            provider.set_llm_call_interceptor(governance.model_attempt)
            assert provider._llm_call_observer is None
            await provider.chat_with_retry(
                messages=[{"role": "user", "content": PRIVATE}]
            )
            facts = run.snapshot().budget
            assert (
                facts.total_tokens == facts.estimated_tokens == 7
                and facts.reported_tokens == 0
            )
            assert facts.unknown_usage_calls == facts.active_reservations == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("fail", [False, True])
def test_tool_errors_consume_attempt_and_denied_calls_do_not_reserve(fail):
    async def scenario():
        deliveries = []

        async def send(message):
            deliveries.append(message)
            if fail:
                raise RuntimeError(PRIVATE)

        with (
            active(max_tool_calls=1) as (run, governance),
            request_context(
                RequestContext(
                    channel="cli",
                    chat_id="direct",
                    session_key="agentcore:session",
                    log_content=False,
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            denied = await registry.execute(
                "message", {"content": PRIVATE, "chat_id": "other"}
            )
            assert (
                denied.error_code == "policy_denied"
                and run.snapshot().budget.tool_calls == 0
            )
            first = await registry.execute("message", {"content": PRIVATE})
            assert bool(getattr(first, "is_error", False)) == fail
            with pytest.raises(BudgetExecutionError):
                await registry.execute("message", {"content": PRIVATE})
            assert len(deliveries) == 1
            assert (
                run.snapshot().budget.tool_calls == 1
                and run.snapshot().budget.active_reservations == 0
            )

    asyncio.run(scenario())


def test_provider_interceptor_clamps_real_request_and_unknown_usage_blocks_next(
    monkeypatch,
):
    from nanobot.utils import helpers

    monkeypatch.setattr(
        helpers,
        "estimate_prompt_tokens_chain",
        lambda *args: (30, "controlled-estimate"),
    )

    async def scenario():
        with active(max_total_tokens=50) as (run, governance):
            provider = Provider([LLMResponse(content="answer")])
            provider.set_llm_call_interceptor(governance.model_attempt)
            await provider.chat_with_retry(
                messages=[{"role": "user", "content": PRIVATE}], max_tokens=100
            )
            assert provider.calls[0]["max_tokens"] == 20
            assert provider.generation.max_tokens != 20  # Per-attempt kwargs only.
            with pytest.raises(BudgetExecutionError) as error:
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": PRIVATE}]
                )
            assert (
                error.value.reason == "usage_unavailable" and len(provider.calls) == 1
            )
            assert run.snapshot().budget.total_tokens is None

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_deadline_stops_silent_real_sdk_and_cleanup_allows_next_run(
    monkeypatch, tmp_path, streaming, enabled
):
    async def scenario():
        block = True

        async def request():
            if block:
                await asyncio.Event().wait()

        runtime, providers = runtime_with(
            monkeypatch,
            tmp_path,
            {"execution_timeout_s": 0.3, "cleanup_timeout_s": 0.2},
            lambda: Provider(on_call=request),
            enabled=enabled,
        )
        started = asyncio.get_running_loop().time()
        if streaming:
            events = [event async for event in runtime.stream(incoming())]
            assert (
                events[-1].type == "run.failed"
                and events[-1].data["stop_reason"] == "deadline_exceeded"
            )
        else:
            with pytest.raises((BudgetLimitError, BudgetExecutionError)):
                await runtime.run(incoming())
        assert asyncio.get_running_loop().time() - started < 1.5
        run = providers[0].controller
        assert run.snapshot().outcome.reason == StopReason.DEADLINE_EXCEEDED
        assert (
            run.snapshot().budget.model_attempts == 1
            and run.snapshot().budget.active_reservations == 0
        )
        assert run.snapshot().budget.unknown_usage_calls == 1
        assert providers[0].closed and runtime._quarantine is None
        assert not runtime._lock.locked() and current_run_controller() is None
        block = False
        assert (await runtime.run(incoming("next"))).content == "answer"
        assert providers[-1].closed

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [False, True])
def test_queue_deadline_never_constructs_waiting_bot_and_cancellation_settles_once(
    monkeypatch, tmp_path, enabled
):
    async def scenario():
        started = asyncio.Event()

        async def blocked():
            started.set()
            await asyncio.Event().wait()

        runtime, providers = runtime_with(
            monkeypatch,
            tmp_path,
            {"queue_timeout_s": 0.03, "execution_timeout_s": 1.0},
            lambda: Provider(on_call=blocked),
            enabled=enabled,
        )
        active_task = asyncio.create_task(runtime.run(incoming()))
        await started.wait()
        events = [event async for event in runtime.stream(incoming("queued", "other"))]
        assert events[-1].data["code"] == "queue_timeout" and len(providers) == 1
        active_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active_task
        run = providers[0].controller
        assert run.snapshot().outcome.reason == StopReason.CANCELLED
        assert (
            run.snapshot().budget.unknown_usage_calls == 1
            and run.snapshot().budget.active_reservations == 0
        )
        assert providers[0].closed and runtime._quarantine is None

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [False, True])
def test_hard_model_limit_remains_active_in_the_platform_runtime(
    monkeypatch, tmp_path, enabled
):
    async def scenario():
        runtime, providers = runtime_with(
            monkeypatch, tmp_path, {"max_model_attempts": 0}, enabled=enabled
        )
        events = [event async for event in runtime.stream(incoming())]
        assert events[-1].data["code"] == "budget_exceeded"
        assert len(providers) == 1 and providers[0].closed
        assert not providers[0].calls

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [1, 2])
@pytest.mark.parametrize("streaming", [False, True])
def test_real_fallback_leaves_share_root_budget_and_control_errors_propagate(
    limit, streaming
):
    from nanobot.config.schema import ModelPresetConfig
    from nanobot.providers.fallback_provider import FallbackProvider

    async def scenario():
        with active(max_model_attempts=limit) as (run, governance):
            primary = Provider(
                [
                    LLMResponse(
                        content=PRIVATE,
                        finish_reason="error",
                        error_kind="connection",
                        error_should_retry=True,
                    )
                ]
            )
            primary._CHAT_RETRY_DELAYS = ()
            leaf = Provider()
            fallback = FallbackProvider(
                primary,
                [ModelPresetConfig(model="fallback", provider="custom")],
                lambda preset: leaf,
            )
            observations = []
            fallback.set_llm_call_observer(observations.append)
            fallback.set_llm_call_interceptor(governance.model_attempt)
            call = (
                fallback.chat_stream_with_retry
                if streaming
                else fallback.chat_with_retry
            )
            try:
                if limit == 1:
                    with pytest.raises(BudgetExecutionError):
                        await call(messages=[{"role": "user", "content": PRIVATE}])
                    assert not leaf.calls
                else:
                    assert (
                        await call(messages=[{"role": "user", "content": PRIVATE}])
                    ).content == "answer"
                    assert len(leaf.calls) == 1
                assert len(primary.calls) == 1
                assert (
                    run.snapshot().budget.model_attempts == len(observations) == limit
                )
                assert run.snapshot().budget.active_reservations == 0
            finally:
                await fallback.aclose()

    asyncio.run(scenario())


def test_two_child_scopes_cannot_both_take_the_last_model_slot():
    async def scenario():
        with active(max_model_attempts=1) as (run, governance):
            provider = Provider()
            provider.set_llm_call_interceptor(governance.model_attempt)

            async def child():
                with run.activate(run.context.child()):
                    try:
                        await provider.chat_with_retry(
                            messages=[{"role": "user", "content": PRIVATE}]
                        )
                        return True
                    except BudgetExecutionError:
                        return False

            results = await asyncio.gather(child(), child())
            assert sorted(results) == [False, True] and len(provider.calls) == 1
            assert run.snapshot().budget.model_attempts == 1
            assert run.snapshot().budget.active_reservations == 0

    asyncio.run(scenario())


def test_real_runner_extra_finalization_cannot_escape_model_budget():
    from nanobot.agent.hook import AgentHook
    from nanobot.agent.runner import AgentRunner, AgentRunSpec
    from nanobot.agent.tools.base import Tool
    from nanobot.agent.tools.registry import ToolRegistry
    from nanobot.providers.base import ToolCallRequest
    from nanobot.utils.llm_runtime import LLMRuntime

    class SmallTool(Tool):
        name = "small"
        description = "constant"
        parameters = property(lambda self: {"type": "object", "properties": {}})

        async def execute(self, **kwargs):
            return "ok"

    async def scenario():
        with active(max_model_attempts=1) as (run, governance):
            provider = Provider(
                [
                    LLMResponse(
                        content=None,
                        tool_calls=[
                            ToolCallRequest(id="call", name="small", arguments={})
                        ],
                    )
                ]
            )
            provider.set_llm_call_interceptor(governance.model_attempt)
            registry = ToolRegistry()
            registry.register(SmallTool())

            async def unexpected_summary(*args, **kwargs):
                raise AssertionError("small input should not compact")

            spec = AgentRunSpec(
                initial_messages=[{"role": "user", "content": "run"}],
                tools=registry,
                runtime=LLMRuntime.capture(
                    provider, "model", context_window_tokens=20000
                ),
                max_iterations=1,
                max_tool_result_chars=2000,
                hook=AgentHook(),
                consolidate_history=unexpected_summary,
            )
            with pytest.raises(BudgetExecutionError):
                await AgentRunner().run(spec)
            assert len(provider.calls) == run.snapshot().budget.model_attempts == 1
            assert run.snapshot().stop_reason == StopReason.BUDGET_EXCEEDED

    asyncio.run(scenario())


def test_native_summary_raw_fallback_does_not_reopen_root_budget(monkeypatch, tmp_path):
    from nanobot.utils.llm_runtime import LLMRuntime

    async def scenario():
        runtime, providers = runtime_with(
            monkeypatch, tmp_path, {"max_model_attempts": 1}
        )
        request = incoming()
        async with runtime.adapter(request) as adapter:
            run = adapter.controller
            with run.activate():
                provider = providers[0]
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": PRIVATE}]
                )
                summary = await adapter.bot._loop.consolidator.summarize_transcript(
                    [{"role": "user", "content": "accepted-history"}],
                    None,
                    runtime=LLMRuntime.capture(
                        provider, "test-model", context_window_tokens=20000
                    ),
                    session_key="agentcore:session",
                    tools=[],
                    persist=False,
                )
                assert summary and "RAW" in summary
                with pytest.raises(BudgetExecutionError):
                    await provider.chat_with_retry(
                        messages=[{"role": "user", "content": "no-more"}]
                    )
                assert len(provider.calls) == run.snapshot().budget.model_attempts == 1
                assert run.snapshot().stop_reason == StopReason.BUDGET_EXCEEDED
        assert providers[0].closed

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
def test_cleanup_timeout_quarantines_worker_and_retains_resources(
    monkeypatch, tmp_path, streaming, enabled
):
    async def scenario():
        class SlowClose(Provider):
            async def aclose(self):
                await asyncio.Event().wait()

        runtime, providers = runtime_with(
            monkeypatch,
            tmp_path,
            {"cleanup_timeout_s": 0.03},
            SlowClose,
            enabled=enabled,
        )
        start = asyncio.get_running_loop().time()
        if streaming:
            events = [event async for event in runtime.stream(incoming())]
            assert events[-1].data["code"] == "cleanup_timeout"
        else:
            with pytest.raises(CleanupTimeoutError):
                await runtime.run(incoming())
        assert asyncio.get_running_loop().time() - start < 1
        run = providers[0].controller
        assert (
            run.snapshot().cleanup_failed
            and run.snapshot().outcome.reason == StopReason.CLEANUP_TIMEOUT
        )
        assert runtime._quarantine is run.resources and run.resources._resources
        assert not providers[0].closed
        with pytest.raises(WorkerUnavailable):
            await runtime.run(incoming("must-not-construct"))
        assert len(providers) == 1
        # Changing the feature flag cannot make a poisoned worker reusable.
        runtime.harness = HarnessConfig(enabled=False)
        with pytest.raises(WorkerUnavailable):
            await runtime.run(incoming("still-unavailable"))
        assert len(providers) == 1

    asyncio.run(scenario())


def test_noncooperative_execution_returns_within_deadlines_and_stays_owned(
    monkeypatch, tmp_path
):
    async def scenario():
        release = asyncio.Event()

        async def resistant():
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

        runtime, providers = runtime_with(
            monkeypatch,
            tmp_path,
            {"execution_timeout_s": 0.1, "cleanup_timeout_s": 0.03},
            lambda: Provider(on_call=resistant),
        )
        start = asyncio.get_running_loop().time()
        try:
            events = [event async for event in runtime.stream(incoming())]
            assert (
                events[-1].type == "run.failed"
                and events[-1].data["code"] == "deadline_exceeded"
            )
            assert asyncio.get_running_loop().time() - start < 1
            run = providers[0].controller
            assert (
                run.snapshot().cleanup_failed
                and run.snapshot().outcome.reason == StopReason.DEADLINE_EXCEEDED
            )
            assert runtime._quarantine is run.resources and run.resources.pending > 0
            assert run.snapshot().budget.unknown_usage_calls == 1
            assert run.snapshot().budget.active_reservations == 0
            with pytest.raises(WorkerUnavailable):
                await runtime.run(incoming("next"))
            assert len(providers) == 1 and len(providers[0].calls) == 1
        finally:
            # The test owns the deliberately noncooperative coroutine. Releasing
            # it is not a production recovery path and does not unpoison worker.
            release.set()
            await asyncio.sleep(0.02)
            if runtime._quarantine is not None:
                pending = tuple(runtime._quarantine._tasks)
                if pending:
                    await asyncio.wait(pending, timeout=1)

    asyncio.run(scenario())


def test_partial_assembly_cleanup_has_a_deadline_and_cannot_reuse_worker(
    monkeypatch, tmp_path
):
    from nanobot.agent.loop import AgentLoop

    async def scenario():
        class SlowClose(Provider):
            async def aclose(self):
                await asyncio.Event().wait()

        runtime, providers = runtime_with(
            monkeypatch, tmp_path, {"cleanup_timeout_s": 0.03}, SlowClose
        )

        def broken(*args, **kwargs):
            raise RuntimeError(PRIVATE)

        monkeypatch.setattr(AgentLoop, "from_config", broken)
        events = [event async for event in runtime.stream(incoming())]
        assert events[-1].type == "run.failed" and PRIVATE not in str(events[-1].data)
        run = providers[0].controller
        assert run.snapshot().outcome.reason == StopReason.SETUP_FAILED
        assert run.snapshot().cleanup_failed and runtime._quarantine is run.resources
        with pytest.raises(WorkerUnavailable):
            await runtime.run(incoming("next"))
        assert len(providers) == 1

    asyncio.run(scenario())


def test_cleanup_operations_share_one_absolute_deadline():
    async def scenario():
        with active(cleanup_timeout_s=0.06) as (run, _):
            run.begin_cleanup()
            started = asyncio.get_running_loop().time()
            await run.resources.cleanup(lambda: asyncio.sleep(0.04))
            with pytest.raises(CleanupTimeoutError):
                await run.resources.cleanup(lambda: asyncio.sleep(0.04))
            assert asyncio.get_running_loop().time() - started < 0.12
            assert run.snapshot().cleanup_failed

    asyncio.run(scenario())


def test_real_native_child_attempt_cannot_escape_parent_provider_budget(
    monkeypatch, tmp_path
):
    from nanobot.utils.llm_runtime import LLMRuntime

    async def scenario():
        runtime, providers = runtime_with(
            monkeypatch, tmp_path, {"max_model_attempts": 1}
        )
        async with runtime.adapter(incoming()) as adapter:
            run = adapter.controller
            with run.activate():
                provider = providers[0]
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": PRIVATE}]
                )
                loop = adapter.bot._loop
                await loop.sessions.state.get("agentcore:session")
                # A trusted test-only bypass exercises the real native child
                # runner; the production factory always keeps creation closed.
                monkeypatch.setattr(loop.subagents, "_before_spawn", lambda: None)
                with run.activate(run.context.child()):
                    result = await loop.subagents.run_inline(
                        "controlled-child",
                        session_key="agentcore:session",
                        runtime=LLMRuntime.capture(
                            provider, "test-model", context_window_tokens=20000
                        ),
                    )
                assert result.is_error
                assert len(provider.calls) == run.snapshot().budget.model_attempts == 1
                assert run.snapshot().stop_reason == StopReason.BUDGET_EXCEEDED
                assert run.snapshot().budget.active_reservations == 0
        assert providers[0].closed

    asyncio.run(scenario())


@pytest.mark.parametrize("opaque", [False, True])
def test_unknown_input_or_opaque_context_is_rejected_before_provider_call(
    monkeypatch, opaque
):
    from nanobot.providers.base import ProviderCallContext, ProviderConversationState
    from nanobot.utils import helpers

    async def scenario():
        with active(max_total_tokens=100) as (run, governance):
            provider = Provider()
            provider.set_llm_call_interceptor(governance.model_attempt)
            monkeypatch.setattr(
                helpers,
                "estimate_prompt_tokens_chain",
                lambda *args: (10 if opaque else 0, "none"),
            )
            state = (
                ProviderConversationState(
                    kind="responses", provider="custom", model="model", version=1
                )
                if opaque
                else None
            )
            with pytest.raises(BudgetExecutionError) as error:
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": "delta"}],
                    provider_context=ProviderCallContext(conversation_state=state),
                )
            assert error.value.reason == "usage_unavailable"
            assert not provider.calls and run.snapshot().budget.model_attempts == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["reserve", "settle"])
def test_budget_system_failure_is_a_native_control_exception_not_retryable(
    monkeypatch, stage
):
    async def scenario():
        with active() as (run, governance):

            def broken(*args, **kwargs):
                raise RuntimeError(PRIVATE)

            monkeypatch.setattr(run.budget, stage, broken)
            provider = Provider()
            provider.set_llm_call_interceptor(governance.model_attempt)
            with pytest.raises(BudgetExecutionError) as error:
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": PRIVATE}]
                )
            assert PRIVATE not in str(error.value)
            assert run.snapshot().stop_reason == StopReason.EXECUTION_FAILED
            assert len(provider.calls) == (1 if stage == "settle" else 0)
            with pytest.raises(BudgetExecutionError):
                await provider.chat_with_retry(
                    messages=[{"role": "user", "content": "no-more"}]
                )
            assert len(provider.calls) == (1 if stage == "settle" else 0)

    asyncio.run(scenario())


def test_tool_reservation_failure_stops_run_without_executing_or_recovering(
    monkeypatch,
):
    async def scenario():
        delivered = []

        async def send(message):
            delivered.append(message)

        with (
            active() as (run, governance),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))

            def broken(*args, **kwargs):
                raise RuntimeError(PRIVATE)

            monkeypatch.setattr(run.budget, "reserve", broken)
            with pytest.raises(BudgetExecutionError) as error:
                await registry.execute("message", {"content": PRIVATE})
            assert not delivered and PRIVATE not in str(error.value)
            assert run.snapshot().stop_reason == StopReason.EXECUTION_FAILED

    asyncio.run(scenario())


def test_expired_owned_wait_records_stop_before_invoking_operation():
    async def scenario():
        invoked = []
        with active(execution_timeout_s=0.005) as (run, _):
            await asyncio.sleep(0.01)

            async def forbidden():
                invoked.append(True)

            with pytest.raises(BudgetLimitError):
                await run.resources.execute(forbidden)
            assert not invoked
            assert run.snapshot().stop_reason == StopReason.DEADLINE_EXCEEDED

    asyncio.run(scenario())


def test_repeated_cancellation_cannot_extend_cleanup_or_erase_first_reason():
    async def scenario():
        with active(cleanup_timeout_s=0.05) as (run, _):
            run.begin_cleanup()
            started = asyncio.get_running_loop().time()
            cleanup = asyncio.create_task(
                run.resources.cleanup(lambda: asyncio.sleep(1))
            )
            await asyncio.sleep(0.01)
            cleanup.cancel()
            await asyncio.sleep(0.01)
            cleanup.cancel()
            with pytest.raises(CleanupTimeoutError):
                await cleanup
            assert asyncio.get_running_loop().time() - started < 0.2
            assert run.snapshot().stop_reason == StopReason.CANCELLED
            assert run.snapshot().cleanup_failed
            await asyncio.sleep(0)

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
def test_native_iteration_exhaustion_is_failure_on_governed_adapter(
    sdk, bot_factory, enabled, streaming
):
    from app.runtime.adapters.nanobot import NanobotRuntimeAdapter

    async def scenario():
        with active() as (run, governance):
            governance.bind_commands(lambda text: None)
            request = RunRequest(
                PRIVATE, "session", run_id=run.context.run_id, user_id="owner"
            )
            result = sdk.RunResult(content="incomplete", stop_reason="max_iterations")
            if streaming:
                bot = bot_factory(
                    [sdk.StreamEvent(type="run.completed", result=result)]
                )
            else:

                class Bot:
                    async def run(self, *args, **kwargs):
                        return result

                bot = Bot()
            # The shared SDK transport fixture has no hook extension parameter.
            if streaming:
                original = bot.run_streamed

                async def streamed(message, *, session_key, hooks=None):
                    return await original(message, session_key=session_key)

                bot.run_streamed = streamed
            adapter = NanobotRuntimeAdapter(
                bot,
                controller=run if enabled else None,
                governance=governance if enabled else None,
            )
            if streaming:
                events = [event async for event in adapter.stream(request)]
                assert events[-1].type == ("run.failed" if enabled else "run.completed")
            elif enabled:
                with pytest.raises(BudgetLimitError):
                    await adapter.run(request)
            else:
                assert (await adapter.run(request)).stop_reason == "max_iterations"
            if enabled:
                assert run.snapshot().stop_reason == StopReason.BUDGET_EXCEEDED
                assert run.finish().native_stop_reason == "max_iterations"

    asyncio.run(scenario())


def test_expired_queue_before_resume_does_not_acquire_even_an_idle_worker(
    monkeypatch, tmp_path
):
    async def scenario():
        runtime, providers = runtime_with(
            monkeypatch, tmp_path, {"queue_timeout_s": 0.005}
        )
        source = runtime.stream(incoming())
        assert (await anext(source)).type == "run.started"
        await asyncio.sleep(0.01)
        rest = [event async for event in source]
        assert rest[-1].data["code"] == "queue_timeout"
        assert not providers and not runtime._lock.locked()

    asyncio.run(scenario())
