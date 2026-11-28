import { streamTaskEvents, type TaskEvent } from "../task-events.js";
import { apiBase, authorizationHeaders } from "./http";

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
