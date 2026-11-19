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
  status: "running" | "completed" | "failed" | "cancelled";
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
  attachments?: string[];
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
    | "run.failed";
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
  };
}
export interface ActivityItem {
  id: string;
  title: string;
  detail: string;
  createdAt: string;
  kind: "agent" | "model" | "session";
}
