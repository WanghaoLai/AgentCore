import asyncio
import json
from dataclasses import asdict
from uuid import UUID

import httpx
import pytest
from app.api.streaming import ChatStreamingResponse, encode_sse, event_stream
from app.main import app
from app.runtime.adapters.nanobot import NanobotRuntimeAdapter
from app.runtime.types import RunEvent, RunRequest

pytestmark = pytest.mark.usefixtures("transport_chat")


def decode_events(body):
    events = []
    for frame in body.split("\n\n"):
        if frame.startswith("event:"):
            name, data = frame.split("\n", 1)
            event = json.loads(data.removeprefix("data: "))
            assert name == "event: " + event["type"]
            events.append(event)
    return events


def test_post_sse_contract_and_static_chat(sdk, bot_factory, monkeypatch):
    async def scenario():
        bot = bot_factory(
            [
                sdk.StreamEvent(type="text.delta", delta="你好\n世界"),
                sdk.StreamEvent(
                    type="run.completed", result=sdk.RunResult(content="最终回答")
                ),
            ]
        )
        monkeypatch.setattr(
            app.state, "runtime", NanobotRuntimeAdapter(bot), raising=False
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/chat/stream", json={"message": "你好"}
            )
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-cache, no-transform"
            assert response.headers["x-accel-buffering"] == "no"
            events = decode_events(response.text)
            assert [e["type"] for e in events] == [
                "run.started",
                "text.delta",
                "run.completed",
            ]
            session_id = events[0]["session_id"]
            UUID(session_id)
            UUID(events[0]["run_id"])
            assert all(e["session_id"] == session_id for e in events)
            assert events[1]["data"]["delta"] == "你好\n世界"
            second = await client.post(
                "/api/v1/chat/stream",
                json={"message": "继续", "session_id": session_id},
            )
            second_events = decode_events(second.text)
            assert second_events[0]["session_id"] == session_id
            assert second_events[0]["run_id"] != events[0]["run_id"]
            normal = await client.post(
                "/api/v1/chat", json={"message": "normal", "session_id": session_id}
            )
            assert normal.status_code == 200 and normal.json()["content"] == "done"
            assert (await client.get("/health")).json() == {"status": "ok"}
            page = await client.get("/chat")
            assert (
                page.status_code == 307 and page.headers["location"] == "/app/workbench"
            )
            assert (await client.get("/assets/chat-stream.js")).status_code == 200
            schema = (await client.get("/openapi.json")).json()
            assert (
                "text/event-stream"
                in schema["paths"]["/api/v1/chat/stream"]["post"]["responses"]["200"][
                    "content"
                ]
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"message": ""},
        {"message": "x" * 20001},
        {"message": "x", "session_id": "bad"},
    ],
)
def test_invalid_requests_rejected_before_stream(payload, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.state, "runtime", object(), raising=False)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.post("/api/v1/chat/stream", json=payload)
            assert response.status_code == 422
            assert response.headers["content-type"].startswith("application/json")
            assert (await client.get("/api/v1/chat/stream")).status_code == 405

    asyncio.run(scenario())


def test_stream_failure_after_headers_is_sanitized(sdk, bot_factory, monkeypatch):
    async def scenario():
        bot = bot_factory(error="Bearer PRIVATE_TOKEN traceback /private/path")
        monkeypatch.setattr(
            app.state, "runtime", NanobotRuntimeAdapter(bot), raising=False
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/chat/stream", json={"message": "hello"}
            )
            assert response.status_code == 200
            events = decode_events(response.text)
            assert [e["type"] for e in events] == ["run.started", "run.failed"]
            assert events[-1]["data"]["code"] == "agent_execution_failed"
            assert (
                "PRIVATE_TOKEN" not in response.text
                and "traceback" not in response.text
            )
            assert all(t.done() for t in bot.tasks)

    asyncio.run(scenario())


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("failure", ["receive", "send", "task_cancel", "queued"])
def test_disconnect_releases_sdk_task_and_lock(spec, failure, sdk, bot_factory):
    async def scenario():
        bot = bot_factory(
            [sdk.StreamEvent(type="text.delta", delta="partial")], stall=True
        )
        runtime = NanobotRuntimeAdapter(bot)
        first = None
        if failure == "queued":
            first = runtime.stream(RunRequest("active", "one"))
            await anext(first)
            await anext(first)
        disconnected = asyncio.Event()
        sent = asyncio.Event()
        request = RunRequest("queued" if first else "active", "two")
        response = ChatStreamingResponse(event_stream(runtime, request))

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                # Fail at text.delta: the SDK stream is suspended at yield.
                if failure == "send" and b"text.delta" in message["body"]:
                    raise OSError("socket closed")
                if failure == "queued" or b"text.delta" in message["body"]:
                    sent.set()

        task = asyncio.create_task(
            response({"type": "http", "asgi": {"spec_version": spec}}, receive, send)
        )
        if failure == "send":
            await asyncio.wait_for(task, timeout=1)
        else:
            await asyncio.wait_for(sent.wait(), timeout=1)
            # Let the generator block on the model, or on the shared run lock.
            await asyncio.sleep(0)
            if failure == "task_cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                disconnected.set()
                await asyncio.wait_for(task, timeout=1)
        if first:
            assert len(bot.calls) == 1 and runtime._lock.locked()
            await first.aclose()
        assert bot.finished.is_set()
        assert all(t.done() for t in bot.tasks)
        assert not runtime._lock.locked()
        result = await asyncio.wait_for(
            runtime.run(RunRequest("next", "three")), timeout=1
        )
        assert result.content == "done"

    asyncio.run(scenario())


def test_heartbeats_do_not_cancel_upstream_and_close_cleans_pending():
    async def scenario():
        closed = asyncio.Event()

        class Runtime:
            async def stream(self, request):
                try:
                    yield RunEvent("run.started", request.run_id, request.session_id)
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0)
                    closed.set()

        source = event_stream(
            Runtime(), RunRequest("hello", "session"), heartbeat=0.001
        )
        assert "run.started" in await anext(source)
        assert await anext(source) == ": ping\n\n"
        assert not closed.is_set()
        await source.aclose()
        assert closed.is_set()

    asyncio.run(scenario())


def test_transport_eof_and_exception_are_terminal_failures():
    async def scenario():
        class BrokenRuntime:
            async def stream(self, request):
                yield RunEvent("run.started", request.run_id, request.session_id)
                raise RuntimeError("private error")

        class EmptyRuntime:
            async def stream(self, request):
                return
                yield

        for runtime in (BrokenRuntime(), EmptyRuntime()):
            body = "".join(
                [part async for part in event_stream(runtime, RunRequest("x", "s"))]
            )
            assert decode_events(body)[-1]["type"] == "run.failed"
            assert "private error" not in body

    asyncio.run(scenario())


def test_newlines_cannot_inject_sse_frames():
    request = RunRequest("x", "s")
    event = RunEvent(
        "text.delta",
        request.run_id,
        request.session_id,
        {"delta": "hello\nevent: run.failed\ndata: {}\n\n你好"},
    )
    assert decode_events(encode_sse(event)) == [asdict(event)]
