import { readSse, SseFormatError, SseReadError } from "./sse.js";

const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const decimal = /^(0|[1-9][0-9]{0,19})$/;
const maxId = 2n ** 64n - 1n;
const name = /^[a-z][a-z0-9_-]{0,63}$/;
const terminalStates = new Set([
  "succeeded",
  "failed",
  "cancelled",
  "timed_out",
]);
const phases = new Set([
  "queued",
  "running",
  "cancelling",
  "needs_review",
  ...terminalStates,
]);
const eventTypes = new Set([
  "text.delta",
  "task.submitted",
  "task.claimed",
  "task.cancellation_requested",
  "task.timeout_requested",
  "task.succeeded",
  "task.failed",
  "task.cancelled",
  "task.timed_out",
  "task.needs_review",
  "task.retry_queued",
  "task.native_turn_persisted",
  "task.review_closed",
  "task.workflow_submitted",
  "task.workflow_recovery_queued",
  "task.workflow_budget_updated",
  "task.step_started",
  "task.step_succeeded",
  "task.step_failed",
  "task.step_interrupted",
  "task.step_reused",
  "tool.execution_started",
  "tool.execution_succeeded",
  "tool.execution_failed_known_no_effect",
  "tool.execution_unknown",
]);
const toolStates = new Set([
  "started",
  "succeeded",
  "failed_known_no_effect",
  "unknown",
]);

function validEventData(event) {
  const data = event.data;
  const validSource =
    typeof data.source_run_id === "string" &&
    uuid.test(data.source_run_id) &&
    data.source_run_id !== event.run_id &&
    Number.isSafeInteger(data.source_generation) &&
    data.source_generation > 0 &&
    data.source_generation < event.generation;
  if (event.type === "text.delta") return typeof data.delta === "string";
  if (event.type === "task.workflow_submitted") {
    return (
      !Object.hasOwn(data, "task_status") &&
      typeof data.workflow_id === "string" &&
      name.test(data.workflow_id) &&
      Number.isSafeInteger(data.version) &&
      data.version > 0 &&
      data.version <= 2 ** 32 - 1
    );
  }
  if (event.type === "task.workflow_budget_updated") {
    return (
      !Object.hasOwn(data, "task_status") &&
      uuid.test(data.step_execution_id) &&
      ["reserved", "settled", "unknown"].includes(data.state)
    );
  }
  if (event.type === "task.workflow_recovery_queued") {
    return (
      !Object.hasOwn(data, "task_status") &&
      validSource &&
      Number.isSafeInteger(data.reused_steps) &&
      data.reused_steps >= 0
    );
  }
  if (event.type.startsWith("task.step_")) {
    const phase = event.type.slice("task.step_".length);
    const state =
      phase === "started"
        ? "running"
        : phase === "reused"
          ? "succeeded"
          : phase;
    return (
      !Object.hasOwn(data, "task_status") &&
      uuid.test(data.step_execution_id) &&
      typeof data.step_id === "string" &&
      name.test(data.step_id) &&
      data.state === state &&
      (phase !== "reused" ||
        (validSource &&
          typeof data.source_step_id === "string" &&
          uuid.test(data.source_step_id)))
    );
  }
  if (event.type.startsWith("tool.execution_")) {
    return (
      toolStates.has(data.state) &&
      event.type === `tool.execution_${data.state}` &&
      uuid.test(data.execution_id) &&
      typeof data.capability_id === "string" &&
      data.capability_id.length > 0 &&
      data.capability_id.length <= 128
    );
  }
  return phases.has(data.task_status);
}

export class TaskEventStreamError extends Error {
  constructor(code, options = {}) {
    super(code);
    this.name = "TaskEventStreamError";
    this.code = code;
    this.status = options.status;
    this.minAvailableId = options.minAvailableId;
    this.lastEventId = options.lastEventId;
  }
}

function eventId(value) {
  if (typeof value !== "string" || !decimal.test(value)) return null;
  const id = BigInt(value);
  return id <= maxId ? id : null;
}

function wait(milliseconds, signal) {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, milliseconds);
    signal?.addEventListener("abort", abort, { once: true });
  });
}

