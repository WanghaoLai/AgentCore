import { streamTaskEvents, type TaskEvent } from "../task-events.js";
import {
  apiBase,
  authorizationHeaders,
  http,
  reportUnauthorized,
} from "./http";
import type {
  TaskAddress,
  TaskArtifact,
  TaskDetail,
  TaskStatus,
  TaskSubmission,
  TaskSummary,
  WorkflowRef,
} from "@/types";

export async function listTasks(
  params: { cursor?: string; status?: TaskStatus },
  signal: AbortSignal,
) {
  return (
    await http.get<{
      items: TaskSummary[];
      next_cursor: string | null;
      submissions_paused?: boolean;
      workflows?: WorkflowRef[];
    }>("/tasks", { params, signal })
  ).data;
}

export async function getTask(taskId: string, signal: AbortSignal) {
  return (
    await http.get<TaskDetail>(`/tasks/${encodeURIComponent(taskId)}`, {
      signal,
    })
  ).data;
}

export async function getTaskArtifacts(taskId: string, signal: AbortSignal) {
  const response = await http.get<{ items: TaskArtifact[] }>(
    `/tasks/${encodeURIComponent(taskId)}/artifacts`,
    { signal },
  );
  return response.data.items;
}

export async function downloadTaskArtifact(
  taskId: string,
  artifactId: string,
  signal: AbortSignal,
) {
  const response = await http.get<Blob>(
    `/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/download`,
    { responseType: "blob", signal },
  );
  return response.data;
}

export async function submitTask(payload: TaskSubmission, key: string) {
  return (
    await http.post<TaskAddress>("/tasks", payload, {
      headers: { "Idempotency-Key": key },
    })
  ).data;
}

export function subscribeTaskEvents(options: {
  taskId: string;
  lastEventId?: string;
  signal: AbortSignal;
  onEvent: (event: TaskEvent) => void | Promise<void>;
}) {
  const authorization = authorizationHeaders().Authorization;
  return streamTaskEvents({
    ...options,
    getHeaders: authorizationHeaders,
    url: `${apiBase}/tasks/${encodeURIComponent(options.taskId)}/events`,
  }).catch((error) => {
    if (
      error.status === 401 &&
      !options.signal.aborted &&
      authorizationHeaders().Authorization === authorization
    ) {
      reportUnauthorized();
    }
    throw error;
  });
}

export async function controlTask(
  taskId: string,
  action: "cancel" | "retry" | "review/close",
  execution: { generation: number; run_id: string },
) {
  const response = await http.post<TaskAddress>(
    `/tasks/${encodeURIComponent(taskId)}/${action}`,
    execution,
  );
  return response.data;
}

export const cancelTask = (
  taskId: string,
  execution: { generation: number; run_id: string },
) => controlTask(taskId, "cancel", execution);
