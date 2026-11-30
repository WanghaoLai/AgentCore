"""MiniAgent 核心：Agent Loop、工具调用、Hooks 与 Token 统计。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from config import Settings
from history import History
from hooks import Hooks
from llm import LLMClient, LLMError
from tools import ToolRegistry, build_default_registry


@dataclass
class RunResult:
    content: str
    stop_reason: str  # completed / max_iterations / error
    iterations: int
    tools_used: list[str]
    usage: dict[str, Any]
    error: str | None = None


def _zero_usage() -> dict[str, Any]:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}


def _merge_usage(total: dict[str, Any], usage: dict[str, Any]) -> None:
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        total[key] += usage.get(key, 0)
    total["estimated"] = total["estimated"] or usage.get("estimated", False)


class Agent:
    def __init__(
        self,
        settings: Settings,
        registry: ToolRegistry | None = None,
        hooks: Hooks | None = None,
    ) -> None:
        self.settings = settings
        self.llm = LLMClient(settings)
        self.registry = registry or build_default_registry(settings.file_root)
        self.hooks = hooks or Hooks()
        self.history = History(settings.system_prompt)
        # 会话累计统计
        self.usage = _zero_usage()
        self.llm_calls = 0
        self.tool_calls = 0
        self.errors = 0

    async def __aenter__(self) -> Agent:  # noqa: PYI034 - 兼容 Python 3.10
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.llm.close()

    def clear(self) -> None:
        self.history.clear()
        self.usage = _zero_usage()
        self.llm_calls = self.tool_calls = self.errors = 0

    async def run(self, text: str, *, stream: bool | None = None) -> RunResult:
        result: RunResult | None = None
        async for event in self.run_stream(text, stream=stream):
            if event["type"] == "done":
                result = event["result"]
        if result is None:
            raise RuntimeError("Agent 未返回结果")
        return result

    async def run_stream(
        self,
        text: str,
        *,
        stream: bool | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """产出 text / tool_start / tool_end / error / done 事件。"""
        if not text.strip():
            raise ValueError("输入不能为空")

        use_stream = self.settings.stream if stream is None else stream
        self.history.add_user(text.strip())
        await self.hooks.emit("agent_start", input=text.strip(), messages=len(self.history))

        run_usage = _zero_usage()
        tools_used: list[str] = []
        final_content = ""
        stop_reason = "max_iterations"
        error: str | None = None
        iterations = 0

        try:
            for iterations in range(1, self.settings.max_iterations + 1):
                await self.hooks.emit("iteration_start", iteration=iterations)
                tools = self.registry.schemas()

                if use_stream:
                    response = None
                    async for event in self.llm.stream(self.history.for_api(), tools):
                        if event["type"] == "text":
                            yield {"type": "text", "text": event["text"]}
                            await self.hooks.emit("text_delta", text=event["text"])
                        else:
                            response = event
                    if response is None:
                        raise LLMError("流式响应没有返回完整结果")
                else:
                    response = await self.llm.chat(self.history.for_api(), tools)
                    if response["content"]:
                        yield {"type": "text", "text": response["content"]}

                self.llm_calls += 1
                _merge_usage(run_usage, response["usage"])
                _merge_usage(self.usage, response["usage"])
                self.history.add_assistant(response["content"], response["tool_calls"])
                if response["content"]:
                    final_content = response["content"]
                await self.hooks.emit("llm_end", response=response)

                if not response["tool_calls"]:
                    stop_reason = "completed"
                    break

                for call in response["tool_calls"]:
                    tools_used.append(call["name"])
                    yield {"type": "tool_start", "name": call["name"], "arguments": call["arguments"]}
                    await self.hooks.emit(
                        "tool_start", name=call["name"], arguments=call["arguments"]
                    )
                    result = await asyncio.to_thread(
                        self.registry.execute, call["name"], call["arguments"]
                    )
                    self.tool_calls += 1
                    self.history.add_tool(call["id"], call["name"], result["content"])
                    yield {"type": "tool_end", "name": call["name"], **result}
                    await self.hooks.emit(
                        "tool_end" if result["ok"] else "tool_error",
                        name=call["name"],
                        **result,
                    )
            else:
                await self.hooks.emit("max_iterations", iterations=iterations)

        except LLMError as exc:
            self.errors += 1
            stop_reason = "error"
            error = str(exc)
            yield {"type": "error", "message": error}
        except Exception as exc:  # noqa: BLE001 - 以错误事件结束当前运行
            self.errors += 1
            stop_reason = "error"
            error = f"内部错误：{type(exc).__name__}: {exc}"
            yield {"type": "error", "message": error}

        result = RunResult(
            content=final_content,
            stop_reason=stop_reason,
            iterations=iterations,
            tools_used=tools_used,
            usage=run_usage,
            error=error,
        )
        yield {"type": "done", "result": result}
        await self.hooks.emit("agent_end", result=result, usage=self.usage)
