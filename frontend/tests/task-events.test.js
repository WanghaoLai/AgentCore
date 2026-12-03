import test from "node:test";
import assert from "node:assert/strict";
import { streamTaskEvents } from "../src/task-events.js";

const taskId = "133b4df4-2261-42fb-aaaa-722efa0cad59";
const sessionId = "4a817fa1-f544-48df-b28a-e2599075c251";
const runId = "a6485799-8623-4124-ac8c-b57ee95154a8";

function frame(
  id,
  type = "text.delta",
  data = { delta: "你好🌍" },
  overrides = {},
) {
  const seq = String(id);
  const event = {
    type,
    task_id: taskId,
    session_id: sessionId,
    run_id: runId,
    seq,
    generation: 1,
    schema_version: 1,
    created_at: "2026-11-28T00:00:00+00:00",
    data,
    ...overrides,
  };
  return `id: ${seq}\r\nevent: ${type}\r\ndata: ${JSON.stringify(event)}\r\n\r\n`;
}

function bytewise(text) {
  const bytes = new TextEncoder().encode(text);
  let offset = 0;
  return new Response(
    new ReadableStream({
      pull(controller) {
        if (offset === bytes.length) controller.close();
        else controller.enqueue(bytes.slice(offset, ++offset));
      },
    }),
    { headers: { "content-type": "text/event-stream" } },
  );
}

test("reconnects only with GET, rotates auth and deduplicates committed IDs", async () => {
  const responses = [
    bytewise(": ping\r\n\r\n" + frame(1)),
    bytewise(
      frame(1) +
        frame(2) +
        frame(3, "task.succeeded", { task_status: "succeeded" }),
    ),
  ];
  const delivered = [];
  let count = 0;
  const result = await streamTaskEvents({
    taskId,
    getHeaders: () => ({ Authorization: `Bearer token-${count}` }),
    fetchImpl: async (url, options) => {
      assert.equal(url, `/api/v1/tasks/${taskId}/events`);
      assert.deepEqual(options.headers, {
        Authorization: `Bearer token-${count}`,
        Accept: "text/event-stream",
        "Last-Event-ID": String(count),
      });
      assert.equal(options.method, "GET");
      assert.equal(options.body, undefined);
      return responses[count++];
    },
    onEvent: (event) => delivered.push(event),
  });
  assert.equal(count, 2);
  assert.deepEqual(
    delivered.map(({ seq }) => seq),
    ["1", "2", "3"],
  );
  assert.deepEqual(result, { lastEventId: "3" });
  assert.equal(responses[0].body.locked, false);
  assert.equal(responses[1].body.locked, false);
});

test("accepts drained terminal and uint64-safe cursors", async () => {
  const cursor = "9007199254740992";
  const done = frame("9007199254740993", "task.succeeded", {
    task_status: "succeeded",
  });
  const result = await streamTaskEvents({
    taskId,
    lastEventId: cursor,
    fetchImpl: async (_, { headers }) => {
      assert.equal(headers["Last-Event-ID"], cursor);
      return bytewise(done);
    },
  });
  assert.equal(result.lastEventId, "9007199254740993");
  assert.deepEqual(
    await streamTaskEvents({
      taskId,
      lastEventId: result.lastEventId,
      fetchImpl: async () => new Response(null, { status: 204 }),
    }),
    result,
  );
  await assert.rejects(
    streamTaskEvents({ taskId, lastEventId: "18446744073709551616" }),
    { code: "invalid_cursor" },
  );
});

test("continues across a retry and local persistence until MySQL confirms success", async () => {
  const nextRun = {
    generation: 2,
    run_id: "d5896c86-b2ab-43d2-a1fa-86f08f692c4b",
  };
  const records = [
    ["task.needs_review", "needs_review", {}],
    ["task.retry_queued", "queued", nextRun],
    ["task.native_turn_persisted", "running", nextRun],
    ["task.succeeded", "succeeded", nextRun],
  ];
  const events = [];
  const result = await streamTaskEvents({
    taskId,
    fetchImpl: async () =>
      bytewise(
        records
          .map(([type, task_status, run], index) =>
            frame(index + 1, type, { task_status }, run),
          )
          .join(""),
      ),
    onEvent: (event) => events.push([event.type, event.generation]),
  });
  assert.deepEqual(
    events,
    records.map(([type, , run]) => [type, run.generation ?? 1]),
  );
  assert.deepEqual(result, { lastEventId: "4" });
});

test("reports an expired cursor without advancing or retrying it", async () => {
  let calls = 0;
  await assert.rejects(
    streamTaskEvents({
      taskId,
      fetchImpl: async () => {
        calls += 1;
        return Response.json(
          { detail: { min_available_id: "10", last_event_id: "20" } },
          { status: 410 },
        );
      },
    }),
    {
      code: "event_cursor_expired",
      status: 410,
      minAvailableId: "10",
      lastEventId: "20",
    },
  );
  assert.equal(calls, 1);
});

