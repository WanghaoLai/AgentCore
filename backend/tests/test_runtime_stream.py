import asyncio
import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.privacy import (
    TextRedactor,
    credential_values,
    environment_credential_values,
    public_usage,
)
from app.runtime.types import RunRequest


def test_maps_real_sdk_events_and_filters_internal_data(sdk, bot_factory):
    async def scenario():
        secret = "private-tool-token"
        usage = sdk.LLMUsage.reported(input_tokens=4, output_tokens=5)
        raw = [
            sdk.StreamEvent(type="run.started", metadata={"secret": secret}),
            sdk.StreamEvent(type="reasoning.delta", delta="private reasoning"),
            sdk.StreamEvent(type="reasoning.completed", content="private reasoning"),
            sdk.StreamEvent(
                type="internal.message", metadata={"content": "private prompt"}
            ),
            sdk.StreamEvent(
                type="tool.started",
                name="search",
                tool_call_id=secret,
                arguments={"api_key": secret, "query": "private query"},
            ),
            sdk.StreamEvent(type="text.delta", delta="answer private-"),
            sdk.StreamEvent(type="text.delta", delta="tool-token!\n下一行"),
            sdk.StreamEvent(type="text.completed", content="duplicate internal text"),
            sdk.StreamEvent(
                type="tool.completed",
                name="search",
                tool_call_id=secret,
                metadata={"output": secret},
                arguments={"token": secret},
            ),
            sdk.StreamEvent(
                type="tool.failed",
                name="search",
                tool_call_id=secret,
                error=secret,
                metadata={"output": secret},
            ),
            sdk.StreamEvent(
                type="run.completed",
                result=sdk.RunResult(
                    content=f"final {secret}",
                    messages=[{"role": "system", "content": "private prompt"}],
                    usage=usage,
                    metadata={"secret": secret},
                    stop_reason="stop",
                ),
            ),
        ]
        bot = bot_factory(raw)
        runtime = NanobotRuntimeAdapter(bot)
        request = RunRequest("hello", "session")
        events = [event async for event in runtime.stream(request)]
        assert [event.type for event in events] == [
            "run.started",
            "tool.started",
            "text.delta",
            "text.delta",
            "tool.completed",
            "tool.failed",
            "run.completed",
        ]
        assert {event.run_id for event in events} == {request.run_id}
        assert {event.session_id for event in events} == {"session"}
        assert bot.calls == [("hello", "agentcore:session")]
        assert (
            "".join(e.data["delta"] for e in events if e.type == "text.delta")
            == "answer [REDACTED]!\n下一行"
        )
        tool_ids = {
            e.data["tool_call_id"] for e in events if e.type.startswith("tool.")
        }
        assert len(tool_ids) == 1 and secret not in tool_ids
        assert events[-1].data == {
            "content": "final [REDACTED]",
            "usage": {
                "input_tokens": 4,
                "output_tokens": 5,
                "total_tokens": 9,
            },
            "stop_reason": "stop",
        }
        serialized = json.dumps([asdict(e) for e in events])
        for private in [
            secret,
            "private reasoning",
            "private prompt",
            "private query",
            "duplicate internal text",
        ]:
            assert private not in serialized
        assert bot.finished.is_set() and bot.handles[0].done
        assert not runtime._lock.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode", ["exception", "startup", "eof", "result_error", "run_failed"]
)
def test_errors_have_exactly_one_sanitized_terminal(mode, sdk, bot_factory):
    async def scenario():
        events = []
        if mode == "result_error":
            events.append(
                sdk.StreamEvent(
                    type="run.completed",
                    result=sdk.RunResult(
                        content="private content",
                        error="private credential",
                    ),
                )
            )
        if mode == "run_failed":
            events.append(
                sdk.StreamEvent(type="run.failed", error="private credential")
            )
        bot = bot_factory(
            events,
            error="private credential" if mode == "exception" else None,
            start_error=mode == "startup",
        )
        runtime = NanobotRuntimeAdapter(bot)
        output = [
            event async for event in runtime.stream(RunRequest("hello", "session"))
        ]
        assert [e.type for e in output] == ["run.started", "run.failed"]
        assert output[-1].data == {
            "code": "agent_execution_failed",
            "message": "Agent execution failed",
        }
        assert "private" not in json.dumps([asdict(e) for e in output])
        assert not runtime._lock.locked()
        assert all(task.done() for task in bot.tasks)
        # Reading exception() proves cleanup has collected the real SDK task error.
        assert all(
            task.cancelled() or task.exception() is None or mode == "exception"
            for task in bot.tasks
        )

    asyncio.run(scenario())


