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
    execution_id?: string;
    capability_id?: string;
    workflow_id?: string;
    version?: number;
    step_id?: string;
    step_execution_id?: string;
    source_run_id?: string;
    source_step_id?: string;
    source_generation?: number;
    reused_steps?: number;
    state?:
      | "started"
      | "running"
      | "succeeded"
      | "failed_known_no_effect"
      | "unknown"
      | "failed"
      | "interrupted"
      | "reserved"
      | "settled";
  };
}

export class TaskEventStreamError extends Error {
  constructor(
    code: string,
    options?: {
      status?: number;
      lastEventId?: string;
      minAvailableId?: string;
    },
  );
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
