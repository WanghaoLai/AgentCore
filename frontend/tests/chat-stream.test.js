import test from "node:test";
import assert from "node:assert/strict";
import { streamChat, ChatStreamError } from "../src/chat-stream.js";

const runId = "d9093db6-98c9-43c8-99e3-20ed760509cf";
const sessionId = "be133cfa-1499-494d-b1ec-157c53645907";
const makeEvent = (type, data = {}) => ({ type, run_id: runId, session_id: sessionId, data });
const frame = (event, ending = "\n") => `event: ${event.type}${ending}data: ${JSON.stringify(event)}${ending}${ending}`;
const start = makeEvent("run.started");
const done = makeEvent("run.completed", { content: "最终答案" });
const scope = "4a889ee9-b636-4a68-96c2-c6e5d065f9be";
const common = {schema_version: 1, sequence: 1, scope_id: scope, parent_scope_id: null};

test("accepts versioned governance events and preserves bounded stop reasons", async () => {
  const events = [start, makeEvent("harness.decision", {...common, tool_call_id: scope, name: "message", phase: "blocked", reason: "policy"}),
    makeEvent("harness.warning", {...common, sequence: 3, reason: "loop_warning"}), makeEvent("run.failed", {code: "loop_detected", message: "private error"})];
  const mock = mockResponse(events.map(e => frame(e)).join(""), {bytewise: true});
  const received = [];
  await assert.rejects(streamChat({message: "x", fetchImpl: async () => mock.response, onEvent: e => received.push(e)}), error => error.code === "loop_detected" && !error.message.includes("private"));
  assert.deepEqual(received, events);
  assert.equal(mock.response.body.locked, false);
});

for (const invalid of [
  {...common, schema_version: 2, reason: "loop_warning"},
  {...common, sequence: 0, reason: "loop_warning"},
  {...common, scope_id: "private", reason: "loop_warning"},
  {...common, parent_scope_id: "private", reason: "loop_warning"},
  {...common, reason: "private-error"},
]) test(`rejects invalid governance envelope ${JSON.stringify(invalid)}`, async () => {
  const mock = mockResponse(frame(start) + frame(makeEvent("harness.warning", invalid)) + frame(done));
  await assert.rejects(streamChat({message: "x", fetchImpl: async () => mock.response}), {code: "invalid_stream"});
});

test("rejects duplicate governance sequences and negative budget values", async () => {
  const event = makeEvent("harness.warning", {...common, reason: "loop_warning"});
  const mock = mockResponse(frame(start) + frame(event) + frame(event) + frame(done));
  await assert.rejects(streamChat({message: "x", fetchImpl: async () => mock.response}), {code: "invalid_stream"});
  const budget = mockResponse(frame(start) + frame(makeEvent("budget.updated", {...common, model_attempts: -1})) + frame(done));
  await assert.rejects(streamChat({message: "x", fetchImpl: async () => budget.response}), {code: "invalid_stream"});
});

function mockResponse(text, { bytewise = false, contentType = "text/event-stream", ...options } = {}) {
  const bytes = new TextEncoder().encode(text);
  let index = 0;
  let cancelled = false;
  const body = new ReadableStream({
    pull(controller) {
      if (index === bytes.length) { controller.close(); return; }
      const end = bytewise ? index + 1 : bytes.length;
      controller.enqueue(bytes.slice(index, end));
      index = end;
    },
    cancel() { cancelled = true; },
  });
  const response = new Response(body, { headers: { "content-type": contentType }, ...options });
  return { response, get cancelled() { return cancelled; } };
}

for (const ending of ["\n", "\r\n", "\r"]) {
  test(`handles one-byte UTF-8 chunks and ${JSON.stringify(ending)} framing`, async () => {
    const events = [start, makeEvent("text.delta", { delta: "你好🌍\n下一行" }), done];
    const mock = mockResponse(`: ping${ending}${ending}` + events.map(e => frame(e, ending)).join(""), { bytewise: true });
    const received = [];
    let options;
    const result = await streamChat({ message: "hello", sessionId, onEvent: e => received.push(e),
      fetchImpl: async (url, opts) => { assert.equal(url, "/api/v1/chat/stream"); options = opts; return mock.response; },
    });
    assert.deepEqual(received, events);
    assert.deepEqual(result, { runId, sessionId });
    assert.equal(options.method, "POST");
    assert.equal(options.headers.Accept, "text/event-stream");
    assert.deepEqual(JSON.parse(options.body), { message: "hello", session_id: sessionId });
    assert.equal(mock.response.body.locked, false);
  });
}

test("supports multiple data lines, comments, unknown events and coalesced frames", async () => {
  const multiline = JSON.stringify(done, null, 2).split("\n").map(line => `data: ${line}\n`).join("");
  const text = frame(start) + ": comment\n\nevent: future.event\ndata: ignored\n\n"
    + "event: run.completed\n" + multiline + "\n";
  const mock = mockResponse(text);
  const events = [];
  await streamChat({ message: "x", fetchImpl: async () => mock.response, onEvent: e => events.push(e) });
  assert.deepEqual(events, [start, done]);
});

