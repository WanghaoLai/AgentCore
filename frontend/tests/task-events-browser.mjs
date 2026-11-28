import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import { chromium } from "@playwright/test";

const [base, taskId, authorization] = process.argv.slice(2);
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  await page.goto(`${base}/health`);
  await page.exposeFunction("reportReplay", () => console.log("REPLAYED"));
  const first = await page.evaluate(
    async ({ taskId, authorization }) => {
      const { streamTaskEvents } = await import("/assets/task-events.js");
      const controller = new AbortController();
      const seen = [];
      try {
        await streamTaskEvents({
          taskId,
          signal: controller.signal,
          getHeaders: () => ({ Authorization: authorization }),
          onEvent(event) {
            seen.push(event);
            if (event.type === "text.delta") controller.abort();
          },
        });
      } catch (error) {
        if (error.name !== "AbortError") throw error;
      }
      return seen;
    },
    { taskId, authorization },
  );
  assert.deepEqual(
    first.map(({ seq }) => seq),
    ["1", "2", "3"],
  );
  assert.equal(first.at(-1).data.delta, "前缀🌍\r\n");
  console.log("DISCONNECTED");

  assert.equal((await lines.next()).value, "resume");
  const resumed = await page.evaluate(
    async ({ taskId, authorization, lastEventId }) => {
      const { streamTaskEvents } = await import("/assets/task-events.js");
      const seen = [];
      const summary = await streamTaskEvents({
        taskId,
        lastEventId,
        getHeaders: () => ({ Authorization: authorization }),
        async onEvent(event) {
          seen.push(event);
          if (seen.length === 1) await window.reportReplay();
        },
      });
      const messages = await (
        await fetch(`/api/v1/sessions/${seen.at(-1).session_id}/messages`, {
          headers: { Authorization: authorization },
        })
      ).json();
      return { seen, summary, messages };
    },
    { taskId, authorization, lastEventId: first.at(-1).seq },
  );
  assert.deepEqual(
    resumed.seen.map(({ seq }) => seq),
    ["4", "5", "6"],
  );
  assert.equal(resumed.seen[0].data.delta, "[REDACTED]第二段");
  assert.equal(resumed.seen[1].data.delta, "尾段");
  assert.equal(resumed.seen[2].type, "task.succeeded");
  assert.equal(resumed.summary.lastEventId, "6");
  assert.equal(resumed.messages.at(-1).content, "最终回答 [REDACTED]");
  console.log("DONE");
} finally {
  await browser.close();
}
