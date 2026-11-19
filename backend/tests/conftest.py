"""Exercise the checkout's real SDK event types and RunStream without an LLM.

Only provider/hook import dependencies are stubbed; the SDK queue, event dataclasses,
stream iterator and task cancellation code execute directly from the source checkout.
"""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture
def transport_chat():
    """Isolate HTTP transport tests from platform authentication/persistence."""
    from uuid import uuid4

    from app.api.contracts import ChatRequest
    from app.main import app
    from app.runtime.types import RunRequest
    from app.services.chat import ChatRun, prepare_chat
    from fastapi import Request

    async def prepare(payload: ChatRequest, request: Request):
        return ChatRun(
            request.app.state.runtime,
            RunRequest(payload.message, str(payload.session_id or uuid4())),
        )

    app.dependency_overrides[prepare_chat] = prepare
    try:
        yield
    finally:
        app.dependency_overrides.pop(prepare_chat, None)


@pytest.fixture
def sdk(monkeypatch):
    from nanobot.agent.hook import AgentHook, AgentHookContext

    root = Path(__file__).resolve().parents[2] / "references" / "nanobot" / "nanobot"
    for name, path in {
        "nanobot": root,
        "nanobot.sdk": root / "sdk",
        "nanobot.agent": root / "agent",
        "nanobot.providers": root / "providers",
        "nanobot.llm_usage": root / "llm_usage",
    }.items():
        module = ModuleType(name)
        module.__path__ = [str(path)]
        monkeypatch.setitem(sys.modules, name, module)

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    usage = load("nanobot.llm_usage.types", root / "llm_usage" / "types.py")
    provider = ModuleType("nanobot.providers.base")
    provider.LLMUsage = usage.LLMUsage
    monkeypatch.setitem(sys.modules, provider.__name__, provider)
    hook = ModuleType("nanobot.agent.hook")
    hook.AgentHook = AgentHook
    hook.AgentHookContext = AgentHookContext
    monkeypatch.setitem(sys.modules, hook.__name__, hook)
    events = load("nanobot.sdk.types", root / "sdk" / "types.py")
    streaming = load("nanobot.sdk.streaming", root / "sdk" / "streaming.py")
    return SimpleNamespace(
        **{
            **vars(events),
            "RunStream": streaming.RunStream,
            "SDKStreamEmitter": streaming.SDKStreamEmitter,
            "LLMUsage": usage.LLMUsage,
        }
    )


@pytest.fixture
def bot_factory(sdk):
    class Bot:
        def __init__(self, events=(), *, error=None, stall=False, start_error=False):
            self.events = events
            self.error = error
            self.stall = stall
            self.start_error = start_error
            self.started = asyncio.Event()
            self.finished = asyncio.Event()
            self.release = asyncio.Event()
            self.handles = []
            self.calls = []
            self.tasks = []

        async def run_streamed(self, message, *, session_key):
            self.calls.append((message, session_key))
            if self.start_error:
                raise RuntimeError("private startup credential")
            queue = asyncio.Queue(maxsize=256)
            emitter = sdk.SDKStreamEmitter(queue)

            async def produce():
                self.started.set()
                try:
                    for event in self.events:
                        await emitter.emit(event)
                    if self.stall:
                        await self.release.wait()
                    if self.error:
                        await emitter.emit(
                            sdk.StreamEvent(type="run.failed", error=self.error)
                        )
                        raise RuntimeError(self.error)
                    return sdk.RunResult(content="done")
                finally:
                    # Real async cleanup must survive AnyIO cancellation.
                    await asyncio.sleep(0)
                    self.finished.set()
                    await emitter.close()

            task = asyncio.create_task(produce())
            handle = sdk.RunStream(task, queue)
            self.tasks.append(task)
            self.handles.append(handle)
            return handle

        async def run(self, message, *, session_key):
            self.calls.append((message, session_key))
            return sdk.RunResult(
                content="done",
                usage=sdk.LLMUsage.reported(input_tokens=1, output_tokens=2),
            )

    return Bot
