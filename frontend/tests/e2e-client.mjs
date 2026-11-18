// Invoked by the Python integration test against a real Uvicorn TCP server.
import assert from "node:assert/strict";
import { streamChat } from "../src/chat-stream.js";

const baseUrl = process.argv[2];
const url = `${baseUrl}/api/v1/chat/stream`;
const events = [];
const result = await streamChat({ message: "normal", url, onEvent: e => events.push(e) });
assert.deepEqual(events.map(e => e.type), ["run.started", "text.delta", "run.completed"]);
assert.equal(events[1].data.delta, "你好🌍");
assert.equal(events.at(-1).data.content, "你好🌍");
assert.ok(result.sessionId);

await assert.rejects(streamChat({ message: "fail", url, sessionId: result.sessionId }),
  { code: "agent_execution_failed" });

const controller = new AbortController();
let sawPartial = false;
await assert.rejects(streamChat({ message: "stall", url, signal: controller.signal, onEvent(event) {
  if (event.type === "text.delta") { sawPartial = true; controller.abort(); }
} }), { name: "AbortError" });
assert.equal(sawPartial, true);

// A fresh request must finish after abort; otherwise the SDK task or lock leaked.
await streamChat({ message: "normal", sessionId: result.sessionId, url });
assert.equal((await fetch(`${baseUrl}/chat`)).status, 200);
assert.equal((await fetch(`${baseUrl}/assets/chat.js`)).status, 200);
console.log("POST Fetch → Uvicorn → FastAPI → SDK RunStream: completion, failure, abort and recovery passed");
