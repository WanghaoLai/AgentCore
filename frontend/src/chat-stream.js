const eventTypes = new Set([
  "run.started", "text.delta", "tool.started", "tool.completed", "tool.failed",
  "run.completed", "run.failed",
]);
const maxEventSize = 1024 * 1024;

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

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let buffer = "", eventName = "", dataLines = [], eventSize = 0;
  let runId, assignedSession;
  let terminal = false;

  async function line(value) {
    if (value === "") {
      const data = dataLines.join("\n");
      const type = eventName;
      eventName = "";
      dataLines = [];
      eventSize = 0;
      if (!data || !eventTypes.has(type)) return;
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
      await onEvent(event);
      if (type === "run.failed") {
        throw new ChatStreamError("Agent 执行失败，请重试", "agent_execution_failed");
      }
      terminal = type === "run.completed";
      return;
    }
    if (value.startsWith(":")) return; // Heartbeat/comment.
    eventSize += value.length;
    if (eventSize > maxEventSize) throw protocolError();
    const colon = value.indexOf(":");
    const key = colon < 0 ? value : value.slice(0, colon);
    const field = colon < 0 ? "" : value.slice(colon + 1).replace(/^ /, "");
    if (key === "event") eventName = field;
    if (key === "data") dataLines.push(field);
  }

  async function consume(final = false) {
    while (!terminal) {
      const match = /\r\n|\r|\n/.exec(buffer);
      if (!match) break;
      // A CRLF delimiter can straddle two network chunks.
      if (!final && match[0] === "\r" && match.index === buffer.length - 1) break;
      const value = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);
      await line(value);
    }
    if (!terminal && buffer.length + eventSize > maxEventSize) throw protocolError();
  }

  try {
    while (!terminal) {
      const { value, done } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      await consume(done);
      if (done) break;
    }
    if (!terminal) throw new ChatStreamError("连接提前结束，回答可能不完整", "unexpected_eof");
    return { runId, sessionId: assignedSession };
  } finally {
    // Release the socket on completion, protocol error, callback error or abort.
    try { await reader.cancel(); } catch { /* Already aborted/closed. */ }
    reader.releaseLock();
  }
}
