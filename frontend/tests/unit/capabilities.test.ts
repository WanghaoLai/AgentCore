import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import ElementPlus, { ElMessageBox } from "element-plus";
import CapabilitiesView from "@/views/CapabilitiesView.vue";
import CustomSkillEditor from "@/components/CustomSkillEditor.vue";
import HarnessPanel from "@/components/HarnessPanel.vue";
import ToolTimeline from "@/components/ToolTimeline.vue";
import { capabilityApi, type MCPServer } from "@/api/capabilities";
import { HttpError } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";

let wrapper: ReturnType<typeof mount> | undefined;
beforeEach(async () => {
  setActivePinia(createPinia());
  localStorage.clear();
  sessionStorage.clear();
  useAuthStore().enterDemo();
  await useWorkspaceStore().initialize();
  useAuthStore().mode = "api";
  vi.spyOn(capabilityApi, "config").mockResolvedValue({
    enabled: true,
    child_agents_enabled: false,
    limits: {
      max_model_attempts: 40,
      max_tool_calls: 100,
      max_total_tokens: null,
      execution_timeout_s: 120,
    },
  });
  vi.spyOn(capabilityApi, "mcp").mockResolvedValue({
    revision: 1,
    server_ids: [],
    servers: [{ id: "server", name: "knowledge", enabled: true }],
    can_manage: true,
    configuration_status: "unselected",
  });
  vi.spyOn(capabilityApi, "skills").mockResolvedValue({
    revision: 1,
    names: [],
    skills: [],
    can_manage: true,
  });
  vi.spyOn(capabilityApi, "servers").mockResolvedValue({
    revision: 1,
    servers: [],
  });
  vi.spyOn(capabilityApi, "catalog").mockResolvedValue({
    revision: 1,
    catalog: [],
    releases: [],
  });
});
afterEach(() => {
  wrapper?.unmount();
  wrapper = undefined;
  vi.restoreAllMocks();
});

it("hides administrator publication and disables selection for read-only agents", async () => {
  useAuthStore().user!.role = "viewer";
  vi.mocked(capabilityApi.mcp).mockResolvedValue({
    revision: 1,
    server_ids: [],
    servers: [{ id: "server", name: "knowledge", enabled: true }],
    can_manage: false,
    configuration_status: "unselected",
  });
  vi.mocked(capabilityApi.skills).mockResolvedValue({
    revision: 1,
    names: [],
    skills: [],
    can_manage: false,
  });
  wrapper = mount(CapabilitiesView, { global: { plugins: [ElementPlus] } });
  await flushPromises();
  expect(wrapper.text()).not.toContain("工作空间管理");
  expect(
    wrapper
      .get('input[aria-label="选择服务 knowledge"]')
      .attributes("disabled"),
  ).toBeDefined();
  expect(capabilityApi.servers).not.toHaveBeenCalled();
  expect(wrapper.text()).toContain("当前 Agent 为只读配置");
});

it("saves MCP and Skill selection in one revision and blocks mixed snapshots", async () => {
  const select = vi
    .spyOn(capabilityApi, "select")
    .mockResolvedValue({} as never);
  wrapper = mount(CapabilitiesView, { global: { plugins: [ElementPlus] } });
  await flushPromises();
  await wrapper.get('input[aria-label="选择服务 knowledge"]').setValue(true);
  await wrapper
    .findAll("button")
    .find((b) => b.text() === "保存 Agent 能力")!
    .trigger("click");
  await flushPromises();
  expect(select).toHaveBeenCalledWith(expect.any(String), 1, ["server"], []);
  vi.mocked(capabilityApi.skills).mockResolvedValue({
    revision: 2,
    names: [],
    skills: [],
    can_manage: true,
  });
  await wrapper
    .findAll("button")
    .find((b) => b.text() === "刷新配置")!
    .trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("配置读取期间已更新");
  expect(
    wrapper
      .findAll("button")
      .find((b) => b.text() === "保存 Agent 能力")!
      .attributes("disabled"),
  ).toBeDefined();
});

const service: MCPServer = {
  id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  name: "业务知识服务",
  enabled: true,
  transport: "knowledge",
  tools: ["search", "get_document"],
  resources: [],
  prompts: [],
  has_authorization: false,
};
const confirmed = "confirm" as Awaited<ReturnType<typeof ElMessageBox.confirm>>;

async function openWorkspace() {
  wrapper = mount(CapabilitiesView, { global: { plugins: [ElementPlus] } });
  await flushPromises();
  await wrapper.get("#tab-workspace").trigger("click");
  await flushPromises();
  return wrapper;
}

