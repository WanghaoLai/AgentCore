"""基于 OpenAI 官方 SDK 的大模型客户端：普通 / 流式 / 工具调用。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import openai
from config import Settings
from openai import AsyncOpenAI


class LLMError(RuntimeError):
    """大模型调用失败。"""


def _usage(value: Any) -> dict[str, Any]:
    if value is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}
    return {
        "prompt_tokens": int(value.prompt_tokens or 0),
        "completion_tokens": int(value.completion_tokens or 0),
        "total_tokens": int(value.total_tokens or 0),
        "estimated": False,
    }


def _estimate(messages: list[dict], content: str) -> dict[str, Any]:
    """服务端没返回 usage 时的粗略估算（约 4 字符 1 Token）。"""
    total = max(1, (len(json.dumps(messages, ensure_ascii=False)) + len(content)) // 4)
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": total, "estimated": True}


def _tool_calls(items: Any) -> list[dict[str, str]]:
    calls = []
    for index, item in enumerate(items or []):
        name = item.function.name if item.function else ""
        if name:
            calls.append({
                "id": item.id or f"call_{index}",
                "name": name,
                "arguments": (item.function.arguments if item.function else "") or "{}",
            })
    return calls


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url.removesuffix("/chat/completions"),
            timeout=settings.timeout,
        )

    async def close(self) -> None:
        await self._client.close()

    def _params(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        stream: bool,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
        }
        if tools:
            params["tools"] = tools
            params["tool_choice"] = "auto"
        if stream:
            params["stream"] = True
            params["stream_options"] = {"include_usage": True}
        return params

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """非流式调用，返回 content / tool_calls / usage。"""
        try:
            response = await self._client.chat.completions.create(
                **self._params(messages, tools, stream=False)
            )
        except openai.OpenAIError as exc:
            raise LLMError(f"大模型调用失败：{exc}") from exc

        choice = response.choices[0]
        message = choice.message
        content = message.content or ""
        return {
            "content": content,
            "tool_calls": _tool_calls(message.tool_calls),
            "usage": _usage(response.usage) if response.usage else _estimate(messages, content),
            "finish_reason": choice.finish_reason,
        }

    async def stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """流式调用：依次产出 text 事件，最后产出 done 事件。"""
        params = self._params(messages, tools, stream=True)
        try:
            stream = await self._client.chat.completions.create(**params)
        except openai.BadRequestError as exc:
            if "stream_options" not in str(exc).lower():
                raise LLMError(f"大模型调用失败：{exc}") from exc
            # 兼容不支持 stream_options 的接口
            params.pop("stream_options", None)
            try:
                stream = await self._client.chat.completions.create(**params)
            except openai.OpenAIError as retry_exc:
                raise LLMError(f"大模型调用失败：{retry_exc}") from retry_exc
        except openai.OpenAIError as exc:
            raise LLMError(f"大模型调用失败：{exc}") from exc

        parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage = None
        finish_reason = None

        try:
            async for chunk in stream:
                if chunk.usage:
                    usage = _usage(chunk.usage)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish_reason = choice.finish_reason or finish_reason
                delta = choice.delta
                if delta.content:
                    parts.append(delta.content)
                    yield {"type": "text", "text": delta.content}
                for item in delta.tool_calls or []:
                    call = calls.setdefault(
                        item.index or 0,
                        {"id": "", "name": "", "arguments": ""},
                    )
                    if item.id:
                        call["id"] = item.id
                    if item.function:
                        call["name"] += item.function.name or ""
                        call["arguments"] += item.function.arguments or ""
        except openai.OpenAIError as exc:
            raise LLMError(f"流式输出中断：{exc}") from exc

        content = "".join(parts)
        yield {
            "type": "done",
            "content": content,
            "tool_calls": [calls[i] for i in sorted(calls) if calls[i]["name"]],
            "usage": usage or _estimate(messages, content),
            "finish_reason": finish_reason,
        }
