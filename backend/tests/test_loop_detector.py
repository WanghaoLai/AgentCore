"""Bounded private loop evidence and real native execution integration."""

import asyncio
import json
from dataclasses import FrozenInstanceError, asdict

import pytest
from app.harness import (
    HarnessConfig,
    RunContext,
    RunController,
    StopReason,
    current_run_context,
)
from app.harness.governance import LoopExecutionError, ToolGovernance
from app.harness.loops import (
    HISTORY_SIZE,
    MAX_BYTES,
    MAX_PENDING,
    MAX_SCOPES,
    FingerprintLimitError,
    LoopAction,
    LoopDetector,
    LoopStateError,
)
from app.runtime.types import RunRequest
from loguru import logger
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.message import MessageTool
from pydantic import ValidationError

PRIVATE = "PRIVATE-PROMPT-ARGUMENT-RESULT-ERROR-KEY"
logger.disable("nanobot")


def detector(**options):
    return LoopDetector(HarnessConfig(enabled=True, **options))


def completed(
    guard,
    params=None,
    outcome=PRIVATE,
    *,
    identity="probe",
    scope="root",
    read_only=False,
    error=True,
    error_code=None,
):
    admission = guard.before(
        scope, identity, {} if params is None else params, read_only=read_only
    )
    warning = False
    if admission.action == LoopAction.ALLOW:
        warning = guard.complete(
            admission.ticket, outcome, error=error, error_code=error_code
        )
    return admission.action, warning


def controller(**options):
    request = RunRequest(PRIVATE, "session", user_id="owner")
    run = RunController(
        RunContext.from_request(request, HarnessConfig(enabled=True, **options))
    )
    run.queue()
    run.start()
    return run


@pytest.mark.parametrize(
    "options",
    [
        {"loop_detection": 1},
        {"loop_warn_after": True},
        {"loop_warn_after": 1},
        {"loop_warn_after": 5},
        {"loop_deny_after": 8},
        {"loop_stop_after": 17},
        {"loop_warn_after": "3"},
    ],
)
def test_loop_configuration_is_strict_and_thresholds_are_ordered(options):
    with pytest.raises(ValidationError):
        HarnessConfig(**options)


def test_repeated_error_warns_once_then_denies_and_stops_before_execution():
    guard = detector()
    events = [completed(guard) for _ in range(8)]
    assert [action for action, _ in events] == [LoopAction.ALLOW] * 5 + [
        LoopAction.DENY
    ] * 2 + [LoopAction.STOP]
    assert [index for index, (_, warned) in enumerate(events, 1) if warned] == [3]
    facts = guard.snapshot()
    assert (
        facts.completed == 5
        and facts.warnings == 1
        and facts.denials == 3
        and facts.hard_stops == 1
    )
    assert facts.pending_calls == 0
    assert guard.before("other", "probe", {}, read_only=False).action == LoopAction.STOP


@pytest.mark.parametrize("changing_details", [False, True])
def test_structured_error_codes_are_stable_without_retaining_private_details(
    changing_details,
):
    guard = detector()
    for index in range(5):
        completed(
            guard,
            outcome=PRIVATE + (str(index) if changing_details else ""),
            error_code="private-error-code",
        )
    assert completed(guard)[0] == LoopAction.DENY
    state = repr(guard._scopes) + repr(guard._pending) + repr(guard.snapshot())
    assert PRIVATE not in state and "private-error-code" not in state


@pytest.mark.parametrize("same_arguments", [False, True])
def test_abab_only_matches_stable_failed_outcomes(same_arguments):
    guard = detector()
    for index in range(5):
        params = {} if same_arguments else {"page": index % 2}
        outcome = "error-" + str(index % 2)
        assert completed(guard, params, outcome)[0] == LoopAction.ALLOW
    assert (
        completed(guard, {} if same_arguments else {"page": 1}, "error-1")[0]
        == LoopAction.DENY
    )
    assert guard.snapshot().warnings == 1


@pytest.mark.parametrize(
    "values",
    [
        [{"offset": i} for i in range(30)],
        [{"path": "File" + str(i)} for i in range(30)],
        [{"query": "q", "page": i} for i in range(30)],
        [{"value": value} for value in (1, 1.0, "1", True, "A", "a", None)],
    ],
)
def test_exact_parameters_preserve_pagination_paths_case_and_json_number_types(values):
    guard = detector()
    for params in values:
        assert (
            completed(guard, params, read_only=True, error=False)[0] == LoopAction.ALLOW
        )
    assert guard.snapshot().warnings == guard.snapshot().denials == 0