it("lets an owner manage a workspace with no Agent and confirms deletion by ID", async () => {
  useWorkspaceStore().agents = [];
  const duplicate = { ...service, id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" };
  vi.mocked(capabilityApi.servers)
    .mockResolvedValueOnce({ revision: 1, servers: [service, duplicate] })
    .mockResolvedValueOnce({ revision: 2, servers: [service] });
  vi.mocked(capabilityApi.catalog)
    .mockResolvedValueOnce({ revision: 1, catalog: [], releases: [] })
    .mockResolvedValueOnce({ revision: 2, catalog: [], releases: [] });
  const remove = vi
    .spyOn(capabilityApi, "remove")
    .mockResolvedValue({} as never);
  const confirm = vi
    .spyOn(ElMessageBox, "confirm")
    .mockRejectedValueOnce("cancel")
    .mockResolvedValueOnce(confirmed);
  const view = await openWorkspace();
  expect(capabilityApi.mcp).not.toHaveBeenCalled();
  expect(view.text()).toContain(duplicate.id);
  const action = view.findAll('button[aria-label="删除服务 业务知识服务"]')[1]!;
  await action.trigger("click");
  await flushPromises();
  expect(remove).not.toHaveBeenCalled();
  await action.trigger("click");
  await flushPromises();
  expect(confirm.mock.calls[1]?.[0]).toContain(duplicate.id);
  expect(remove).toHaveBeenCalledExactlyOnceWith(duplicate.id, 1);
  expect(view.text()).not.toContain(duplicate.id);
  expect(view.text()).toContain(service.id);
});

it("refreshes a stale directory after a delete conflict without retrying the delete", async () => {
  vi.mocked(capabilityApi.servers).mockResolvedValue({
    revision: 1,
    servers: [service],
  });
  vi.spyOn(ElMessageBox, "confirm").mockResolvedValue(confirmed);
  const remove = vi
    .spyOn(capabilityApi, "remove")
    .mockRejectedValue(new HttpError("conflict", 409));
  const view = await openWorkspace();
  vi.mocked(capabilityApi.servers).mockResolvedValue({
    revision: 2,
    servers: [service],
  });
  vi.mocked(capabilityApi.catalog).mockResolvedValue({
    revision: 2,
    catalog: [],
    releases: [],
  });
  await view.get('button[aria-label="删除服务 业务知识服务"]').trigger("click");
  await flushPromises();
  expect(view.text()).toContain("工作空间配置已更新，请核对最新配置后重试");
  expect(remove).toHaveBeenCalledExactlyOnceWith(service.id, 1);
  expect(capabilityApi.servers).toHaveBeenCalledTimes(2);
});

it("registers an HTTPS service with the named capabilities and a reference only", async () => {
  const register = vi
    .spyOn(capabilityApi, "register")
    .mockResolvedValue({} as never);
  const view = await openWorkspace();
  await view
    .findAll("button")
    .find((button) => button.text() === "登记知识服务")!
    .trigger("click");
  await flushPromises();
  const form = view.get("#mcp-registration");
  await form.get("input").setValue("文档检索");
  await form.get("select").setValue("https");
  await form.get('input[type="url"]').setValue("https://mcp.example.com/mcp");
  await form
    .get('input[autocomplete="off"]')
    .setValue("env:AGENTCORE_MCP_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA_DOCS_TOKEN");
  await form.findAll("textarea")[0]!.setValue("search\nread\nsearch");
  await form.trigger("submit");
  await flushPromises();
  expect(register).toHaveBeenCalledExactlyOnceWith(1, {
    name: "文档检索",
    transport: "https",
    url: "https://mcp.example.com/mcp",
    authorization_ref:
      "env:AGENTCORE_MCP_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA_DOCS_TOKEN",
    tools: ["search", "read"],
    resources: [],
    prompts: [],
  });
});

it("keeps typed edits visible when another editor changes the skill", async () => {
  const draft = {
    description: "纪要",
    body: "原稿",
    requires_knowledge_mcp: false,
  };
  const read = vi
    .spyOn(capabilityApi, "customSkill")
    .mockResolvedValueOnce({ revision: 3, content: draft })
    .mockResolvedValueOnce({
      revision: 4,
      content: { ...draft, body: "他人已保存" },
    });
  const save = vi
    .spyOn(capabilityApi, "saveCustomSkill")
    .mockRejectedValue(new HttpError("conflict", 409, "revision_conflict"));
  wrapper = mount(CustomSkillEditor, {
    props: { name: "meeting-summary", revision: 2 },
    global: { plugins: [ElementPlus] },
  });
  await flushPromises();
  const body = wrapper.get<HTMLTextAreaElement>("#custom-skill-body");
  await body.setValue("我的编辑");
  const button = (title: string) =>
    wrapper!.findAll("button").find((item) => item.text() === title)!;
  await button("保存并发布").trigger("click");
  await flushPromises();
  expect(save).toHaveBeenCalledExactlyOnceWith(
    "meeting-summary",
    3,
    { ...draft, body: "我的编辑" },
    true,
    false,
  );
  expect(body.element.value).toBe("我的编辑");
  expect(read).toHaveBeenCalledTimes(1);
  expect(button("保存并发布").attributes("disabled")).toBeDefined();
  await button("加载最新草稿").trigger("click");
  await flushPromises();
  expect(body.element.value).toBe("他人已保存");
});

it("renders reported and estimated budgets separately from execution decisions", () => {
  wrapper = mount(HarnessPanel, {
    props: {
      budget: {
        model_attempts: 2,
        tool_calls: 1,
        reported_tokens: 13,
        estimated_tokens: 5,
        reserved_tokens: 8,
        unknown_usage_calls: 1,
        max_model_attempts: 40,
        max_tool_calls: 100,
        max_total_tokens: null,
        dropped_events: 2,
      },
      warnings: ["循环警告"],
    },
  });
  expect(wrapper.text()).toContain("报告 Token 13");
  expect(wrapper.text()).toContain("估算 Token 5");
  expect(wrapper.text()).toContain("部分过程记录已省略");
  const tools = mount(ToolTimeline, {
    props: {
      tools: [
        {
          id: "tool",
          name: "read_session",
          status: "blocked",
          reason: "policy",
          startedAt: "now",
        },
        {
          id: "request",
          name: "search",
          status: "requested",
          startedAt: "now",
        },
      ],
    },
  });
  expect(tools.text()).toContain("已拦截");
  expect(tools.text()).toContain("已请求");
  expect(tools.text()).not.toContain("已完成");
  tools.unmount();
});