test("returns the assigned session and stops at completion without waiting for EOF", async () => {
  let cancelled = false;
  const body = new ReadableStream({
    start(controller) { controller.enqueue(new TextEncoder().encode(frame(start) + frame(done))); },
    cancel() { cancelled = true; },
  });
  const result = await streamChat({ message: "x", fetchImpl: async (_, options) => {
    assert.deepEqual(JSON.parse(options.body), { message: "x" });
    return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
  } });
  assert.deepEqual(result, { runId, sessionId });
  assert.equal(cancelled, true);
  assert.equal(body.locked, false);
});

test("failed terminal event reports a generic error and releases the reader", async () => {
  const mock = mockResponse(frame(start) + frame(makeEvent("run.failed", { message: "private credential", code: "private" })));
  const events = [];
  await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response,
    onEvent: e => events.push(e),
  }), error => error instanceof ChatStreamError && error.code === "agent_execution_failed"
    && !error.message.includes("private"));
  assert.equal(events.at(-1).type, "run.failed");
  assert.equal(mock.response.body.locked, false);
});

for (const text of ["", frame(start), frame(start) + "event: run.completed\ndata: {}", frame(start) + "event: run.completed\ndata: {}\n"]) {
  test(`rejects incomplete stream (${text.length} characters)`, async () => {
    const mock = mockResponse(text);
    await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response }), { code: "unexpected_eof" });
    assert.equal(mock.response.body.locked, false);
  });
}

for (const tail of [
  "event: text.delta\ndata: invalid JSON\n\n",
  frame({ ...makeEvent("text.delta", { delta: "x" }), run_id: "other" }),
  frame({ ...makeEvent("text.delta", { delta: "x" }), session_id: "other" }),
  frame(makeEvent("text.delta", { delta: 1 })),
  frame(makeEvent("run.completed", { content: null })),
  frame(start),
]) {
  test(`rejects invalid or mismatched events: ${tail.slice(0, 25)}`, async () => {
    const mock = mockResponse(frame(start) + tail);
    await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response }), { code: "invalid_stream" });
    assert.equal(mock.response.body.locked, false);
  });
}

test("rejects a mismatched supplied session", async () => {
  const mock = mockResponse(frame(start) + frame(done));
  await assert.rejects(streamChat({ message: "x", sessionId: "other", fetchImpl: async () => mock.response }), { code: "invalid_stream" });
});

test("rejects HTTP errors without displaying their response bodies", async () => {
  const mock = mockResponse("private stacktrace", { status: 502 });
  await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response }),
    error => error.code === "http_error" && !error.message.includes("private"));
  assert.equal(mock.cancelled, true);
});

test("rejects a non-SSE content type", async () => {
  const mock = mockResponse("private body", { contentType: "application/json" });
  await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response }), { code: "invalid_stream" });
  assert.equal(mock.cancelled, true);
});

test("cancels and releases the response if the consumer throws", async () => {
  const mock = mockResponse(frame(start) + frame(done));
  await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response,
    onEvent() { throw new Error("consumer failure"); },
  }), /consumer failure/);
  assert.equal(mock.response.body.locked, false);
});

test("passes AbortSignal and releases a reader aborted during a stalled run", async () => {
  const aborter = new AbortController();
  let body;
  let options;
  const promise = streamChat({ message: "x", signal: aborter.signal,
    fetchImpl: async (_, opts) => {
      options = opts;
      body = new ReadableStream({ start(controller) {
        controller.enqueue(new TextEncoder().encode(frame(start)));
        opts.signal.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")));
      } });
      return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
    },
    onEvent() { aborter.abort(); },
  });
  await assert.rejects(promise, { name: "AbortError" });
  assert.equal(options.signal, aborter.signal);
  assert.equal(body.locked, false);
});

test("rejects oversized unterminated events", async () => {
  const mock = mockResponse(frame(start) + "data: " + "x".repeat(1024 * 1024));
  await assert.rejects(streamChat({ message: "x", fetchImpl: async () => mock.response }), { code: "invalid_stream" });
  assert.equal(mock.response.body.locked, false);
});

test('sends authorization only in headers while preserving the SSE contract', async () => {
  const mock = mockResponse(frame(start) + frame(done));
  await streamChat({ message: 'hello', headers: { Authorization: 'Bearer test-token' }, fetchImpl: async (url, options) => {
    assert.equal(options.headers.Authorization, 'Bearer test-token');
    assert.equal(options.headers.Accept, 'text/event-stream');
    assert.equal(String(url).includes('test-token'), false);
    assert.equal(options.body.includes('test-token'), false);
    return mock.response;
  } });
});