def test_dictionary_key_order_is_canonical_but_private_keys_change_between_runs():
    left, right = detector(), detector()
    for index in range(5):
        completed(left, {"a": 1, "b": [2, 3]} if index % 2 else {"b": [2, 3], "a": 1})
    assert completed(left, {"a": 1, "b": [2, 3]})[0] == LoopAction.DENY
    completed(right, {"a": 1, "b": [2, 3]})
    assert (
        left._scopes["root"].history[0].action
        != right._scopes["root"].history[0].action
    )


def test_successful_writes_and_successful_state_changes_reset_evidence():
    guard = detector()
    for _ in range(5):
        completed(guard)
    assert completed(guard)[0] == LoopAction.DENY
    assert (
        completed(guard, {"different": True}, "write-ok", error=False)[0]
        == LoopAction.ALLOW
    )
    assert completed(guard)[0] == LoopAction.ALLOW
    assert guard.snapshot().history_entries == 1
    for value in ["old"] * 3 + ["new"] * 3 + ["final"]:
        assert (
            completed(guard, {"sample": True}, value, read_only=True, error=False)[0]
            == LoopAction.ALLOW
        )
    assert guard.snapshot().denials == 1


def test_successful_message_like_side_effects_are_not_mistaken_for_stagnation():
    guard = detector()
    for _ in range(100):
        assert completed(
            guard, outcome="constant-ack", read_only=False, error=False
        ) == (LoopAction.ALLOW, False)
    assert guard.snapshot().history_entries == 0 and guard.snapshot().hard_stops == 0


def test_readonly_polling_grace_is_finite_and_requires_time_between_admissions():
    clock = [0.0]
    guard = LoopDetector(HarnessConfig(enabled=True), clock=lambda: clock[0])
    for _ in range(8):
        assert completed(guard, read_only=True, error=False)[0] == LoopAction.ALLOW
        clock[0] += 0.1
    assert completed(guard, read_only=True, error=False)[0] == LoopAction.DENY
    busy = LoopDetector(HarnessConfig(enabled=True), clock=lambda: 0.0)
    for _ in range(5):
        completed(busy, read_only=True, error=False)
    assert completed(busy, read_only=True, error=False)[0] == LoopAction.DENY


def test_readonly_state_oscillation_is_progress_not_a_failed_abab_loop():
    guard = detector()
    for index in range(30):
        assert (
            completed(guard, outcome=str(index % 2), read_only=True, error=False)[0]
            == LoopAction.ALLOW
        )
    assert guard.snapshot().warnings == 0


def test_parent_child_and_other_runs_have_separate_histories():
    guard = detector()
    for _ in range(5):
        completed(guard, scope="parent")
    assert completed(guard, scope="child")[0] == LoopAction.ALLOW
    assert completed(detector(), scope="parent")[0] == LoopAction.ALLOW
    assert completed(guard, scope="parent")[0] == LoopAction.DENY


def test_history_pending_and_scope_storage_have_fixed_bounds_and_freeze_at_finish():
    guard = detector()
    for index in range(100):
        completed(
            guard, {"page": index}, outcome=str(index), read_only=True, error=False
        )
    assert guard.snapshot().history_entries == HISTORY_SIZE
    admissions = [
        guard.before("root", "probe", {"n": i}, read_only=False)
        for i in range(MAX_PENDING)
    ]
    with pytest.raises(LoopStateError):
        guard.before("root", "probe", {}, read_only=False)
    for admission in admissions:
        guard.abandon(admission.ticket)
    for index in range(MAX_SCOPES - 1):
        completed(guard, scope=str(index))
    with pytest.raises(LoopStateError):
        completed(guard, scope="overflow")
    guard.close()
    facts = guard.snapshot()
    assert facts.scopes == facts.history_entries == facts.pending_calls == 0
    assert guard._key == b""
    assert guard.complete(admissions[0].ticket, PRIVATE) is False
    assert guard.snapshot() == facts
    with pytest.raises(FrozenInstanceError):
        facts.completed = 0


@pytest.mark.parametrize(
    "params",
    [
        {"value": "x" * (MAX_BYTES + 1)},
        {"value": float("nan")},
        {1: "not-string-key"},
        {"value": object()},
        {"value": 1 << 2048},
        {"value": [None] * 2000},
        {"value": "\ud800"},
    ],
)
def test_unbounded_or_non_json_inputs_are_refused_before_tracking(params):
    guard = detector()
    with pytest.raises(FingerprintLimitError):
        completed(guard, params)
    assert guard.snapshot().rejected_inputs == 1
    assert guard.snapshot().pending_calls == guard.snapshot().history_entries == 0