async function expiredCursor(response) {
  const detail = (await response.json().catch(() => null))?.detail;
  return new TaskEventStreamError("event_cursor_expired", {
    status: 410,
    minAvailableId:
      eventId(detail?.min_available_id) !== null
        ? detail.min_available_id
        : undefined,
    lastEventId:
      eventId(detail?.last_event_id) !== null
        ? detail.last_event_id
        : undefined,
  });
}

function parseEvent(frame, taskId, sessionId) {
  let event;
  try {
    event = JSON.parse(frame.data);
  } catch {
    throw new TaskEventStreamError("invalid_stream");
  }
  if (
    event?.type !== frame.type ||
    !eventTypes.has(event.type) ||
    event.schema_version !== 1 ||
    event.task_id !== taskId ||
    !uuid.test(event.session_id) ||
    !uuid.test(event.run_id) ||
    (sessionId && event.session_id !== sessionId) ||
    !Number.isSafeInteger(event.generation) ||
    event.generation < 1 ||
    event.seq !== frame.id ||
    !event.data ||
    typeof event.data !== "object" ||
    Array.isArray(event.data) ||
    !validEventData(event)
  )
    throw new TaskEventStreamError("invalid_stream");
  return event;
}

/** Subscribe and reconnect using GET and the last successfully delivered event ID. */
export async function streamTaskEvents({
  taskId,
  lastEventId = "0",
  signal,
  onEvent = () => {},
  url = `/api/v1/tasks/${encodeURIComponent(taskId)}/events`,
  getHeaders = () => ({}),
  fetchImpl = globalThis.fetch,
  maxReconnects = 5,
}) {
  let cursor = eventId(lastEventId);
  let sessionId;
  let failures = 0;
  if (cursor === null || typeof taskId !== "string" || !uuid.test(taskId)) {
    throw new TaskEventStreamError("invalid_cursor");
  }
  const expectedTask = taskId.toLowerCase();

  while (true) {
    signal?.throwIfAborted();
    let response;
    try {
      response = await fetchImpl(url, {
        method: "GET",
        headers: {
          ...getHeaders(),
          Accept: "text/event-stream",
          "Last-Event-ID": String(cursor),
        },
        signal,
      });
    } catch (error) {
      signal?.throwIfAborted();
      if (error?.name === "AbortError") throw error;
    }
    if (response?.status === 204) return { lastEventId: String(cursor) };
    if (response?.status === 410) throw await expiredCursor(response);
    if (response && !response.ok) {
      await response.body?.cancel();
      if (response.status < 500)
        throw new TaskEventStreamError("http_error", {
          status: response.status,
        });
    } else if (response) {
      if (
        !response.body ||
        !response.headers
          .get("content-type")
          ?.toLowerCase()
          .startsWith("text/event-stream")
      ) {
        await response.body?.cancel();
        throw new TaskEventStreamError("invalid_stream");
      }
      try {
        const completed = await readSse(response.body, async (frame) => {
          const seq = eventId(frame.id);
          if (seq === null || seq === 0n || seq > cursor + 1n)
            throw new TaskEventStreamError("invalid_stream");
          const event = parseEvent(frame, expectedTask, sessionId);
          if (seq <= cursor) return false;
          sessionId = event.session_id;
          await onEvent(event);
          cursor = seq;
          failures = 0;
          return (
            event.type !== "text.delta" &&
            terminalStates.has(event.data.task_status)
          );
        });
        if (completed) return { lastEventId: String(cursor) };
      } catch (error) {
        if (error instanceof SseFormatError)
          throw new TaskEventStreamError("invalid_stream");
        if (!(error instanceof SseReadError)) throw error;
        signal?.throwIfAborted();
        if (error.cause?.name === "AbortError") throw error.cause;
      }
    }
    if (failures >= maxReconnects) {
      throw new TaskEventStreamError("stream_unavailable", {
        lastEventId: String(cursor),
      });
    }
    await wait(250 * 2 ** Math.min(failures, 4), signal);
    failures += 1;
  }
}
