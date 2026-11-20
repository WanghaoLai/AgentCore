import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import ElementPlus from "element-plus";
import CapabilitiesView from "@/views/CapabilitiesView.vue";
import HarnessPanel from "@/components/HarnessPanel.vue";
import ToolTimeline from "@/components/ToolTimeline.vue";
import { capabilityApi } from "@/api/capabilities";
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
  expect(wrapper.text()).not.toContain("管理员发布");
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