def test_deep_or_cyclic_arguments_do_not_cause_unbounded_fingerprinting():
    guard = detector()
    value = []
    value.append(value)
    with pytest.raises(FingerprintLimitError):
        completed(guard, {"value": value})
    assert guard.snapshot().pending_calls == 0


@pytest.mark.parametrize("outcome", ["x" * (MAX_BYTES + 1), object()])
def test_oversized_or_opaque_results_are_unknown_not_equal_prefixes(outcome):
    guard = detector()
    for _ in range(12):
        assert completed(guard, outcome=outcome)[0] == LoopAction.ALLOW
    assert guard.snapshot().unknown_outcomes == 12
    assert guard.snapshot().history_entries == guard.snapshot().warnings == 0


@pytest.mark.parametrize("mode", ["result", "exception"])
def test_native_registry_warn_deny_and_hard_stop_do_not_double_charge_tool_budget(mode):
    async def scenario():
        run = controller()
        governance = ToolGovernance(run)
        executed = []

        async def send(message):
            executed.append(message)
            raise ValueError(PRIVATE)

        tool = MessageTool(send_callback=send)
        if mode == "exception":

            async def broken(**kwargs):
                executed.append(True)
                raise ValueError(PRIVATE)

            tool.execute = broken
        with (
            run.activate(),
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
            registry.register(tool)
            results = []
            for _ in range(7):
                results.append(await registry.execute("message", {"content": PRIVATE}))
            assert "Harness loop warning" in results[2]
            assert [result.error_code for result in results[-2:]] == [
                "loop_call_denied"
            ] * 2
            with pytest.raises(LoopExecutionError) as failure:
                await registry.execute("message", {"content": PRIVATE})
            assert PRIVATE not in str(failure.value)
            assert len(executed) == run.snapshot().budget.tool_calls == 5
            assert (
                run.snapshot().loops.pending_calls
                == run.snapshot().budget.active_reservations
                == 0
            )
            assert run.snapshot().stop_reason == StopReason.LOOP_DETECTED
            facts = asdict(run.snapshot().loops)
            assert PRIVATE not in json.dumps(facts)
            assert run.finish().reason == StopReason.LOOP_DETECTED
            assert run.snapshot().loops.history_entries == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["before", "complete"])
def test_detector_internal_failure_is_fail_closed_and_payload_free(monkeypatch, stage):
    async def scenario():
        run, executed = controller(), []
        governance = ToolGovernance(run)

        async def send(message):
            executed.append(True)

        def broken(*args, **kwargs):
            raise RuntimeError(PRIVATE)

        monkeypatch.setattr(run.loops, stage, broken)
        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            from app.harness.governance import GovernanceUnavailable

            with pytest.raises(GovernanceUnavailable) as error:
                await registry.execute("message", {"content": PRIVATE})
            assert PRIVATE not in str(error.value)
            assert len(executed) == (1 if stage == "complete" else 0)
            assert run.snapshot().loops.pending_calls == 0
            assert run.snapshot().stop_reason == StopReason.EXECUTION_FAILED

    asyncio.run(scenario())


def test_late_pre_progress_outcomes_cannot_recreate_a_stale_loop_episode():
    guard = detector()
    old = [guard.before("root", "read", {}, read_only=True) for _ in range(5)]
    completed(guard, identity="edit", error=False)
    for ticket in reversed(old):
        assert guard.complete(ticket.ticket, "stale-before-edit") is False
    assert (
        guard.snapshot().unknown_outcomes == 5 and guard.snapshot().history_entries == 0
    )
    assert (
        completed(
            guard, identity="read", outcome="after-edit", error=False, read_only=True
        )[0]
        == LoopAction.ALLOW
    )


def test_disabled_detector_does_not_fingerprint_or_restrict_tool_arguments():
    guard = detector(loop_detection=False)
    for _ in range(20):
        assert completed(guard, {"value": "x" * (MAX_BYTES + 1)}) == (
            LoopAction.ALLOW,
            False,
        )
    assert guard.snapshot().history_entries == guard.snapshot().warnings == 0


