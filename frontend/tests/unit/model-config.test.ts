import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import ElementPlus, { ElSelect } from "element-plus";
import ModelConfigDialog from "@/components/ModelConfigDialog.vue";
import { modelApi, modelDTO } from "@/api";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import type { ModelConfig, ModelProvider } from "@/types";

const providers: ModelProvider[] = [
  {
    id: "openai",
    label: "OpenAI",
    default_base_url: "https://api.openai.com/v1",
    requires_api_key: true,
    endpoints: [],
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    default_base_url: "https://api.deepseek.com",
    requires_api_key: true,
    endpoints: [],
  },
  {
    id: "custom",
    label: "OpenAI Compatible",
    default_base_url: "",
    requires_api_key: true,
    endpoints: [],
  },
];
let wrappers: ReturnType<typeof mount>[] = [];
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  setActivePinia(createPinia());
  useAuthStore().enterDemo();
  useAuthStore().mode = "api";
  useAuthStore().user!.role = "member";
  vi.spyOn(modelApi, "providers").mockResolvedValue(providers);
  vi.spyOn(modelApi, "discover").mockResolvedValue({
    models: [{ id: "discovered-model", label: "discovered-model" }],
    message: "ok",
  });
  vi.spyOn(modelApi, "test").mockResolvedValue({ ok: true, message: "ok" });
});
afterEach(() => {
  wrappers.forEach((w) => w.unmount());
  wrappers = [];
  vi.restoreAllMocks();
});
async function dialog(model?: ModelConfig) {
  const wrapper = mount(ModelConfigDialog, {
    props: { modelValue: false, model },
    global: {
      plugins: [ElementPlus],
      stubs: {
        ElDialog: {
          props: ["modelValue"],
          template: '<div v-if="modelValue"><slot/><slot name="footer"/></div>',
        },
      },
    },
  });
  wrappers.push(wrapper);
  await wrapper.setProps({ modelValue: true });
  await flushPromises();
  return wrapper;
}
function button(wrapper: ReturnType<typeof mount>, label: string) {
  return wrapper.findAll("button").find((b) => b.text().includes(label))!;
}
const saved: ModelConfig = {
  id: "model-id",
  name: "私有配置",
  provider: "openai",
  model: "saved-model",
  baseUrl: "https://api.openai.com/v1",
  credentialRef: "",
  hasApiKey: true,
  keyHint: "••••abcd",
  credentialSource: "saved",
  canManage: true,
  ownerUserId: "user",
  temperature: 0.7,
  maxTokens: 256,
  enabled: true,
  updatedAt: "now",
};

describe("model connection dialog", () => {
  it("fills the provider URL and lets a member configure a personal key", async () => {
    const wrapper = await dialog();
    const select = wrapper.findAllComponents(ElSelect)[0]!;
    select.vm.$emit("update:modelValue", "deepseek");
    select.vm.$emit("change", "deepseek");
    await flushPromises();
    expect(
      (
        wrapper.get('input[placeholder="https://api.example.com/v1"]')
          .element as HTMLInputElement
      ).value,
    ).toBe("https://api.deepseek.com");
    expect(button(wrapper, "保存配置").attributes("disabled")).toBeUndefined();
  });
  it("offers password visibility, fetches models on blur and clears keys on close", async () => {
    const wrapper = await dialog();
    const key = wrapper.get('input[autocomplete="new-password"]');
    expect(key.attributes("type")).toBe("password");
    await key.setValue("private-user-api-key");
    await key.trigger("blur");
    await flushPromises();
    expect(modelApi.discover).toHaveBeenCalledWith(
      expect.objectContaining({ apiKey: "private-user-api-key" }),
      undefined,
      expect.any(AbortSignal),
    );
    expect(wrapper.text()).toContain("已获取 1 个模型");
    expect(JSON.stringify(useWorkspaceStore().$state)).not.toContain(
      "private-user-api-key",
    );
    expect(
      JSON.stringify({ ...localStorage, ...sessionStorage }),
    ).not.toContain("private-user-api-key");
    await wrapper.setProps({ modelValue: false });
    await wrapper.setProps({ modelValue: true });
    await flushPromises();
    expect(
      (
        wrapper.get('input[autocomplete="new-password"]')
          .element as HTMLInputElement
      ).value,
    ).toBe("");
  });
  it("uses the saved credential by ID without receiving its plaintext", async () => {
    const wrapper = await dialog(saved);
    expect(wrapper.text()).toContain("••••abcd");
    expect(
      (
        wrapper.get('input[autocomplete="new-password"]')
          .element as HTMLInputElement
      ).value,
    ).toBe("");
    await button(wrapper, "获取模型").trigger("click");
    await flushPromises();
    expect(modelApi.discover).toHaveBeenCalledWith(
      expect.objectContaining({ apiKey: undefined }),
      "model-id",
      expect.any(AbortSignal),
    );
    expect(wrapper.text()).not.toContain("private-user-api-key");
  });
  it("discards a late model result after switching provider", async () => {
    let finish!: (value: {
      models: { id: string; label: string }[];
      message: string;
    }) => void;
    vi.mocked(modelApi.discover).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const wrapper = await dialog(saved);
    await button(wrapper, "获取模型").trigger("click");
    const select = wrapper.findAllComponents(ElSelect)[0]!;
    select.vm.$emit("update:modelValue", "deepseek");
    select.vm.$emit("change", "deepseek");
    await flushPromises();
    finish({ models: [{ id: "stale", label: "stale" }], message: "ok" });
    await flushPromises();
    expect(wrapper.text()).not.toContain("已获取 1 个模型");
    expect(modelApi.test).not.toHaveBeenCalled();
  });
  it("keeps manual input available when discovery fails", async () => {
    vi.mocked(modelApi.discover).mockRejectedValue(new Error("暂时不可用"));
    const wrapper = await dialog(saved);
    await button(wrapper, "获取模型").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("仍可手动输入模型 ID");
    const modelSelect = wrapper.findAllComponents(ElSelect).at(-1)!;
    expect(modelSelect.props("allowCreate")).toBe(true);
  });
  it("separates explicit billed testing from listing and disables a removed credential", async () => {
    const wrapper = await dialog(saved);
    expect(wrapper.text()).toContain("可能消耗少量额度");
    expect(modelApi.test).not.toHaveBeenCalled();
    await button(wrapper, "测试连接").trigger("click");
    await flushPromises();
    expect(modelApi.test).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain("连接成功");
    await button(wrapper, "移除凭据").trigger("click");
    await flushPromises();
    expect(button(wrapper, "获取模型").attributes("disabled")).toBeDefined();
  });
  it("keeps raw API keys out of the workspace after save", async () => {
    const store = useWorkspaceStore();
    vi.spyOn(modelApi, "save").mockResolvedValue(saved);
    await store.saveModel({ ...saved, apiKey: "raw-personal-secret" });
    expect(store.models[0]).not.toHaveProperty("apiKey");
    expect(JSON.stringify(store.$state)).not.toContain("raw-personal-secret");
  });
  it("never places transient key fields on public model objects", () => {
    expect(
      modelDTO({ ...saved, apiKey: "new-key", clearApiKey: false }),
    ).toMatchObject({ api_key: "new-key", credential_ref: null });
    expect(modelDTO(saved)).not.toHaveProperty("api_key");
  });
});
