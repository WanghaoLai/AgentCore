# SSE 流式对话

完整 Vue 系统位于 `/app/`，参见 [前端开发文档](frontend.md)。本页 `/chat` 保留为基础 SSE 验证页面。

## 启动和验证

项目根目录执行（Python 3.11+，Node.js 22+）：

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./references/nanobot
python -m pip install -r backend/requirements-dev.txt
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

使用 nanobot 已配置的模型和凭据，打开 <http://127.0.0.1:8000/chat>。前端由同一个 FastAPI 服务提供，无需安装前端依赖或另开开发服务。原有 `/api/v1/chat`、`/health` 和 `/` 接口保留。

必须安装上述源码 checkout；同名 PyPI 版本不保证包含本次使用的 SDK API。实现依据：

- `references/nanobot/nanobot/sdk/types.py`：`StreamEvent` / `RunResult` 字段及事件类型。
- `references/nanobot/nanobot/nanobot.py`：`run_streamed()` / `stream()` 的事件和任务生命周期。
- `references/nanobot/nanobot/sdk/streaming.py`：`RunStream.stream_events()`、`wait()`、`aclose()`。

测试和检查：

```sh
python -m pytest -q
npm test --prefix frontend
python -m ruff check backend/app backend/tests
python -m ruff format --check backend/app backend/tests
```

后端测试直接加载该 checkout 的 SDK 事件类型、队列和 `RunStream`。模型/工具生产者、provider/hook 的导入依赖被替换，不访问模型、不读取真实凭据。真实 HTTP 集成测试启动临时回环 Uvicorn 服务，通过 Node Fetch 客户端验证成功、失败、取消和下一次请求；测试环境需允许本地端口监听。真实模型、provider 和工具的联调需要已安装并配置的 nanobot 环境。

## 请求与事件协议

```sh
curl -N http://127.0.0.1:8000/api/v1/chat/stream \
  -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' \
  -d '{"message":"介绍一下 Agent Harness"}'
```

请求字段：`message`（1–20000 字符），可选 `session_id`（UUID）。不传时由服务端生成；后续请求传回同一个 `session_id` 延续会话。每次请求分配独立的 `run_id`。

响应 `Content-Type: text/event-stream; charset=utf-8`，每帧由 `event` 和单行 JSON `data` 构成，以空行结束。JSON 内换行被转义，无法注入额外 SSE 帧。

```text
event: run.started
data: {"type":"run.started","run_id":"…","session_id":"…","data":{}}

event: text.delta
data: {"type":"text.delta","run_id":"…","session_id":"…","data":{"delta":"你好"}}

event: run.completed
data: {"type":"run.completed","run_id":"…","session_id":"…","data":{"content":"你好","usage":null,"stop_reason":"stop"}}

```

所有事件均包含 `type`、`run_id`、`session_id` 和 `data`：

| 事件 | `data` 字段 | 含义 |
| --- | --- | --- |
| `run.started` | `{}` | 请求已接收并分配 ID，可能正在等待共享执行锁 |
| `text.delta` | `delta` | 可显示的回答增量 |
| `tool.started` | `tool_call_id`, `name` | 工具开始执行 |
| `tool.completed` | `tool_call_id`, `name` | 工具执行完成 |
| `tool.failed` | `tool_call_id`, `name`, `code`, `message` | 工具失败，Agent 仍可能继续 |
| `run.completed` | `content`, `usage`, `stop_reason` | 成功终止；`content` 是最终答案，应替换增量显示内容 |
| `run.failed` | `code`, `message` | 失败终止；固定 `agent_execution_failed` / `Agent execution failed` |

`usage` 仅允许非负整数 `input_tokens`、`output_tokens`、`total_tokens`，无有效数据时为 `null`。`stop_reason` 仅允许已知的停止原因，其他值为 `null`。工具 ID 由 AgentCore 生成，关联同次运行的工具事件，不透传 provider 原始 ID。

连接正常时恰好一个终止事件（`run.completed` 或 `run.failed`）。SDK 未发终止事件便结束、SDK 结果带 `error` 或运行抛异常，均转成 `run.failed`。参数校验在发送流之前完成，无效参数返回 HTTP 422；流开始后，运行错误通过 SSE 终止事件表达，HTTP 状态仍为 200。断连后不再保证交付终止事件。

## 生命周期与敏感数据边界

后端复用 SDK 的 `run_streamed()`，逐条转换事件；`stream_events()` 消费完哨兵后调用 `wait()`，允许成功运行完成正常清理。所有退出路径均关闭事件迭代器并调用句柄 `aclose()`，等待底层任务回收，然后释放与非流式接口共享的执行锁。

SSE 响应继承 FastAPI `StreamingResponse`，对 ASGI 2.3/2.4 都并行监听 `http.disconnect`。即使模型或工具暂时无输出，断连也能取消当前读取、SDK 运行或锁等待。写入 socket 失败及请求任务取消同样触发清理；异步清理在 AnyIO 屏蔽取消的作用域执行。断连会停止后续执行，已经完成的工具副作用和 SDK 会话写入不回滚。

每 15 秒空闲发送 `: ping` 注释心跳，不取消正在等待的 SDK 读取。响应带 `Cache-Control: no-cache, no-transform` 和 `X-Accel-Buffering: no`。部署代理也应关闭此路径的响应缓冲并允许长连接。

敏感数据通过字段白名单控制：不序列化原始 SDK 对象；丢弃 `reasoning.*`、`text.completed`、未知事件、原始内部消息、工具参数/输出、metadata 和异常详情。失败信息固定，不返回堆栈、路径或 SDK 错误原文。

服务启动时从已解析的 nanobot 配置和凭据类环境变量收集已知密钥，包括 MCP headers/env；工具事件中的凭据类参数值也加入当前运行的过滤集合。回答文本和工具名称中的这些值替换成 `[REDACTED]`，流式文本保留可能构成凭据的后缀，覆盖凭据跨多个 delta 的情况。该机制精确过滤已知值，不能识别所有未知凭据、编码变体或任意自然语言中的秘密。

## Fetch 客户端

`frontend/src/chat-stream.js` 提供 `streamChat({ message, sessionId, signal, onEvent })`。它使用 POST Fetch 与 `ReadableStream`，增量解码 UTF-8，处理跨网络分块的 LF/CRLF/CR、多行 `data`、合并帧、心跳、终止事件和提前 EOF；每个事件限制 1 MiB。停止、完成及异常均取消 reader 并释放锁。

页面通过 `AbortController` 支持停止请求，离开页面时也会取消；回答使用 `textContent` 显示。客户端不自动重试或重连，避免重复 POST 执行工具。收到 `run.failed` 或终止事件前连接结束时，会明确标记回答未完成或执行失败。

参考官方接口行为：[Starlette StreamingResponse](https://starlette.dev/responses/#streamingresponse)、[MDN Fetch ReadableStream](https://developer.mozilla.org/en-US/docs/Web/API/Streams_API/Using_readable_streams)。
