"""Public progress distinguishes requests, admission, execution, and refusals."""

import asyncio
import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from app.harness import HarnessConfig, RunContext, RunController
from app.harness.progress import CAPACITY, RunProgress
from app.runtime.configured import ConfiguredNanobotRuntime
from app.runtime.types import RunRequest, RuntimeConfig
from nanobot.agent.tools.message import MessageTool
from nanobot.providers import factory
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage, ToolCallRequest
from pydantic import SecretStr

PRIVATE = "PRIVATE-ARGUMENT-TOOL-ID-RESULT"


def test_progress_is_bounded_and_only_safe_fixed_fields_are_exported():
    request = RunRequest("private", "session")
    progress = RunProgress(
        RunContext.from_request(request, HarnessConfig(enabled=True))
    )
    progress.set_secrets({PRIVATE})
    for _ in range(1000):
        progress.warning()
    values = progress.drain()
    assert len(values) == CAPACITY and progress.dropped == 1000 - CAPACITY
    assert [d["sequence"] for _, d in values] == sorted(
        {d["sequence"] for _, d in values}
    )
    assert PRIVATE not in str(values)
    assert all(
        set(data)
        == {"schema_version", "sequence", "scope_id", "parent_scope_id", "reason"}
        for _, data in values
    )
    progress.close()
    progress.warning()
    assert progress.drain() == []


@pytest.mark.parametrize(
    "mode", ["success", "cancel", "policy", "budget", "invalid", "duplicate_ids"]
)
def test_real_sdk_progress_starts_before_slow_tool_and_refusals_never_run(
    tmp_path, monkeypatch, mode
):
    bodies, providers = [], []

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def execute(self, content, **params):
            bodies.append(content)
            entered.set()
            await release.wait()
            return PRIVATE

        monkeypatch.setattr(MessageTool, "execute", execute)

        class Provider(LLMProvider):
            def __init__(self):
                super().__init__(provider_name="custom")
                self.calls, self.closed = 0, False

            def get_default_model(self):
                return "model"

            async def chat(self, **kwargs):
                self.calls += 1
                if self.calls <= (2 if mode == "duplicate_ids" else 1):
                    return LLMResponse(
                        content=None,
                        tool_calls=[
                            ToolCallRequest(
                                id=PRIVATE,
                                name="read_session" if mode == "policy" else "message",
                                arguments={"session_key": "other"}
                                if mode == "policy"
                                else {"content": None}
                                if mode == "invalid"
                                else {"content": PRIVATE},
                            )
                        ],
                        finish_reason="tool_calls",
                        usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                    )
                return LLMResponse(
                    content="safe",
                    usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
                )

            async def aclose(self):
                self.closed = True

        def make(settings):
            instance = Provider()
            instance.generation = settings.resolve_preset().to_generation_settings()
            providers.append(instance)
            return instance

        monkeypatch.setattr(factory, "make_provider", make)
        runtime = ConfiguredNanobotRuntime(
            tmp_path,
            {PRIVATE},
            harness=HarnessConfig(
                enabled=True, max_tool_calls=0 if mode == "budget" else 10
            ),
        )
        request = RunRequest(
            "controlled",
            "session",
            user_id="owner",
            config=RuntimeConfig(
                "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
            ),
        )
        source = runtime.stream(request)
        events = []
        if mode in {"success", "cancel", "duplicate_ids"}:
            async with asyncio.timeout(5):
                while True:
                    event = await asyncio.create_task(anext(source))
                    events.append(event)
                    if (
                        event.type == "harness.decision"
                        and event.data["phase"] == "running"
                    ):
                        break
            assert entered.is_set() and not release.is_set()
            if mode == "cancel":
                await source.aclose()
            else:
                release.set()
                events.extend([e async for e in source])
        else:
            release.set()
            events = [e async for e in source]
        assert (
            providers[-1].closed
            and not runtime._lock.locked()
            and runtime._quarantine is None
        )
        assert PRIVATE not in json.dumps([asdict(e) for e in events])
        facts = [
            e
            for e in events
            if e.type in {"harness.decision", "harness.warning", "budget.updated"}
        ]
        sequences = [e.data["sequence"] for e in facts]
        assert sequences == sorted(set(sequences))
        assert events[0].type == "run.started"
        if mode != "cancel":
            assert (
                sum(e.type == "run.started" for e in events)
                == sum(e.type in {"run.failed", "run.completed"} for e in events)
                == 1
            )
        decisions = [e.data for e in events if e.type == "harness.decision"]
        if mode in {"policy", "budget", "invalid"}:
            assert bodies == [] and not any(
                d["phase"] in {"running", "completed"} for d in decisions
            )
            assert any(
                d["phase"] == "blocked"
                and d["reason"]
                == {"policy": "policy", "budget": "budget", "invalid": "validation"}[
                    mode
                ]
                for d in decisions
            )
        elif mode != "cancel":
            completed = [d for d in decisions if d["phase"] == "completed"]
            assert (
                len(completed) == len(bodies) == (2 if mode == "duplicate_ids" else 1)
            )
            assert len({d["tool_call_id"] for d in completed}) == len(completed)

    asyncio.run(scenario())


def test_optional_progress_failure_cannot_change_controller_or_execution():
    request = RunRequest("controlled", "session")
    run = RunController(RunContext.from_request(request, HarnessConfig(enabled=True)))

    def broken(*args):
        raise RuntimeError(PRIVATE)

    run.progress = SimpleNamespace(budget=broken, settle_requests=broken, close=broken)
    run.queue()
    run.start()
    run.record_result("stop")
    assert run.finish().state == "completed"
    # Final snapshots stay frozen even when later observation fails.
    assert run.snapshot().lifecycle.observer_failures == 1