def test_native_restricted_and_late_registered_tools_keep_the_same_loop_boundary():
    async def scenario():
        run = controller()
        governance = ToolGovernance(run)

        async def send(message):
            raise RuntimeError(PRIVATE)

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            for _ in range(3):
                await registry.execute("message", {"content": PRIVATE})
            view = registry.restricted({"read_session"})
            assert view.get("message") is registry.get("message")
            # Replacement has the same audited capability identity, no proxy.
            view.register(MessageTool(send_callback=send))
            for _ in range(2):
                await view.execute("message", {"content": PRIVATE})
            assert (
                await view.execute("message", {"content": PRIVATE})
            ).error_code == "loop_call_denied"
            assert run.snapshot().budget.tool_calls == 5

    asyncio.run(scenario())


def test_cancelled_execution_releases_loop_ticket_without_claiming_no_progress():
    async def scenario():
        run = controller()
        governance = ToolGovernance(run)
        started = asyncio.Event()

        async def send(message):
            started.set()
            await asyncio.Event().wait()

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            task = asyncio.create_task(
                registry.execute("message", {"content": PRIVATE})
            )
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await run.resources.cleanup(lambda: asyncio.sleep(0))
            assert (
                run.snapshot().loops.pending_calls
                == run.snapshot().loops.completed
                == 0
            )
            assert run.snapshot().budget.tool_calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("recover", [False, True])
