import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from nanobot import STREAM_EVENT_TEXT_DELTA, Nanobot, RunResult, StreamEvent
from openai import AsyncOpenAI

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("script", "expected_sessions", "expected_output"),
    [
        ("demo", [None], "回答： AgentCore"),
        ("session_demo", ["experiment:session"] * 2, "AgentCore"),
        ("stream_demo", [], "AgentCore"),
    ],
)
async def test_nanobot_demo(
    script, expected_sessions, expected_output, monkeypatch, capsys
):
    bot = AsyncMock(spec=Nanobot)
    bot.__aenter__.return_value = bot
    bot.run.return_value = RunResult(content="AgentCore")

    async def stream(message):
        assert message
        yield StreamEvent(type="run.completed", content="ignored")
        yield StreamEvent(type=STREAM_EVENT_TEXT_DELTA, delta="Agent")
        yield StreamEvent(type=STREAM_EVENT_TEXT_DELTA, delta="Core")

    bot.stream = stream
    monkeypatch.setattr(Nanobot, "from_config", lambda: bot)
    spec = importlib.util.spec_from_file_location(
        script, EXPERIMENTS / "01_nanobot_sdk" / f"{script}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    await module.main()

    assert [
        c.kwargs.get("session_key") for c in bot.run.await_args_list
    ] == expected_sessions
    assert expected_output in capsys.readouterr().out
    bot.__aexit__.assert_awaited_once()


@pytest.fixture
def mini_agent_path(monkeypatch):
    monkeypatch.syspath_prepend(str(EXPERIMENTS / "02_mini_agent"))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args: False)
    module_names = ("agent", "config", "history", "hooks", "llm", "tools")
    for name in module_names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield
    for name in module_names:
        sys.modules.pop(name, None)


@pytest.mark.asyncio
async def test_mini_agent_sends_tool_result_back_to_model(mini_agent_path, monkeypatch):
    from agent import Agent
    from config import Settings

    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            message = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_calculator",
                        "type": "function",
                        "function": {
                            "name": "calculator",
                            "arguments": '{"expression": "(12+3)*4"}',
                        },
                    }
                ],
            }
            finish_reason = "tool_calls"
        else:
            message = {"role": "assistant", "content": "结果是 60"}
            finish_reason = "stop"
        return httpx.Response(
            200,
            json={
                "id": "experiment-response",
                "model": body["model"],
                "created": 1,
                "object": "chat.completion",
                "choices": [
                    {"index": 0, "finish_reason": finish_reason, "message": message}
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 2,
                    "total_tokens": 6,
                },
            },
        )

    def make_client(**kwargs):
        return AsyncOpenAI(
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
            **kwargs,
        )

    monkeypatch.setattr("llm.AsyncOpenAI", make_client)
    async with Agent(Settings(api_key="test", stream=False)) as agent:
        tool_results = []
        agent.hooks.on("tool_end", tool_results.append)
        result = await agent.run("帮我算 (12+3)*4")

    assert result.content == "结果是 60"
    assert result.stop_reason == "completed"
    assert result.iterations == 2
    assert result.tools_used == ["calculator"]
    assert result.usage == {
        "prompt_tokens": 8,
        "completion_tokens": 4,
        "total_tokens": 12,
        "estimated": False,
    }
    assert requests[1]["messages"][-1] == {
        "role": "tool",
        "tool_call_id": "call_calculator",
        "name": "calculator",
        "content": "60",
    }
    assert tool_results == [{"name": "calculator", "ok": True, "content": "60"}]


def test_mini_agent_file_tool_stays_in_test_directory(mini_agent_path, tmp_path):
    from tools import build_default_registry

    root = tmp_path / "fixtures"
    root.mkdir()
    (root / "notes.txt").write_text("测试文本", encoding="utf-8")
    (root / ".env").write_text("PRIVATE=test", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    registry = build_default_registry(root)

    assert registry.execute("read_test_file", '{"path": "notes.txt"}') == {
        "ok": True,
        "content": "测试文本",
    }
    for path in ("../outside.txt", ".env"):
        assert not registry.execute("read_test_file", json.dumps({"path": path}))["ok"]
