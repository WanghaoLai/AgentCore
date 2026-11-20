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
    "requested" | "running" | "completed" | "failed" | "cancelled" | "blocked";
  reason?: string;
  scopeId?: string;
  parentScopeId?: string | null;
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
  messages: ChatMessage[];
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
