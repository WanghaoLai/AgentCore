import axios from "axios";
import { http } from "./http";
import type {
  Agent,
  AppUser,
  ModelConfig,
  ChatSession,
  LoginInput,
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
  temperature: m.temperature ?? 0.7,
  maxTokens: m.max_tokens ?? 8192,
  enabled: m.is_enabled,
  updatedAt: m.updated_at,
});
export const modelDTO = (m: Omit<ModelConfig, "id" | "updatedAt">) => ({
  name: m.name,
  provider: m.provider,
  model: m.model,
  base_url: m.baseUrl || null,
  credential_ref: m.credentialRef || null,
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
  async list() {
    return (await http.get<ModelDTO[]>("/model-configs")).data.map(mapModel);
  },
  async save(m: Omit<ModelConfig, "id" | "updatedAt">, id?: string) {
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
    await http.delete(`/sessions/${id}`);
  },
  async messages(id: string): Promise<ChatSession["messages"]> {
    const { data } = await http.get<
      Array<{
        id: string;
        role: "user" | "assistant";
        content: string;
        status: ChatSession["messages"][number]["status"];
        created_at: string;
        run_id: string;
      }>
    >(`/sessions/${id}/messages`);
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
