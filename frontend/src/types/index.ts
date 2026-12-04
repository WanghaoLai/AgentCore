export type DataMode = "demo" | "api";
export type Role = "owner" | "admin" | "member" | "viewer";
export interface AppUser {
  id: string;
  email: string;
  displayName: string;
  role: Role;
  tenantId: string;
  tenantName: string;
}
export interface LoginInput {
  email: string;
  password: string;
}
export interface ModelConfig {
  id: string;
  name: string;
  provider: string;
  model: string;
  baseUrl: string;
  credentialRef: string;
  hasApiKey?: boolean;
  keyHint?: string;
  credentialSource?: "saved" | "env" | "none";
  ownerUserId?: string | null;
  canManage?: boolean;
  temperature: number;
  maxTokens: number;
  enabled: boolean;
  updatedAt: string;
}
export type ModelWrite = Omit<ModelConfig, "id" | "updatedAt"> & {
  apiKey?: string;
  clearApiKey?: boolean;
};
export interface ModelProvider {
  id: string;
  label: string;
  default_base_url: string;
  requires_api_key: boolean;
  endpoints: { label: string; url: string }[];
}
export interface Agent {
  id: string;
  name: string;
  description: string;
  category: string;
  icon: "general" | "code" | "write" | "data";
  ownerUserId?: string | null;
  canManage?: boolean;
  modelConfigId: string | null;
  systemPrompt: string;
  enabled: boolean;
  updatedAt: string;
}
export type MessageStatus = "streaming" | "completed" | "failed" | "cancelled";
export interface ToolCall {
  id: string;
  name: string;
  status:
    | "requested"
    | "running"
    | "completed"
    | "failed"
    | "cancelled"
    | "blocked"
    | "no_effect"
    | "unknown";
  reason?: string;
  scopeId?: string;
  parentScopeId?: string | null;
  receiptId?: string;
  startedAt: string;
  finishedAt?: string;
}
export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  createdAt: string;
  runId?: string;
  tools: ToolCall[];
  usage?: {
    input_tokens?: number;
    output_tokens?: number;
    total_tokens?: number;
  } | null;
  error?: string;
  stopReason?: string | null;
  budget?: HarnessBudget;
  warnings?: string[];
  attachments?: string[];
}
export interface HarnessBudget {
  model_attempts: number;
  tool_calls: number;
  reported_tokens: number;
  estimated_tokens: number;
  reserved_tokens: number;
  unknown_usage_calls: number;
  max_model_attempts: number;
  max_tool_calls: number;
  max_total_tokens: number | null;
  dropped_events: number;
}
export interface ChatSession {
  id: string;
  title: string;
  agentId: string;
  createdAt: string;
  updatedAt: string;
  archived: boolean;
  starred: boolean;
  deletionStatus?: "pending" | "failed";
  messages: ChatMessage[];
}
export type TaskStatus =
  | "queued"
  | "running"
  | "cancelling"
  | "needs_review"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "timed_out";

export interface TaskAddress {
  task_id: string;
  session_id: string;
  status: TaskStatus;
  generation: number;
  kind?: "workflow";
}

export interface WorkflowRef {
  workflow_id: string;
  version: number;
}

export type TaskSubmission =
  | { agent_id: string; message: string }
  | {
      kind: "workflow";
      agent_id: string;
      workflow: WorkflowRef;
      input: { topic: string };
    };

export interface WorkflowStep {
  id: string;
  run_id: string;
  generation: number;
  ordinal: number;
  step_id: string;
  kind: "agent" | "deterministic";
  executor_id: string;
  executor_revision: string;
  runtime_id: string | null;
  trace_id: string | null;
  state: "pending" | "running" | "succeeded" | "failed" | "interrupted";
  reason: string | null;
  started_at: string | null;
  finished_at: string | null;
  checkpoint_event_id?: string | null;
  source?: { id: string; run_id: string; generation: number } | null;
}

export interface TaskArtifact {
  id: string;
  filename: string;
  format: "json" | "markdown";
  size_bytes: number;
  step_id: string;
  step_execution_id: string;
  run_id: string;
  generation: number;
  created_at: string;
}

export interface WorkflowBudget {
  max_model_attempts: number;
  max_tool_calls: number;
  max_tokens: number;
  model_attempts: number;
  tool_calls: number;
  tokens_charged: number;
  deadline_at: string;
  in_flight: number;
  unknown: number;
}

export interface TaskSummary extends TaskAddress {
  title: string;
  agent_id: string;
  created_at: string;
  finished_at: string | null;
}

export interface TaskRun {
  id: string;
  generation: number;
  status: Exclude<TaskStatus, "needs_review"> | "interrupted";
  reason: string | null;
  retry_of_run_id: string | null;
  trace_id: string | null;
  queue_deadline_at: string;
  started_at: string | null;
  heartbeat_at: string | null;
  run_deadline_at: string | null;
  finished_at: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  total_tokens: number | null;
  checkpoints: {
    kind: string;
    event_id: string;
    created_at: string;
  }[];
  tool_executions: {
    id: string;
    capability_id: string;
    state: "started" | "succeeded" | "failed_known_no_effect" | "unknown";
    started_at: string;
    finished_at: string | null;
  }[];
}

export interface TaskReview {
  run_id: string;
  generation: number;
  actor_user_id: string;
  decision: "close" | "retry";
  result_status: "failed" | "cancelled" | "timed_out" | "queued";
  created_at: string;
}

export interface TaskDetail extends TaskSummary {
  reason: string | null;
  stop_intent: string | null;
  deadline_at: string;
  max_runs: number;
  last_event_id: string;
  retry_available: boolean;
  close_review_available: boolean;
  reviews: TaskReview[];
  runs: TaskRun[];
  workflow?: WorkflowRef & {
    definition_digest: string;
    executor_revisions: Record<string, string>;
    recovery_version?: number | null;
  };
  steps?: WorkflowStep[];
  budget?: WorkflowBudget;
}
export interface RunEvent {
  type:
    | "run.started"
    | "text.delta"
    | "tool.started"
    | "tool.completed"
    | "tool.failed"
    | "run.completed"
    | "run.failed"
    | "harness.decision"
    | "harness.warning"
    | "budget.updated";
  run_id: string;
  session_id: string;
  data: {
    delta?: string;
    content?: string;
    tool_call_id?: string;
    name?: string;
    code?: string;
    message?: string;
    usage?: ChatMessage["usage"];
    stop_reason?: string | null;
    schema_version?: number;
    sequence?: number;
    scope_id?: string;
    parent_scope_id?: string | null;
    phase?: ToolCall["status"];
    reason?: string;
    model_attempts?: number;
    tool_calls?: number;
    reported_tokens?: number;
    estimated_tokens?: number;
    reserved_tokens?: number;
    unknown_usage_calls?: number;
    max_model_attempts?: number;
    max_tool_calls?: number;
    max_total_tokens?: number | null;
    dropped_events?: number;
  };
}
export interface ActivityItem {
  id: string;
  title: string;
  detail: string;
  createdAt: string;
  kind: "agent" | "model" | "session";
}
