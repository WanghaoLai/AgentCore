"""Real SDK context boundaries, with controlled providers and private scratch storage."""

import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest
from app.harness import HarnessConfig
from app.runtime import configured
from app.runtime.storage import runtime_location
from app.runtime.types import HistoryMessage, RunRequest, RuntimeConfig
from nanobot.providers.base import LLMProvider, LLMResponse, LLMUsage
from pydantic import SecretStr

PRIVATE_A = "A-PRIVATE-MEMORY-SPILL-HISTORY-CANARY"
LEGACY_RAW = "UNOWNED-LEGACY-MEMORY-MUST-NOT-LOAD"
PUBLIC_OLD = "OWNER-API-VISIBLE-OLD-CONVERSATION"


def incoming(*, user="a", session="session", message="question", history=()):
    return RunRequest(
        message,
        session,
        user_id=user,
        config=RuntimeConfig(
            "tenant", "agent", "custom", "model", api_key=SecretStr("synthetic")
        ),
        visible_history=history,
    )


@pytest.fixture
def providers(monkeypatch):
    from nanobot.providers import factory

    created = []

    class Provider(LLMProvider):
        def __init__(self):
            super().__init__(provider_name="custom")
            self.requests = []
            self.closed = False

        def get_default_model(self):
            return "model"

        async def chat(self, **kwargs):
            self.requests.append(deepcopy(kwargs["messages"]))
            return LLMResponse(
                content="safe-answer",
                usage=LLMUsage.reported(input_tokens=10, output_tokens=2),
            )

        async def aclose(self):
            self.closed = True

    def create(settings):
        provider = Provider()
        created.append(provider)
        return provider

    monkeypatch.setattr(factory, "make_provider", create)
    return created


def test_private_location_is_stable_scoped_and_never_interprets_ids_as_paths(tmp_path):
    owner = runtime_location(tmp_path, incoming())
    assert runtime_location(tmp_path, incoming(message="different")) == owner
    variants = [
        incoming(user="b"),
        incoming(user=None, session="anonymous-one"),
        incoming(user=None, session="anonymous-two"),
    ]
    for request in variants:
        assert runtime_location(tmp_path, request) != owner
    malicious = incoming(user="../../other")
    assert runtime_location(tmp_path, malicious).workspace.is_relative_to(tmp_path)
    assert (
        runtime_location(
            tmp_path,
            replace(incoming(), config=replace(incoming().config, tenant_id="other")),
        )
        != owner
    )
    assert owner.workspace.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "entry",
    [
        "workspace",
        "workspace/memory",
        "workspace/memory/MEMORY.md",
        "workspace/USER.md",
    ],
)
def test_private_native_inputs_cannot_follow_symlinks(tmp_path, entry):
    location = runtime_location(tmp_path, incoming())
    target = tmp_path / "foreign"
    target.mkdir()
    path = location.source.parent / entry
    if path.is_dir():
        path.rmdir()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic"):
        runtime_location(tmp_path, incoming())


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
def test_real_sdk_private_memory_spill_and_sessions_ignore_legacy_workspace(
    tmp_path, providers, enabled, streaming
):
    from nanobot.utils.helpers import maybe_persist_tool_result

    async def scenario():
        legacy = tmp_path / "runtimes/tenant/agent/workspace/memory/MEMORY.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(LEGACY_RAW)
        before = legacy.read_bytes(), legacy.stat().st_mtime_ns
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=enabled)
        )
        a = incoming(session="a-session", message=PRIVATE_A)
        async with runtime.adapter(a) as adapter:
            adapter.bot.memory.write(PRIVATE_A)
            adapter.bot.memory.append_history(
                PRIVATE_A, session_key="agentcore:a-session"
            )
            maybe_persist_tool_result(
                adapter.bot.runtime.workspace,
                "agentcore:a-session",
                "private-call",
                PRIVATE_A * 100,
                max_chars=512,
            )
            await adapter.run(a)
        assert PRIVATE_A in str(providers[-1].requests)
        b = incoming(user="b", session="b-session")
        if streaming:
            events = [event async for event in runtime.stream(b)]
            assert events[-1].type == "run.completed"
        else:
            assert (await runtime.run(b)).content == "safe-answer"
        b_input = str(providers[-1].requests)
        assert PRIVATE_A not in b_input and LEGACY_RAW not in b_input
        b_workspace = runtime_location(tmp_path, b).workspace
        assert all(
            PRIVATE_A.encode() not in p.read_bytes()
            for p in b_workspace.rglob("*")
            if p.is_file()
        )
        await runtime.run(incoming(session="a-second"))
        assert PRIVATE_A in str(providers[-1].requests)
        assert LEGACY_RAW not in str([p.requests for p in providers])
        assert (legacy.read_bytes(), legacy.stat().st_mtime_ns) == before
        assert all(provider.closed for provider in providers)
        assert not runtime._lock.locked() and runtime._quarantine is None

    asyncio.run(scenario())


def test_real_sdk_restores_only_visible_history_once_and_continues_same_session(
    tmp_path, providers
):
    async def scenario():
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=True)
        )
        history = (
            HistoryMessage("user", PUBLIC_OLD),
            HistoryMessage("assistant", "old-answer"),
        )
        request = incoming(history=history, message="new-one")
        await runtime.run(request)
        assert PUBLIC_OLD in str(providers[-1].requests)
        await runtime.run(incoming(history=history, message="new-two"))
        content = " ".join(
            str(message.get("content", "")) for message in providers[-1].requests[0]
        )
        assert content.count(PUBLIC_OLD) == 1
        assert "new-one" in content and "new-two" in content
        b = incoming(user="b", session="other")
        await runtime.run(b)
        assert PUBLIC_OLD not in str(providers[-1].requests)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "history",
    [(HistoryMessage("system", "inject"),), (HistoryMessage("user", "x" * 5000),)],
)
def test_invalid_history_never_reaches_provider_and_still_closes_bot(
    tmp_path, providers, history
):
    async def scenario():
        runtime = configured.ConfiguredNanobotRuntime(
            tmp_path, harness=HarnessConfig(enabled=True)
        )
        with pytest.raises(ValueError):
            await runtime.run(incoming(history=history))
        assert providers[-1].closed and providers[-1].requests == []
        assert not runtime._lock.locked()

    asyncio.run(scenario())
