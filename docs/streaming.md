# SSE 流式对话

当前安装和认证步骤见 [Phase 1 文档](phase1.md)。

完整 Vue 系统位于 `/app/`，参见 [前端开发文档](frontend.md)。旧入口 `/chat` 跳转到工作台。

## 启动和验证

安装、管理员初始化、配置模型与 Agent 的步骤参见 [Phase 1 文档](phase1.md)。`/chat` 已跳转到 `/app/workbench`，聊天接口要求有效身份与会话归属。

实现依据仓库真实 SDK：`nanobot.py` 的 `run/run_streamed`，`sdk/types.py` 的事件，以及 `sdk/streaming.py` 的 `stream_events/wait/aclose`。

## 请求与事件协议

请求使用 POST，携带 `Authorization: Bearer <access_token>` 和 JSON：

```json
{"message":"介绍 Agent Harness", "session_id":"已有会话 UUID"}
```

`message` 为 1–20000 字符。已有会话传 `session_id`；新会话传 `agent_id`，由后端校验配置并创建会话。后续沿用同一会话 ID，由 nanobot 原生存储延续模型上下文。前端使用 Fetch 读取 SSE，不使用只支持 GET 的原生 EventSource。

未登录、越权、禁用配置、忙碌会话和参数错误在响应开始前返回 HTTP 错误；运行开始后的错误使用固定 `run.failed` 事件。

响应 `Content-Type: text/event-stream; charset=utf-8`，每帧由 `event` 和单行 JSON `data` 构成，以空行结束。JSON 内换行被转义，无法注入额外 SSE 帧。

```text
event: run.started
data: {"type":"run.started","run_id":"…","session_id":"…","data":{}}

event: text.delta
data: {"type":"text.delta","run_id":"…","session_id":"…","data":{"delta":"你好"}}

event: run.completed
data: {"type":"run.completed","run_id":"…","session_id":"…","data":{"content":"你好","usage":null,"stop_reason":"stop"}}

```

启用 Phase 1.5 观测后，`run.started.data` 额外包含 `trace_id`，用于关联 Langfuse。普通 `/api/v1/chat` 成功响应也增加 `run_id`、`trace_id`（关闭时为 `null`）。配置与数据边界见 [可观测性文档](observability.md)。

所有事件均包含 `type`、`run_id`、`session_id` 和 `data`：

| 事件 | `data` 字段 | 含义 |
| --- | --- | --- |
| `run.started` | `{}` 或启用观测时的 `trace_id` | 请求已接收并分配 ID，可能正在等待共享执行锁 |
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

## 持久化任务 SSE

任务提交与执行见 [Task 3.3 验收记录](phase3-task3.3.md)。用带 Bearer 鉴权的 `GET /api/v1/tasks/{task_id}/events` 订阅，首次回放可省略 `Last-Event-ID` 或填写 `0`。重连发送最后成功处理的 ID，服务端从下一个已提交事件开始。

```text
id: 3
event: text.delta
data: {"type":"text.delta","task_id":"…","session_id":"…","run_id":"…","generation":1,"seq":"3","schema_version":1,"created_at":"…","data":{"delta":"你好"}}

```

序号在同一个 Task 内单调递增，跨 Run 继续累加。SSE 的 `id` 和 JSON 的 `seq` 都用十进制字符串。任务详情提供 `last_event_id`，客户端可从当前快照订阅后续事件。若要获得完整时间线，从 `0` 回放。

| 响应 | 行为 |
| --- | --- |
| 200 | 回放历史并追尾新提交的事件。15 秒无新事件时发送没有 ID 的 `: ping` 心跳。 |
| 204 | 任务已终结且游标已追上。 |
| 401 / 404 | 凭据失效或当前用户无法读取任务。 |
| 422 | 游标格式无效或超出已提交的最新 ID。 |
| 410 | 游标落在已裁剪的历史之前。返回 `event_cursor_expired`、`min_available_id` 和 `last_event_id`。重新取详情后可恢复订阅。 |

Task 生命周期事件与对应状态同事务提交。Worker 会脱敏并合并文本增量，单条 `text.delta` 最多 4096 个 Unicode 字符。任务成功后，完整最终回答从受保护的会话消息接口读取。订阅使用短 MySQL 事务，并在每个查询批次重新验证身份。单连接最多 5 分钟，到达 JWT 有效期也会结束。离开页面或断线只关闭订阅，Worker 按已领取的任务继续运行。

前端 `subscribeTaskEvents` 复用 UTF-8 SSE 解码器。它按 ID 去重，网络断开或服务端短时异常时以退避间隔发起 GET 重连。应用应在事件处理完成后保存其 ID。任务终态会结束客户端订阅。 [Task 3.4 验收记录](phase3-task3.4.md) · [HTML SSE 标准](https://html.spec.whatwg.org/multipage/server-sent-events.html#the-last-event-id-header)

显式取消使用 `POST /api/v1/tasks/{task_id}/cancel`，请求包含当前的 `generation` 和 `run_id`。运行中的任务返回 202，可继续订阅 `task.cancellation_requested`、`task.cancelled` 或 `task.needs_review`。 [Task 3.5 生命周期](phase3-task3.5.md)

发生可安全恢复的失联时，`task.needs_review` 记录旧 Run 中断，随后同一事务中的 `task.retry_queued` 标明已排队的新 Run。SSE 继续使用当前 Task 的事件序号。收到 `task.native_turn_persisted` 后继续读取，最终结果以 `task.succeeded` 为准。 [Task 3.6 Checkpoint 与恢复](phase3-task3.6.md)

`tool.execution_started`、`tool.execution_succeeded`、`tool.execution_failed_known_no_effect` 和 `tool.execution_unknown` 携带 `execution_id`、`capability_id` 和对应的 `state`，与各自的 MySQL 凭据更新同事务提交。工具状态事件之后继续读取任务流。 [Task 3.7 工具执行凭据](phase3-task3.7.md)
