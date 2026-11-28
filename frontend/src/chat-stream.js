import { readSse, SseFormatError, SseReadError } from "./sse.js";

const eventTypes = new Set([
  "run.started", "text.delta", "tool.started", "tool.completed", "tool.failed",
  "run.completed", "run.failed",
  "harness.decision", "harness.warning", "budget.updated",
]);
const harnessTypes = new Set(["harness.decision", "harness.warning", "budget.updated"]);
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const phases = new Set(["requested", "running", "completed", "failed", "cancelled", "blocked"]);
const reasons = new Set(["allowed", "policy", "budget", "loop", "input", "state", "validation", "execution", "cancelled"]);
const failures = Object.freeze({
  agent_execution_failed: "任务执行失败，请稍后重试。",
  command_not_available: "平台不支持此原生命令。",
  budget_exceeded: "已达到执行预算上限。",
  deadline_exceeded: "已达到执行时间上限。",
  usage_unavailable: "用量信息不足，已停止以保护预算。",
  queue_timeout: "排队超时，请稍后重试。",
  cleanup_timeout: "资源清理超时，请联系管理员检查。",
  worker_unavailable: "执行服务暂不可用，请联系管理员检查。",
  loop_detected: "检测到重复调用且无新进展，已停止。",
  server_shutdown: "服务已重启，本次运行已结束。",
  client_disconnected: "连接已停止，以上内容可能不完整。",
});
export function failureMessage(code) {
  return Object.hasOwn(failures, code) ? failures[code] : failures.agent_execution_failed;
}

export class ChatStreamError extends Error {
  constructor(message, code) {
    super(message);
    this.name = "ChatStreamError";
    this.code = code;
  }
}

function protocolError() {
  return new ChatStreamError("流式响应格式错误", "invalid_stream");
}

/** POST SSE client. No automatic retry: repeating a POST can execute tools twice. */
export async function streamChat({
  message, sessionId, signal, onEvent = () => {},
  url = "/api/v1/chat/stream", fetchImpl = globalThis.fetch, headers = {},
}) {
  const response = await fetchImpl(url, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ message, ...(sessionId ? { session_id: sessionId } : {}) }),
    signal,
  });
  if (!response.ok) {
    await response.body?.cancel();
    throw new ChatStreamError(`请求失败（HTTP ${response.status}）`, "http_error");
  }
  if (!response.headers.get("content-type")?.toLowerCase().startsWith("text/event-stream") || !response.body) {
    await response.body?.cancel();
    throw protocolError();
  }

  let runId, assignedSession;
  let harnessSequence = 0;
  try {
    const completed = await readSse(response.body, async ({ type, data }) => {
      if (!eventTypes.has(type)) return;
      let event;
      try { event = JSON.parse(data); } catch { throw protocolError(); }
      if (event?.type !== type || typeof event.run_id !== "string" || typeof event.session_id !== "string"
          || !event.data || typeof event.data !== "object" || Array.isArray(event.data)) throw protocolError();
      if (!runId) {
        if (type !== "run.started") throw protocolError();
        runId = event.run_id;
        assignedSession = event.session_id;
        if (sessionId && assignedSession !== sessionId.toLowerCase()) throw protocolError();
      } else if (event.run_id !== runId || event.session_id !== assignedSession || type === "run.started") {
        throw protocolError();
      }
      if (type === "text.delta" && typeof event.data.delta !== "string") throw protocolError();
      if (type === "run.completed" && typeof event.data.content !== "string") throw protocolError();
      if (harnessTypes.has(type)) {
        const d = event.data;
        if (d.schema_version !== 1 || !Number.isSafeInteger(d.sequence) || d.sequence <= harnessSequence
          || !uuid.test(d.scope_id) || !(d.parent_scope_id === null || uuid.test(d.parent_scope_id))) throw protocolError();
        if (type === "harness.decision" && (!phases.has(d.phase) || !reasons.has(d.reason)
          || !uuid.test(d.tool_call_id) || typeof d.name !== "string" || d.name.length > 128)) throw protocolError();
        if (type === "harness.warning" && d.reason !== "loop_warning") throw protocolError();
        if (type === "budget.updated") {
          for (const key of ["model_attempts", "tool_calls", "reported_tokens", "estimated_tokens", "reserved_tokens", "unknown_usage_calls", "max_model_attempts", "max_tool_calls", "dropped_events"])
            if (!Number.isSafeInteger(d[key]) || d[key] < 0) throw protocolError();
          if (!(d.max_total_tokens === null || Number.isSafeInteger(d.max_total_tokens) && d.max_total_tokens > 0)) throw protocolError();
        }
        harnessSequence = d.sequence;
      }
      await onEvent(event);
      if (type === "run.failed") {
        const code = Object.hasOwn(failures, event.data.code) ? event.data.code : "agent_execution_failed";
        throw new ChatStreamError(failureMessage(code), code);
      }
      return type === "run.completed";
    });
    if (!completed) throw new ChatStreamError("连接提前结束，回答可能不完整", "unexpected_eof");
    return { runId, sessionId: assignedSession };
  } catch (error) {
    if (error instanceof SseFormatError) throw protocolError();
    if (error instanceof SseReadError) throw error.cause;
    throw error;
  }
}
