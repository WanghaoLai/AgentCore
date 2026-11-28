import { streamTaskEvents, type TaskEvent } from "../task-events.js";
import { apiBase, authorizationHeaders, http } from "./http";

export function subscribeTaskEvents(options: {
  taskId: string;
  lastEventId?: string;
  signal: AbortSignal;
  onEvent: (event: TaskEvent) => void | Promise<void>;
}) {
  return streamTaskEvents({
    ...options,
    getHeaders: authorizationHeaders,
    url: `${apiBase}/tasks/${encodeURIComponent(options.taskId)}/events`,
  });
}

export async function cancelTask(
  taskId: string,
  execution: { generation: number; run_id: string },
) {
  const response = await http.post<{
    task_id: string;
    session_id: string;
    generation: number;
    run_id: string;
    status: string;
    reason: string | null;
    stop_intent: string | null;
  }>(`/tasks/${encodeURIComponent(taskId)}/cancel`, execution);
  return response.data;
}
