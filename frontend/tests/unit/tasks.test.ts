import { AxiosError } from "axios";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, expect, it, vi } from "vitest";
import {
  controlTask,
  getTask,
  listTasks,
  subscribeTaskEvents,
} from "@/api/tasks";
import { http, HttpError } from "@/api/http";
import { sessionApi } from "@/api";
import { useTasksStore } from "@/stores/tasks";
import { TaskEventStreamError, type TaskEvent } from "@/task-events.js";
import type { TaskDetail, TaskStatus } from "@/types";
import { workflowLabel, workflowStepLabel } from "@/utils/tasks";

it("labels only the enterprise research business workflow and its steps", () => {
  const research = { workflow_id: "enterprise-knowledge-research", version: 1 };
  const ordinary = { workflow_id: "prepare-analyze-validate", version: 3 };
  expect(workflowLabel(research)).toBe("企业知识研究 · v1");
  expect(workflowStepLabel(research, "verify-evidence")).toBe("核验引用证据");
  expect(workflowLabel(ordinary)).toBe("prepare-analyze-validate · v3");
  expect(workflowStepLabel(ordinary, "analyze")).toBe("analyze");
});

vi.mock("@/api/tasks", () => ({
  controlTask: vi.fn(),
  getTask: vi.fn(),
  listTasks: vi.fn(),
  subscribeTaskEvents: vi.fn(),
}));
vi.mock("@/api", () => ({ sessionApi: { messages: vi.fn() } }));

const date = "2026-11-28T08:00:00Z";
function detail(
  status: TaskStatus = "running",
  generation = 1,
  seq = "2",
): TaskDetail {
  return {
    task_id: "task",
    session_id: "session",
    title: "后台测试",
    agent_id: "agent",
    status,
    generation,
    created_at: date,
    deadline_at: date,
    finished_at: null,
    max_runs: 2,
    reason: null,
    stop_intent: null,
    last_event_id: seq,
    retry_available: false,
    close_review_available: status === "needs_review",
    reviews: [],
    runs: [
      {
        id: `run-${generation}`,
        status: "running",
        generation,
        trace_id: null,
        retry_of_run_id: null,
        reason: null,
        queue_deadline_at: date,
        started_at: date,
        heartbeat_at: date,
        run_deadline_at: date,
        finished_at: null,
        total_tokens: null,
        input_tokens: null,
        output_tokens: null,
        checkpoints: [],
        tool_executions: [],
      },
    ],
  };
}
function event(
  seq: string,
  type: string,
  data: TaskEvent["data"],
  generation = 1,
): TaskEvent {
  return {
    task_id: "task",
    session_id: "session",
    run_id: `run-${generation}`,
    generation,
    seq,
    type,
    data,
    schema_version: 1,
    created_at: date,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.resetAllMocks();
  vi.mocked(sessionApi.messages).mockResolvedValue([]);
});

it("keeps the newest list request and uses its cursor for pagination", async () => {
  const store = useTasksStore();
  let deliver: (page: Awaited<ReturnType<typeof listTasks>>) => void = () => {};
  vi.mocked(listTasks)
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          deliver = resolve;
        }),
    )
    .mockResolvedValueOnce({ items: [detail("running")], next_cursor: "task" })
    .mockResolvedValueOnce({
      items: [{ ...detail("running"), task_id: "second" }],
      next_cursor: null,
    });
  const old = store.loadList("queued");
  await store.loadList("running");
  deliver({ items: [detail("queued")], next_cursor: null });
  await old;
  await store.loadList("running", true);
  expect(vi.mocked(listTasks).mock.calls[0]![1].aborted).toBe(true);
  expect(vi.mocked(listTasks).mock.calls[2]![0]).toEqual({
    status: "running",
    cursor: "task",
  });
  expect(store.items.map(({ task_id, status }) => [task_id, status])).toEqual([
    ["task", "running"],
    ["second", "running"],
  ]);
});

it("shows startup instructions for explicitly disabled tasks and clears them on refresh", async () => {
  const store = useTasksStore();
  vi.mocked(listTasks)
    .mockImplementationOnce(async () => {
      const response = await http.get("/tasks", {
        adapter: async (config) => {
          throw new AxiosError("Not found", undefined, config, undefined, {
            config,
            data: { detail: { code: "durable_tasks_disabled" } },
            headers: {},
            status: 404,
            statusText: "Not Found",
          });
        },
      });
      return response.data;
    })
    .mockResolvedValueOnce({ items: [], next_cursor: null });
  await store.loadList();
  expect(store.listUnavailable).toBe(true);
  expect(store.listError).toContain("DURABLE_TASKS_ENABLED=true");
  expect(store.listError).toContain("./start.sh");
  await store.loadList();
  expect(store.listUnavailable).toBe(false);
  expect(store.listError).toBe("");
});

it("distinguishes a missing list endpoint from an explicitly disabled task service", async () => {
  const store = useTasksStore();
  vi.mocked(listTasks).mockRejectedValueOnce(new HttpError("unavailable", 404));
  await store.loadList();
  expect(store.listUnavailable).toBe(false);
  expect(store.listError).toBe("任务列表接口不可用，请检查 API 服务。");
});

