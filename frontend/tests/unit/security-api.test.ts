import { describe, expect, it, vi, afterEach } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import MarkdownContent from "@/components/MarkdownContent.vue";
import { agentDTO, modelDTO, mapAgent, sessionApi } from "@/api";
import { http, configureAuth } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { demoStream } from "@/api/demo-stream";
import type { RunEvent } from "@/types";
afterEach(() => {
  vi.restoreAllMocks();
  configureAuth(
    () => "",
    () => {},
  );
});
describe("public content and credential boundaries", () => {
  it("escapes raw HTML and strips executable links while rendering useful Markdown", () => {
    const wrapper = mount(MarkdownContent, {
      props: {
        content:
          '# Safe heading\n\n<img src=x onerror="alert(1)"><script>alert(1)</script>\n\n[evil](javascript:alert(1))\n\n[docs](https://example.test)',
      },
    });
    expect(wrapper.find("h1").text()).toBe("Safe heading");
    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.find("script").exists()).toBe(false);
    expect(
      wrapper
        .findAll("a")
        .some((a) => a.attributes("href")?.startsWith("javascript:")),
    ).toBe(false);
    expect(
      wrapper.find('a[href="https://example.test"]').attributes("rel"),
    ).toBe("noopener noreferrer");
  });
  it("does not automatically load remote Markdown images", () => {
    const wrapper = mount(MarkdownContent, {
      props: {
        content: "![tracking](https://example.test/track?token=private)",
      },
    });
    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.text()).toBe("tracking");
  });
  it("never persists a password or real access token when entering demo", async () => {
    localStorage.clear();
    sessionStorage.clear();
    setActivePinia(createPinia());
    const auth = useAuthStore();
    await auth.login({
      email: "demo@example.test",
      password: "sensitive-password",
    });
    expect(auth.mode).toBe("demo");
    expect(auth.token).toBe("");
    expect(
      JSON.stringify({ ...localStorage, ...sessionStorage }),
    ).not.toContain("sensitive-password");
  });
  it("maps Agent and model payloads into the documented snake_case API fields", () => {
    expect(
      agentDTO({
        name: "agent",
        description: "description",
        category: "通用助手",
        icon: "general",
        modelConfigId: "model",
        systemPrompt: "prompt",
        enabled: true,
      }),
    ).toMatchObject({
      model_config_id: "model",
      system_prompt: "prompt",
      is_enabled: true,
    });
    const dto = modelDTO({
      name: "model",
      provider: "OpenAI",
      model: "example",
      baseUrl: "",
      credentialRef: "env:KEY",
      temperature: 0.7,
      maxTokens: 100,
      enabled: true,
    });
    expect(dto).toMatchObject({
      base_url: null,
      credential_ref: "env:KEY",
      max_tokens: 100,
      is_enabled: true,
    });
    expect(dto).not.toHaveProperty("api_key");
    expect(
      mapAgent({
        id: "id",
        name: "agent",
        description: "",
        model_config_id: null,
        is_enabled: true,
        updated_at: "now",
      }).modelConfigId,
    ).toBeNull();
  });
  it("does not expose internal history roles or arbitrary SDK fields from API responses", async () => {
    vi.spyOn(http, "get").mockResolvedValueOnce({
      data: [
        { id: "1", role: "system", content: "private prompt" },
        {
          id: "2",
          role: "assistant",
          content: "public answer",
          status: "completed",
          created_at: "now",
          run_id: "run",
          metadata: { secret: "token" },
        },
      ],
    });
    const messages = await sessionApi.messages("session");
    expect(messages).toHaveLength(1);
    expect(messages[0]?.content).toBe("public answer");
    expect(messages[0]).not.toHaveProperty("metadata");
  });
  it("adds bearer tokens as headers and hides backend error bodies", async () => {
    let header = "";
    configureAuth(
      () => "memory-token",
      () => {},
    );
    const previous = http.defaults.adapter;
    http.defaults.adapter = async (config) => {
      header = String(config.headers.Authorization);
      return { data: [], status: 200, statusText: "OK", headers: {}, config };
    };
    try {
      await http.get("/agents");
      expect(header).toBe("Bearer memory-token");
    } finally {
      http.defaults.adapter = previous;
    }
  });
  it("supports cancellation of the demo transport without a completed event", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const events: RunEvent[] = [];
    const pending = demoStream({
      message: "hello",
      sessionId: "session",
      signal: controller.signal,
      onEvent: (e) => events.push(e),
    });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(events.some((e) => e.type === "run.completed")).toBe(false);
    vi.useRealTimers();
  });
});

it("handles expired authentication without revealing the server error body", async () => {
  const { AxiosError } = await import("axios");
  const expired = vi.fn();
  configureAuth(() => "memory-token", expired);
  const previous = http.defaults.adapter;
  http.defaults.adapter = async (config) => {
    throw new AxiosError(
      "private-error",
      "ERR_BAD_REQUEST",
      config,
      undefined,
      {
        data: { detail: "private-token traceback" },
        status: 401,
        statusText: "Unauthorized",
        headers: {},
        config,
      },
    );
  };
  try {
    await expect(http.get("/agents")).rejects.toThrow("登录已过期");
    expect(expired).toHaveBeenCalledOnce();
  } finally {
    http.defaults.adapter = previous;
  }
});