def test_close_cancels_real_sdk_run_and_allows_next_request(sdk, bot_factory):
    async def scenario():
        bot = bot_factory(
            [sdk.StreamEvent(type="text.delta", delta="first")], stall=True
        )
        runtime = NanobotRuntimeAdapter(bot)
        stream = runtime.stream(RunRequest("first", "session"))
        assert (await anext(stream)).type == "run.started"
        assert (await anext(stream)).type == "text.delta"
        assert runtime._lock.locked()
        await stream.aclose()
        assert bot.tasks[0].cancelled() and bot.finished.is_set()
        assert not runtime._lock.locked()
        result = await asyncio.wait_for(
            runtime.run(RunRequest("second", "session")), timeout=1
        )
        assert result.content == "done"

    asyncio.run(scenario())


def test_cancelling_queued_stream_does_not_start_another_sdk_run(sdk, bot_factory):
    async def scenario():
        bot = bot_factory(
            [sdk.StreamEvent(type="text.delta", delta="first")], stall=True
        )
        runtime = NanobotRuntimeAdapter(bot)
        first = runtime.stream(RunRequest("first", "one"))
        await anext(first)
        await anext(first)
        second = runtime.stream(RunRequest("second", "two"))
        await anext(second)
        pending = asyncio.create_task(anext(second))
        await asyncio.sleep(0)
        assert len(bot.calls) == 1
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert len(bot.calls) == 1 and runtime._lock.locked()
        await first.aclose()
        assert not runtime._lock.locked()

    asyncio.run(scenario())


def test_nonstream_request_uses_the_same_lock(sdk, bot_factory):
    async def scenario():
        bot = bot_factory(
            [sdk.StreamEvent(type="text.delta", delta="first")], stall=True
        )
        runtime = NanobotRuntimeAdapter(bot)
        stream = runtime.stream(RunRequest("stream", "one"))
        await anext(stream)
        await anext(stream)
        pending = asyncio.create_task(runtime.run(RunRequest("normal", "two")))
        await asyncio.sleep(0)
        assert len(bot.calls) == 1
        await stream.aclose()
        await asyncio.wait_for(pending, timeout=1)
        assert len(bot.calls) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("split", range(1, 20))
def test_credentials_are_redacted_at_every_chunk_boundary(split):
    secret = "abcdef-very-secret"
    redactor = TextRedactor({secret})
    text = "before " + secret + " after"
    output = redactor.feed(text[:split])
    output += redactor.feed(text[split:])
    output += redactor.feed("", final=True)
    assert output == "before [REDACTED] after"


def test_pending_plain_text_flushes_on_success():
    redactor = TextRedactor({"secret"})
    assert redactor.feed("yes se") == "yes "
    assert redactor.feed("", final=True) == "se"


def test_overlapping_credential_prefix_is_held_until_disambiguated():
    redactor = TextRedactor({"abc", "abcdef"})
    assert redactor.feed("prefix abc") == "prefix "
    assert redactor.feed("def suffix") == "[REDACTED] suffix"
    assert redactor.feed("", final=True) == ""


def test_tool_names_and_stop_reasons_are_sanitized(sdk, bot_factory):
    async def scenario():
        bot = bot_factory(
            [
                sdk.StreamEvent(
                    type="tool.started",
                    name="private\n/path",
                    tool_call_id="provider-id",
                ),
                sdk.StreamEvent(
                    type="run.completed",
                    result=sdk.RunResult(
                        content="",
                        stop_reason="private internal reason",
                    ),
                ),
            ]
        )
        events = [
            event
            async for event in NanobotRuntimeAdapter(bot).stream(RunRequest("x", "s"))
        ]
        assert events[1].data["name"] == "tool"
        assert events[-1].data["stop_reason"] is None

    asyncio.run(scenario())


def test_environment_secret_collection_keeps_numeric_evidence_identifiers(monkeypatch):
    monkeypatch.setenv("AUTH_TOKEN_MINUTES", "60")
    monkeypatch.setenv("TASK_WORKFLOW_MAX_TOKENS", "32768")
    monkeypatch.setenv("AGENTCORE_TEST_API_KEY", "numeric-fixture-secret-76")
    redactor = TextRedactor(environment_credential_values())
    assert (
        redactor.redact("knowledge://a60d/documents/32768; numeric-fixture-secret-76")
        == "knowledge://a60d/documents/32768; [REDACTED]"
    )
    monkeypatch.setenv("AUTH_TOKEN_MINUTES", "unexpected-secret-value")
    assert "unexpected-secret-value" in environment_credential_values()


def test_secret_collection_and_usage_allowlist():
    assert credential_values(
        {
            "providers": {"apiKey": "key"},
            "mcp": {
                "headers": {
                    "Authorization": "Bearer token-value",
                    "X-API-Key": "tool-key",
                },
                "env": {"CUSTOM": "custom-value"},
            },
            "ordinary": "public",
        }
    ) == {"key", "Bearer token-value", "token-value", "tool-key", "custom-value"}
    assert public_usage(
        {
            "input_tokens": 2,
            "output_tokens": True,
            "total_tokens": -1,
            "secret": "value",
        }
    ) == {"input_tokens": 2}
    assert public_usage(SimpleNamespace(input_tokens=1, metadata="private")) == {
        "input_tokens": 1
    }