it("keeps the task list readable during an admission pause", async () => {
  const store = useTasksStore();
  vi.mocked(listTasks)
    .mockResolvedValueOnce({
      items: [detail("running")],
      next_cursor: null,
      submissions_paused: true,
    })
    .mockResolvedValueOnce({
      items: [],
      next_cursor: null,
      submissions_paused: false,
    });
  await store.loadList();
  expect(store.submissionsPaused).toBe(true);
  expect(store.listUnavailable).toBe(false);
  expect(store.items[0]?.status).toBe("running");
  await store.loadList();
  expect(store.submissionsPaused).toBe(false);
});

it("ignores output from an old run and hydrates a committed result after SSE", async () => {
  const store = useTasksStore();
  vi.mocked(getTask)
    .mockResolvedValueOnce(detail("running", 2, "5"))
    .mockResolvedValue(detail("succeeded", 2, "8"));
  vi.mocked(sessionApi.messages)
    .mockResolvedValueOnce([])
    .mockResolvedValue([
      {
        id: "reply",
        role: "assistant",
        status: "completed",
        content: "MySQL result",
        createdAt: date,
        tools: [],
      },
    ]);
  vi.mocked(subscribeTaskEvents).mockImplementation(async ({ onEvent }) => {
    await onEvent(event("3", "text.delta", { delta: "old attempt" }));
    await onEvent(event("6", "text.delta", { delta: "live second run" }, 2));
    await onEvent(
      event("8", "task.succeeded", { task_status: "succeeded" }, 2),
    );
    return { lastEventId: "8" };
  });
  await store.openTask("task");
  await vi.waitFor(() =>
    expect(store.messages[0]?.content).toBe("MySQL result"),
  );
  expect(store.output).toBe("live second run");
  expect(store.detail?.status).toBe("succeeded");
});

it("recovers from a pruned cursor and reconnects from the last delivered event", async () => {
  const store = useTasksStore();
  vi.mocked(getTask).mockResolvedValue(
    detail("running", 1, "9007199254740998"),
  );
  vi.mocked(subscribeTaskEvents)
    .mockRejectedValueOnce(
      new TaskEventStreamError("event_cursor_expired", {
        minAvailableId: "9007199254740996",
      }),
    )
    .mockImplementationOnce(async ({ onEvent }) => {
      await onEvent(
        event("9007199254740996", "text.delta", { delta: "retained" }),
      );
      throw new TaskEventStreamError("stream_unavailable");
    })
    .mockImplementationOnce(() => new Promise(() => {}));
  await store.openTask("task");
  await vi.waitFor(() => expect(store.streamError).not.toBe(""));
  expect(store.partialHistory).toBe(true);
  expect(vi.mocked(subscribeTaskEvents).mock.calls[1]![0].lastEventId).toBe(
    "9007199254740995",
  );
  store.reconnect();
  expect(vi.mocked(subscribeTaskEvents).mock.calls[2]![0].lastEventId).toBe(
    "9007199254740996",
  );
  expect(store.output).toBe("retained");
  store.closeDetail();
});

it("uses the current generation for controls and refreshes rejected retries", async () => {
  const store = useTasksStore();
  vi.mocked(getTask)
    .mockResolvedValueOnce(detail("needs_review", 2))
    .mockResolvedValue(detail("cancelled", 2, "3"));
  vi.mocked(subscribeTaskEvents).mockImplementation(
    () => new Promise(() => {}),
  );
  vi.mocked(controlTask).mockRejectedValue(new HttpError("conflict", 409));
  await store.openTask("task");
  await store.act("retry");
  expect(controlTask).toHaveBeenCalledWith("task", "retry", {
    generation: 2,
    run_id: "run-2",
  });
  expect(store.actionError).toContain("未通过重试校验");
  expect(store.detail?.status).toBe("cancelled");
});

it("closes the current review and refreshes the operator history", async () => {
  const store = useTasksStore();
  const closed = detail("failed", 2, "4");
  closed.reviews = [
    {
      run_id: "run-2",
      generation: 2,
      actor_user_id: "owner",
      decision: "close",
      result_status: "failed",
      created_at: date,
    },
  ];
  vi.mocked(getTask)
    .mockResolvedValueOnce(detail("needs_review", 2, "3"))
    .mockResolvedValue(closed);
  vi.mocked(subscribeTaskEvents).mockImplementation(
    () => new Promise(() => {}),
  );
  vi.mocked(controlTask).mockResolvedValue(closed);
  await store.openTask("task");
  await store.act("review/close");
  expect(controlTask).toHaveBeenCalledWith("task", "review/close", {
    generation: 2,
    run_id: "run-2",
  });
  expect(store.detail?.reviews).toEqual(closed.reviews);
  expect(store.detail?.close_review_available).toBe(false);
  expect(store.acting).toBe(false);
  store.closeDetail();
});

it("aborts a previous viewer and clears its private data on logout", async () => {
  const store = useTasksStore();
  let deliver: (value: TaskDetail) => void = () => {};
  vi.mocked(getTask).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        deliver = resolve;
      }),
  );
  const pending = store.openTask("private");
  store.reset();
  deliver(detail("running"));
  await pending;
  expect(vi.mocked(getTask).mock.calls[0]![1].aborted).toBe(true);
  expect(store.detail).toBe(null);
  expect(subscribeTaskEvents).not.toHaveBeenCalled();
});
