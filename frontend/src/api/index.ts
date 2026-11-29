import axios from "axios";
import { http } from "./http";
import { failureMessage } from "@/chat-stream";
import type {
  Agent,
  AppUser,
  ModelConfig,
  ChatSession,
  LoginInput,
  ModelWrite,
  ModelProvider,
} from "@/types";
// Explicit DTO mapping: the API uses snake_case, components use camelCase.
interface UserDTO {
  id: string;
  email: string;
  display_name: string;
  role_code: AppUser["role"];
  tenant_id: string;
  tenant_name: string;
}
interface AgentDTO {
  id: string;
  name: string;
  description: string;
  category?: string;
  icon?: Agent["icon"];
  model_config_id: string | null;
  system_prompt?: string;
  owner_user_id?: string | null;
  can_manage?: boolean;
  is_enabled: boolean;
  updated_at: string;
}
interface ModelDTO {
  id: string;
  name: string;
  provider: string;
  model: string;
  base_url?: string;
  credential_ref?: string;
  has_api_key?: boolean;
  key_hint?: string;
  credential_source?: "saved" | "env" | "none";
  owner_user_id?: string | null;
  can_manage?: boolean;
  temperature?: number;
  max_tokens?: number;
  is_enabled: boolean;
  updated_at: string;
}
interface SessionDTO {
  id: string;
  title: string;
  agent_id: string;
  created_at: string;
  updated_at: string;
  status: string;
  starred?: boolean;
  deletion_status?: ChatSession["deletionStatus"];
}
export const mapUser = (u: UserDTO): AppUser => ({
  id: u.id,
  email: u.email,
  displayName: u.display_name,
  role: u.role_code,
  tenantId: u.tenant_id,
  tenantName: u.tenant_name,
});
export const mapAgent = (a: AgentDTO): Agent => ({
  id: a.id,
  name: a.name,
  description: a.description || "",
  category: a.category || "通用助手",
  icon: a.icon || "general",
  modelConfigId: a.model_config_id,
  systemPrompt: a.system_prompt || "",
  ownerUserId: a.owner_user_id,
  canManage: a.can_manage,
  enabled: a.is_enabled,
  updatedAt: a.updated_at,
});
export const agentDTO = (a: Omit<Agent, "id" | "updatedAt">) => ({
  name: a.name,
  description: a.description,
  category: a.category,
  icon: a.icon,
  model_config_id: a.modelConfigId,
  system_prompt: a.systemPrompt,
  is_enabled: a.enabled,
});
export const mapModel = (m: ModelDTO): ModelConfig => ({
  id: m.id,
  name: m.name,
  provider: m.provider,
  model: m.model,
  baseUrl: m.base_url || "",
  credentialRef: m.credential_ref || "",
  hasApiKey: m.has_api_key,
  keyHint: m.key_hint || "",
  credentialSource: m.credential_source,
  ownerUserId: m.owner_user_id,
  canManage: m.can_manage,
  temperature: m.temperature ?? 0.7,
  maxTokens: m.max_tokens ?? 8192,
  enabled: m.is_enabled,
  updatedAt: m.updated_at,
});
export const modelDTO = (m: ModelWrite) => ({
  name: m.name,
  provider: m.provider,
  model: m.model,
  base_url: m.baseUrl || null,
  credential_ref:
    m.apiKey?.trim() || m.clearApiKey ? null : m.credentialRef || null,
  ...(m.apiKey?.trim() ? { api_key: m.apiKey.trim() } : {}),
  ...(m.clearApiKey ? { clear_api_key: true } : {}),
  temperature: m.temperature,
  max_tokens: m.maxTokens,
  is_enabled: m.enabled,
});
const mapSession = (s: SessionDTO): ChatSession => ({
  id: s.id,
  title: s.title,
  agentId: s.agent_id,
  createdAt: s.created_at,
  updatedAt: s.updated_at,
  archived: s.status === "archived",
  starred: s.starred || false,
  ...(s.deletion_status ? { deletionStatus: s.deletion_status } : {}),
  messages: [],
});
export const authApi = {
  async session() {
    const { data } = await http.get<{ access_token: string; user: UserDTO }>(
      "/auth/session",
    );
    return { token: data.access_token, user: mapUser(data.user) };
  },
  async logout() {
    await http.post("/auth/logout");
  },
  async login(input: LoginInput) {
    const { data } = await http.post<{ access_token: string; user: UserDTO }>(
      "/auth/login",
      input,
    );
    return { token: data.access_token, user: mapUser(data.user) };
  },
  async updateProfile(displayName: string) {
    const { data } = await http.patch<UserDTO>("/users/me", {
      display_name: displayName,
    });
    return mapUser(data);
  },
};
export const agentApi = {
  async list() {
    return (await http.get<AgentDTO[]>("/agents")).data.map(mapAgent);
  },
  async save(a: Omit<Agent, "id" | "updatedAt">, id?: string) {
    const { data } = id
      ? await http.patch<AgentDTO>(`/agents/${id}`, agentDTO(a))
      : await http.post<AgentDTO>("/agents", agentDTO(a));
    return mapAgent(data);
  },
  async remove(id: string) {
    await http.delete(`/agents/${id}`);
  },
};
export const modelApi = {
  async providers(signal?: AbortSignal) {
    return (await http.get<ModelProvider[]>("/model-providers", { signal }))
      .data;
  },
  async discover(m: ModelWrite, id?: string, signal?: AbortSignal) {
    return (
      await http.post<{
        models: { id: string; label: string }[];
        message: string;
      }>(
        id ? `/model-configs/${id}/discover` : "/model-configs/discover",
        modelDTO(m),
        { signal, timeout: 20000 },
      )
    ).data;
  },
  async test(m: ModelWrite, id?: string, signal?: AbortSignal) {
    return (
      await http.post<{ ok: boolean; message: string }>(
        id ? `/model-configs/${id}/test` : "/model-configs/test",
        modelDTO(m),
        { signal, timeout: 30000 },
      )
    ).data;
  },
  async list() {
    return (await http.get<ModelDTO[]>("/model-configs")).data.map(mapModel);
  },
  async save(m: ModelWrite, id?: string) {
    const { data } = id
      ? await http.patch<ModelDTO>(`/model-configs/${id}`, modelDTO(m))
      : await http.post<ModelDTO>("/model-configs", modelDTO(m));
    return mapModel(data);
  },
  async remove(id: string) {
    await http.delete(`/model-configs/${id}`);
  },
};
export const sessionApi = {
  async list() {
    return (await http.get<SessionDTO[]>("/sessions")).data.map(mapSession);
  },
  async create(agentId: string) {
    return mapSession(
      (await http.post<SessionDTO>("/sessions", { agent_id: agentId })).data,
    );
  },
  async update(
    id: string,
    changes: { title?: string; archived?: boolean; starred?: boolean },
  ) {
    await http.patch(`/sessions/${id}`, {
      title: changes.title,
      status:
        changes.archived === undefined
          ? undefined
          : changes.archived
            ? "archived"
            : "active",
      starred: changes.starred,
    });
  },
  async remove(id: string) {
    const response = await http.delete<{ status: "pending" | "failed" }>(
      `/sessions/${id}`,
    );
    return response.status === 202 ? response.data.status : "completed";
  },
  async messages(
    id: string,
    signal?: AbortSignal,
  ): Promise<ChatSession["messages"]> {
    const { data } = await http.get<
      Array<{
        id: string;
        role: "user" | "assistant";
        content: string;
        status: ChatSession["messages"][number]["status"];
        created_at: string;
        run_id: string;
        error_code?: string | null;
        stop_reason?: string | null;
      }>
    >(`/sessions/${id}/messages`, signal ? { signal } : undefined);
    return data
      .filter((m) => m.role === "user" || m.role === "assistant")
      .map((m) => ({
        id: m.id,
        role: m.role,
        content: m.content,
        status: m.status,
        createdAt: m.created_at,
        runId: m.run_id,
        tools: [],
        stopReason: m.stop_reason,
        error: m.error_code ? failureMessage(m.error_code) : undefined,
      }));
  },
};
export async function checkBackend(): Promise<boolean> {
  try {
    const response = await axios.get("/health", { timeout: 3000 });
    return response.data?.status === "ok";
  } catch {
    return false;
  }
}