def test_real_sdk_loop_stop_or_recovery_preserves_pairs_privacy_and_one_tool_span(
    monkeypatch, tmp_path, streaming, recover
):
    from contextlib import nullcontext

    from app.runtime import configured
    from app.runtime.types import RuntimeConfig
    from nanobot.providers import factory
    from nanobot.providers.base import (
        LLMProvider,
        LLMResponse,
        LLMUsage,
        ToolCallRequest,
    )
    from pydantic import SecretStr

    async def scenario():
        created, executed, warnings_seen = [], [], []

        class Provider(LLMProvider):
            def __init__(self):
                super().__init__(provider_name="custom")
                from app.harness import current_run_controller

                self.controller = current_run_controller()
                self.calls = 0
                self.closed = False

            def get_default_model(self):
                return "model"

            async def chat(self, **kwargs):
                self.calls += 1
                assert (
                    " ".join(
                        str(msg.get("content", "")) for msg in kwargs["messages"]
                    ).count("Loop safeguard:")
                    == 1
                )
                planned = {
                    tc["id"]
                    for msg in kwargs["messages"]
                    for tc in msg.get("tool_calls", [])
                }
                settled = {
                    msg["tool_call_id"]
                    for msg in kwargs["messages"]
                    if msg["role"] == "tool"
                }
                assert planned == settled
                warning = any(
                    "Harness loop warning" in str(msg.get("content"))
                    for msg in kwargs["messages"]
                    if msg["role"] == "tool"
                )
                warnings_seen.append(warning)
                usage = LLMUsage.reported(input_tokens=5, output_tokens=2)
                if recover and warning:
                    return LLMResponse(content="changed-approach", usage=usage)
                return LLMResponse(
                    content=None,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCallRequest(
                            id="private-call-" + str(self.calls),
                            name="message",
                            arguments={"content": PRIVATE},
                        )
                    ],
                    usage=usage,
                )

            async def aclose(self):
                self.closed = True

        def make(settings):
            instance = Provider()
            created.append(instance)
            return instance

        monkeypatch.setattr(factory, "make_provider", make)
        original = configured.build_bot

        def build(*args, **kwargs):
            bot = original(*args, **kwargs)

            async def send(message):
                executed.append(message)
                raise ValueError(PRIVATE)

            bot._loop.tools.get("message").set_send_callback(send)
            return bot

        monkeypatch.setattr(configured, "build_bot", build)

        class Trace:
            span = object()
            trace_id = None

            def __init__(self):
                self.started, self.ended, self.open = [], [], set()
                self.finished = []
                self.blocked = []

            def activate(self):
                return nullcontext()

            def tool_start(self, call_id, public_call_id=None):
                assert public_call_id == call_id
                assert call_id not in self.started
                self.started.append(call_id)
                self.open.add(call_id)

            def tool_end(self, call_id, status="completed"):
                assert call_id in self.open
                self.open.remove(call_id)
                self.ended.append(call_id)

            def tool_blocked(self, reason):
                self.blocked.append(reason)

            def finish(self, status, usage):
                assert created[0].closed
                for call_id in tuple(self.open):
                    self.tool_end(call_id, "failed")
                self.finished.append(status)

        trace = Trace()
        from types import SimpleNamespace

        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path,
            harness=HarnessConfig(enabled=True),
            observability=SimpleNamespace(start=lambda request: trace),
        )
        request = RunRequest(
            "controlled",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        if streaming:
            events, source = [], runtime.stream(request)
            while True:
                try:
                    events.append(await asyncio.create_task(anext(source)))
                except StopAsyncIteration:
                    break
                assert current_run_context() is None
            assert events[-1].type == ("run.completed" if recover else "run.failed")
            if not recover:
                assert (
                    events[-1].data["stop_reason"]
                    == events[-1].data["code"]
                    == "loop_detected"
                )
            assert PRIVATE not in json.dumps([asdict(event) for event in events])
        elif recover:
            assert (await runtime.run(request)).content == "changed-approach"
        else:
            with pytest.raises(LoopExecutionError):
                await runtime.run(request)
        snapshot = created[0].controller.snapshot()
        assert created[0].calls == (4 if recover else 8)
        assert len(executed) == snapshot.budget.tool_calls == (3 if recover else 5)
        assert snapshot.loops.warnings == 1 and snapshot.loops.hard_stops == (
            0 if recover else 1
        )
        assert snapshot.loops.pending_calls == snapshot.loops.history_entries == 0
        assert len(trace.started) == len(trace.ended) == len(executed)
        assert trace.blocked == ([] if recover else ["loop"] * 3)
        assert not trace.open
        assert trace.finished == ["completed" if recover else "failed"]
        assert not runtime._lock.locked() and runtime._quarantine is None
        assert any(warnings_seen)

    asyncio.run(scenario())


def test_concurrent_denied_calls_cannot_pass_a_known_loop_boundary():
    async def scenario():
        run, invoked = controller(), []
        governance = ToolGovernance(run)

        async def send(message):
            invoked.append(True)
            raise RuntimeError(PRIVATE)

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            for _ in range(5):
                await registry.execute("message", {"content": PRIVATE})
            results = await asyncio.gather(
                *(registry.execute("message", {"content": PRIVATE}) for _ in range(4)),
                return_exceptions=True,
            )
            assert len(invoked) == 5
            assert (
                sum(isinstance(result, LoopExecutionError) for result in results) == 1
            )
            assert (
                run.snapshot().loops.hard_stops == 1
                and run.snapshot().loops.pending_calls == 0
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [False, True])
def test_oversized_native_arguments_are_rejected_without_budget_or_execution_when_enabled(
    enabled,
):
    async def scenario():
        run, invoked = controller(loop_detection=enabled), []
        governance = ToolGovernance(run)

        async def send(message):
            invoked.append(True)

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            result = await registry.execute(
                "message", {"content": "x" * (MAX_BYTES + 1)}
            )
            assert (
                len(invoked)
                == run.snapshot().budget.tool_calls
                == (0 if enabled else 1)
            )
            if enabled:
                assert result.error_code == "loop_input_rejected"

    asyncio.run(scenario())


def test_native_parameter_unwrapping_cannot_reset_loop_identity():
    async def scenario():
        run = controller()
        governance = ToolGovernance(run)

        async def send(message):
            raise RuntimeError(PRIVATE)

        with (
            run.activate(),
            request_context(
                RequestContext(
                    channel="cli", chat_id="direct", session_key="agentcore:session"
                )
            ),
        ):
            registry = governance.registry()
            registry.register(MessageTool(send_callback=send))
            forms = [
                {"content": PRIVATE},
                {"arguments": {"content": PRIVATE}},
                json.dumps({"content": PRIVATE}),
            ]
            for index in range(5):
                await registry.execute("message", forms[index % len(forms)])
            assert (
                await registry.execute("message", forms[0])
            ).error_code == "loop_call_denied"
            assert run.snapshot().budget.tool_calls == 5

    asyncio.run(scenario())


def test_in_flight_calls_are_bounded_and_known_evidence_cannot_admit_more_work():
    from concurrent.futures import ThreadPoolExecutor

    guard = detector()
    tickets = [
        guard.before("root", "probe", {}, read_only=True) for _ in range(MAX_PENDING)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda ticket: guard.complete(ticket.ticket, "same-error", error=True),
                tickets,
            )
        )
    assert guard.snapshot().pending_calls == 0
    assert guard.snapshot().history_entries == HISTORY_SIZE
    assert completed(guard)[0] == LoopAction.DENY
    assert completed(guard)[0] == LoopAction.STOP
    assert guard.snapshot().completed == MAX_PENDING


def test_low_threshold_abab_still_gives_a_refusal_before_hard_stop():
    guard = detector(loop_warn_after=2, loop_deny_after=3, loop_stop_after=4)
    for index in range(4):
        completed(guard, {"page": index % 2})
    assert completed(guard, {"page": 0})[0] == LoopAction.DENY
    assert completed(guard, {"page": 1})[0] == LoopAction.STOP
