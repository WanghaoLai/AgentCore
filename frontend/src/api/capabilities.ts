import { http } from "./http";

export interface MCPChoice {
  id: string;
  name: string;
  enabled: boolean;
}
export interface MCPSelection {
  revision: number;
  server_ids: string[];
  servers: MCPChoice[];
  can_manage: boolean;
  configuration_status: string;
}
export interface SkillChoice {
  name: string;
  sha256: string;
  enabled: boolean;
  available: boolean;
  reason: string | null;
  description: string;
  invocation: string;
}
export interface SkillSelection {
  revision: number;
  names: string[];
  skills: SkillChoice[];
  can_manage: boolean;
}
export interface MCPServer extends MCPChoice {
  transport: "knowledge" | "https";
  tools: string[];
  resources: string[];
  prompts: string[];
  has_authorization: boolean;
}
export interface MCPRegistration {
  name: string;
  transport: MCPServer["transport"];
  url?: string;
  authorization_ref?: string;
  tools: string[];
  resources: string[];
  prompts: string[];
}
export interface SkillCatalog {
  revision: number;
  catalog: {
    name: string;
    sha256: string;
    description: string;
    source: "repository" | "workspace";
  }[];
  releases: { name: string; sha256: string; enabled: boolean }[];
}
export interface CustomSkillContent {
  description: string;
  body: string;
  requires_knowledge_mcp: boolean;
}
export interface HarnessConfig {
  enabled: boolean;
  child_agents_enabled: boolean;
  limits: {
    max_model_attempts: number;
    max_tool_calls: number;
    max_total_tokens: number | null;
    execution_timeout_s: number;
  };
}

export const capabilityApi = {
  async config(): Promise<HarnessConfig> {
    return (await http.get("/harness/config")).data;
  },
  async mcp(id: string): Promise<MCPSelection> {
    return (await http.get(`/agents/${id}/mcp`)).data;
  },
  async skills(id: string): Promise<SkillSelection> {
    return (await http.get(`/agents/${id}/skills`)).data;
  },
  async servers(): Promise<{ revision: number; servers: MCPServer[] }> {
    return (await http.get("/mcp/servers")).data;
  },
  async catalog(): Promise<SkillCatalog> {
    return (await http.get("/skills")).data;
  },
  async customSkill(
    name: string,
  ): Promise<{ revision: number; content: CustomSkillContent }> {
    return (await http.get(`/skills/custom/${encodeURIComponent(name)}`)).data;
  },
  async saveCustomSkill(
    name: string,
    revision: number,
    content: CustomSkillContent,
    publish: boolean,
    create: boolean,
  ) {
    const payload = { expected_revision: revision, content, publish };
    return create
      ? http.post("/skills/custom", { ...payload, name })
      : http.put(`/skills/custom/${encodeURIComponent(name)}`, payload);
  },
  async select(
    id: string,
    revision: number,
    server_ids: string[],
    names: string[],
  ) {
    return http.put(`/agents/${id}/capabilities`, {
      expected_revision: revision,
      server_ids,
      names,
    });
  },
  async register(revision: number, service: MCPRegistration) {
    return http.post("/mcp/servers", {
      expected_revision: revision,
      ...service,
    });
  },
  async enable(id: string, revision: number, enabled: boolean) {
    return http.patch(`/mcp/servers/${id}`, {
      expected_revision: revision,
      enabled,
    });
  },
  async remove(id: string, revision: number) {
    return http.delete(`/mcp/servers/${id}`, { params: { revision } });
  },
  async publish(name: string, revision: number, enabled = true) {
    return http.post("/skills/publish", {
      expected_revision: revision,
      name,
      enabled,
    });
  },
};
