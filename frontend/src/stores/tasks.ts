import { defineStore } from "pinia";
import { ref } from "vue";
import { sessionApi } from "@/api";
import {
  controlTask,
  getTask,
  listTasks,
  subscribeTaskEvents,
} from "@/api/tasks";
import { HttpError } from "@/api/http";
import { TaskEventStreamError, type TaskEvent } from "@/task-events.js";
import type {
  ChatMessage,
  TaskDetail,
  TaskStatus,
  TaskSummary,
  WorkflowRef,
} from "@/types";

const OUTPUT_LIMIT = 100_000;
const LIFECYCLE_EVENTS = 24;
const terminal = new Set<TaskStatus>([
  "cancelled",
  "timed_out",
  "failed",
  "succeeded",
]);

function taskError(error: unknown, denied: string, fallback: string) {
  if (error instanceof HttpError) {
    if (error.code === "task_submissions_paused") return error.message;
    if (error.status === 403) return "当前角色没有执行该操作的权限。";
    if (error.status === 404) return denied;
    if (error.status === 401) return "登录已过期，请重新登录。";
  }
  return fallback;
}

export const useTasksStore = defineStore("tasks", () => {
  const items = ref<TaskSummary[]>([]);
  const nextCursor = ref<string | null>(null);
  const listLoading = ref(false);
  const listError = ref("");
  const listUnavailable = ref(false);
  const submissionsPaused = ref(false);
  const workflows = ref<WorkflowRef[]>([]);
  let listRequest: AbortController | undefined;

  const detail = ref<TaskDetail | null>(null);
  const messages = ref<ChatMessage[]>([]);
  const activity = ref<TaskEvent[]>([]);
  const detailError = ref("");
  const messageError = ref("");
  const streamError = ref("");
  const actionError = ref("");
  const acting = ref(false);
  const viewing = ref(false);
  const output = ref("");
  const outputGeneration = ref(0);
  const partialHistory = ref(false);
  let cursor = "0";
  let viewingRequest: AbortController | undefined;

  async function loadList(status?: TaskStatus, append = false) {
    if (append && (!nextCursor.value || listLoading.value)) return;
    listRequest?.abort();
    const request = new AbortController();
    listRequest = request;
    listLoading.value = true;
    listError.value = "";
    if (!append) {
      nextCursor.value = null;
      items.value = [];
    }
    try {
      const page = await listTasks(
        { status, cursor: nextCursor.value ?? undefined },
        request.signal,
      );
      if (request.signal.aborted) return;
      listUnavailable.value = false;
      submissionsPaused.value = page.submissions_paused === true;
      workflows.value = page.workflows ?? [];
      items.value = [...items.value, ...page.items];
      nextCursor.value = page.next_cursor;
    } catch (error) {
      if (!request.signal.aborted) {
        if (
          error instanceof HttpError &&
          error.code === "durable_tasks_disabled"
        ) {
          listUnavailable.value = true;
          listError.value = error.message;
        } else {
          listError.value = taskError(
            error,
            "任务列表接口不可用，请检查 API 服务。",
            "任务列表加载失败，请重试。",
          );
        }
      }
    } finally {
      if (!request.signal.aborted) listLoading.value = false;
    }
  }

  async function snapshot(taskId: string, signal: AbortSignal) {
    const fresh = await getTask(taskId, signal);
    if (signal.aborted) return;
    if (
      !detail.value ||
      BigInt(fresh.last_event_id) >= BigInt(detail.value.last_event_id)
    ) {
      detail.value = fresh;
    }
  }

  async function committedMessages(sessionId: string, signal: AbortSignal) {
    try {
      const fresh = await sessionApi.messages(sessionId, signal);
      if (!signal.aborted) {
        messages.value = fresh;
        messageError.value = "";
      }
    } catch {
      if (!signal.aborted)
        messageError.value = "会话内容读取失败，可重新加载。";
    }
  }

  async function observe(
    taskId: string,
    signal: AbortSignal,
    recoverCursor = true,
  ) {
    try {
      await subscribeTaskEvents({
        taskId,
        lastEventId: cursor,
        signal,
        async onEvent(event) {
          if (signal.aborted || !detail.value) return;
          const generation = detail.value.generation;
          if (
            event.generation >= generation &&
            event.generation > outputGeneration.value
          ) {
            output.value = "";
            outputGeneration.value = event.generation;
          }
          if (event.type === "text.delta") {
            if (
              event.generation === outputGeneration.value &&
              event.generation >= generation
            ) {
              const next = output.value + (event.data.delta || "");
              if (next.length > OUTPUT_LIMIT) partialHistory.value = true;
              output.value = next.slice(-OUTPUT_LIMIT);
            }
          } else {
            if (BigInt(event.seq) > BigInt(detail.value.last_event_id)) {
              await snapshot(taskId, signal);
            }
            if (signal.aborted) return;
            if (
              event.type.startsWith("task.") &&
              event.type !== "task.workflow_budget_updated"
            ) {
              activity.value = [
                ...activity.value.slice(-(LIFECYCLE_EVENTS - 1)),
                event,
              ];
            }
          }
          if (!signal.aborted) cursor = event.seq;
        },
      });
      if (!signal.aborted) {
        await snapshot(taskId, signal);
        if (detail.value)
          await committedMessages(detail.value.session_id, signal);
      }
    } catch (error) {
      if (signal.aborted) return;
      if (
        recoverCursor &&
        error instanceof TaskEventStreamError &&
        error.code === "event_cursor_expired" &&
        error.minAvailableId &&
        BigInt(error.minAvailableId) > 0n
      ) {
        cursor = (BigInt(error.minAvailableId) - 1n).toString();
        partialHistory.value = true;
        await observe(taskId, signal, false);
      } else {
        streamError.value = "实时连接已断开，可从上次收到的位置重新连接。";
      }
    }
  }

  function closeDetail() {
    viewingRequest?.abort();
    viewingRequest = undefined;
    detail.value = null;
    messages.value = [];
    activity.value = [];
    output.value = "";
    outputGeneration.value = 0;
    cursor = "0";
    partialHistory.value = false;
    detailError.value = "";
    messageError.value = "";
    streamError.value = "";
    actionError.value = "";
    acting.value = false;
    viewing.value = false;
  }

  async function openTask(taskId: string) {
    closeDetail();
    const request = new AbortController();
    viewingRequest = request;
    viewing.value = true;
    try {
      await snapshot(taskId, request.signal);
    } catch (error) {
      if (!request.signal.aborted) {
        detailError.value = taskError(
          error,
          "任务不存在或当前账号不可访问。",
          "任务详情加载失败，请重试。",
        );
      }
      return;
    } finally {
      if (!request.signal.aborted) viewing.value = false;
    }
    if (request.signal.aborted || !detail.value) return;
    await committedMessages(detail.value.session_id, request.signal);
    if (!request.signal.aborted) void observe(taskId, request.signal);
  }

  function reconnect() {
    if (!detail.value || !viewingRequest || !streamError.value) return;
    streamError.value = "";
    void observe(detail.value.task_id, viewingRequest.signal);
  }

  async function act(action: "cancel" | "retry" | "review/close") {
    if (!detail.value || !viewingRequest || acting.value) return;
    const { task_id: id, generation, runs } = detail.value;
    const run = runs.find((item) => item.generation === generation);
    if (!run) return;
    const { signal } = viewingRequest;
    acting.value = true;
    actionError.value = "";
    try {
      await controlTask(id, action, { generation, run_id: run.id });
      await snapshot(id, signal);
      if (
        detail.value &&
        !signal.aborted &&
        terminal.has(detail.value.status)
      ) {
        await committedMessages(detail.value.session_id, signal);
      }
    } catch (error) {
      if (signal.aborted) return;
      actionError.value =
        error instanceof HttpError && error.status === 409
          ? action === "retry"
            ? "当前任务未通过重试校验，已刷新执行状态。"
            : "执行状态已变化，请核对当前记录。"
          : taskError(
              error,
              "任务已不可访问。",
              "操作未确认，请刷新任务状态。",
            );
      await snapshot(id, signal).catch(() => {});
    } finally {
      if (!signal.aborted) acting.value = false;
    }
  }

  function reset() {
    listRequest?.abort();
    items.value = [];
    nextCursor.value = null;
    listLoading.value = false;
    listError.value = "";
    listUnavailable.value = false;
    submissionsPaused.value = false;
    workflows.value = [];
    closeDetail();
  }

  return {
    items,
    nextCursor,
    listLoading,
    listError,
    listUnavailable,
    submissionsPaused,
    workflows,
    loadList,
    detail,
    messages,
    activity,
    detailError,
    messageError,
    streamError,
    actionError,
    acting,
    viewing,
    output,
    outputGeneration,
    partialHistory,
    openTask,
    closeDetail,
    reconnect,
    act,
    reset,
  };
});
