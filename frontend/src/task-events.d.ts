export interface TaskEvent {
  type: string;
  task_id: string;
  session_id: string;
  run_id: string;
  generation: number;
  seq: string;
  schema_version: 1;
  created_at: string;
  data: {
    delta?: string;
    task_status?: string;
    run_status?: string;
    reason?: string | null;
  };
}

export class TaskEventStreamError extends Error {
  code: string;
  status?: number;
  lastEventId?: string;
  minAvailableId?: string;
}

export function streamTaskEvents(options: {
  taskId: string;
  lastEventId?: string;
  signal?: AbortSignal;
  onEvent?: (event: TaskEvent) => void | Promise<void>;
  url?: string;
  getHeaders?: () => Record<string, string>;
  fetchImpl?: typeof fetch;
  maxReconnects?: number;
}): Promise<{ lastEventId: string }>;