test("delivers tool execution receipts without stopping at an unknown outcome", async () => {
  const tool = {
    execution_id: runId,
    capability_id: "knowledge:source:search",
  };
  const states = [];
  let requests = 0;
  const result = await streamTaskEvents({
    taskId,
    fetchImpl: async (_url, { headers }) => {
      if (requests++ === 0) {
        return bytewise(
          frame(1, "tool.execution_started", { ...tool, state: "started" }) +
            frame(2, "tool.execution_unknown", { ...tool, state: "unknown" }),
        );
      }
      assert.equal(headers["Last-Event-ID"], "2");
      return bytewise(
        frame(3, "task.needs_review", { task_status: "needs_review" }) +
          frame(4, "task.review_closed", { task_status: "failed" }),
      );
    },
    onEvent: ({ data }) => states.push(data.state ?? data.task_status),
  });
  assert.deepEqual(states, ["started", "unknown", "needs_review", "failed"]);
  assert.equal(result.lastEventId, "4");
});

for (const text of [
  frame(2),
  frame(1, "text.delta", { delta: "x" }, { task_id: sessionId }),
  frame(1, "text.delta", { delta: "x" }, { seq: "2" }),
  frame(1, "text.delta", { delta: 5 }),
]) {
  test(`rejects a malformed or gapped durable frame ${text.slice(0, 18)}`, async () => {
    const response = bytewise(text);
    let calls = 0;
    await assert.rejects(
      streamTaskEvents({
        taskId,
        fetchImpl: async () => {
          calls += 1;
          return response;
        },
      }),
      { code: "invalid_stream" },
    );
    assert.equal(calls, 1);
    assert.equal(response.body.locked, false);
  });
}

test("abort during backoff prevents any new request", async () => {
  const controller = new AbortController();
  let calls = 0;
  await assert.rejects(
    streamTaskEvents({
      taskId,
      signal: controller.signal,
      fetchImpl: async () => {
        calls += 1;
        setTimeout(() => controller.abort(), 0);
        return bytewise("");
      },
    }),
    { name: "AbortError" },
  );
  assert.equal(calls, 1);
});

test("preserves the last delivered ID on EOF when retry budget is spent", async () => {
  const response = bytewise(frame(1));
  await assert.rejects(
    streamTaskEvents({
      taskId,
      maxReconnects: 0,
      fetchImpl: async () => response,
    }),
    { code: "stream_unavailable", lastEventId: "1" },
  );
});

test("a non-retryable authentication failure releases its body", async () => {
  const response = new Response("private diagnostic", { status: 401 });
  await assert.rejects(
    streamTaskEvents({
      taskId,
      fetchImpl: async () => response,
    }),
    { code: "http_error", status: 401 },
  );
  assert.equal(response.bodyUsed, true);
});

test("replays committed workflow steps and budget reservations from the same cursor", async () => {
  const data = { step_id: "analyze", step_execution_id: runId };
  const delivered = [];
  const response = bytewise(
    frame(2, "task.step_started", { ...data, state: "running" }) +
      frame(3, "task.workflow_budget_updated", {
        step_execution_id: runId,
        state: "reserved",
      }) +
      frame(4, "task.step_succeeded", { ...data, state: "succeeded" }) +
      frame(5, "task.succeeded", { task_status: "succeeded" }),
  );
  const result = await streamTaskEvents({
    taskId,
    lastEventId: "1",
    fetchImpl: async (_, { headers }) => {
      assert.equal(headers["Last-Event-ID"], "1");
      return response;
    },
    onEvent: ({ type }) => delivered.push(type),
  });
  assert.deepEqual(result, { lastEventId: "5" });
  assert.deepEqual(delivered, [
    "task.step_started",
    "task.workflow_budget_updated",
    "task.step_succeeded",
    "task.succeeded",
  ]);
});

test("rejects a mismatched workflow step state and a forged terminal budget event", async () => {
  for (const [type, data] of [
    [
      "task.step_started",
      { step_id: "prepare", step_execution_id: runId, state: "failed" },
    ],
    [
      "task.workflow_budget_updated",
      { step_execution_id: runId, state: "reserved", task_status: "failed" },
    ],
  ]) {
    await assert.rejects(
      streamTaskEvents({
        taskId,
        fetchImpl: async () => bytewise(frame(1, type, data)),
      }),
      { code: "invalid_stream" },
    );
  }
});

test("replays recovery provenance before executing the remaining suffix", async () => {
  const source = {
    source_run_id: "a6485799-8623-4124-ac8c-b57ee95154a9",
    source_generation: 1,
  };
  const reused = {
    ...source,
    step_id: "analyze",
    step_execution_id: runId,
    source_step_id: taskId,
    state: "succeeded",
  };
  const generation = { generation: 2 };
  const types = [];
  const result = await streamTaskEvents({
    taskId,
    lastEventId: "4",
    fetchImpl: async () =>
      bytewise(
        frame(
          5,
          "task.workflow_recovery_queued",
          { ...source, reused_steps: 1 },
          generation,
        ) +
          frame(6, "task.step_reused", reused, generation) +
          frame(7, "task.succeeded", { task_status: "succeeded" }, generation),
      ),
    onEvent: ({ type }) => types.push(type),
  });
  assert.deepEqual(types, [
    "task.workflow_recovery_queued",
    "task.step_reused",
    "task.succeeded",
  ]);
  assert.equal(result.lastEventId, "7");
  await assert.rejects(
    streamTaskEvents({
      taskId,
      fetchImpl: async () =>
        bytewise(
          frame(
            1,
            "task.step_reused",
            { ...reused, source_generation: 2 },
            generation,
          ),
        ),
    }),
    { code: "invalid_stream" },
  );
});
