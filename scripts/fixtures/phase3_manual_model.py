"""Loopback-only test model for the Phase 3 manual walkthrough."""

import json
import re
from asyncio import sleep
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
app.state.calls = 0
MODEL = "phase3-manual"


@app.get("/health")
async def health():
    return {"calls": app.state.calls}


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model"}]}


@app.post("/v1/chat/completions")
async def complete(request: Request):
    payload = await request.json()
    app.state.calls += 1
    messages = payload["messages"]
    prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    delay = 45 if "[timeout]" in prompt else 20 if "[slow]" in prompt else 3
    selected_tool = next(
        (
            name
            for item in payload.get("tools") or []
            if re.fullmatch(
                r"mcp_[a-f0-9]{32}_get_document", name := item["function"]["name"]
            )
        ),
        None,
    )
    ask_tool = (
        "[knowledge]" in prompt and messages[-1]["role"] != "tool" and selected_tool
    )
    answer = "Phase 3 演练完成。"
    if "[knowledge]" in prompt:
        answer = (
            "已完成内置知识读取。"
            if messages[-1]["role"] == "tool"
            else "请选择内置知识能力后再试。"
        )
    message = {"role": "assistant", "content": answer}
    finish = "stop"
    if ask_tool:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_{uuid4().hex}",
                    "type": "function",
                    "function": {
                        "name": selected_tool,
                        "arguments": json.dumps({"document_id": "harness-overview"}),
                    },
                }
            ],
        }
        finish = "tool_calls"
    common = {"id": f"chatcmpl_{uuid4().hex}", "created": 1, "model": MODEL}
    usage = {"prompt_tokens": 8, "completion_tokens": 5, "total_tokens": 13}
    if not payload.get("stream"):
        return {
            **common,
            "object": "chat.completion",
            "usage": usage,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        }

    def frame(delta, reason=None, counts=None):
        body = {
            **common,
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }
        if counts is not None:
            body["usage"] = counts
        return "data: " + json.dumps(body, ensure_ascii=False) + "\n\n"

    async def chunks():
        if ask_tool:
            [call] = message["tool_calls"]
            yield frame({"role": "assistant", "tool_calls": [{**call, "index": 0}]})
        else:
            yield frame({"role": "assistant", "content": "演练第一段。"})
            await sleep(delay)
            yield frame({"content": answer})
        yield frame({}, finish, usage)
        yield "data: [DONE]\n\n"

    return StreamingResponse(chunks(), media_type="text/event-stream")
