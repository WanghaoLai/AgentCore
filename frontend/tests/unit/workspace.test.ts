import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import { agentApi, modelApi, sessionApi } from "@/api";
import type { RunEvent } from "@/types";
import { runChat } from "@/api/chat";
vi.mock("@/api/chat", () => ({ runChat: vi.fn() }));
const mockedRun = vi.mocked(runChat);
function fakeRun() {
  let callback: ((event: RunEvent) => void) | undefined;
  let resolve: () => void = () => {};
  let reject: (error: Error) => void = () => {};
  mockedRun.mockImplementation((options) => {
    callback = options.onEvent;
    options.signal.addEventListener(
      "abort",
      () => reject(new DOMException("Aborted", "AbortError")),
      { once: true },
    );
    return new Promise<void>((res, rej) => {
      resolve = res;
      reject = rej;
    });
  });
  return {
    emit(type: RunEvent["type"], data: RunEvent["data"] = {}) {
      callback?.({
        type,
        data,
        run_id: "public-run",
        session_id: "public-session",
      });
    },
    finish: () => resolve(),
    fail: (error: Error) => reject(error),
  };
}
beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  sessionStorage.clear();
  mockedRun.mockReset();
  useAuthStore().enterDemo();
});
async function initialized() {
  const store = useWorkspaceStore();
  await store.initialize();
  return store;
}

describe("workspace and relationship management", () => {
  it("loads clearly separated demo data without persisting it by default", async () => {
    const store = await initialized();
    await nextTick();
    expect(store.agents).toHaveLength(4);
    expect(store.models).toHaveLength(2);
    expect(store.activeSession?.title).toBe("项目架构分析");
    expect(store.enabledAgents).toHaveLength(3);
    expect(localStorage.getItem("agentcore.demo.workspace.v1")).toBeNull();
    expect(mockedRun).not.toHaveBeenCalled();
  });
  it("creates and switches independent UUID sessions", async () => {
    const store = await initialized();
    const old = store.activeId;
    const session = await store.createSession();
    expect(session.id).toMatch(/^[\da-f-]{36}$/);
    expect(store.activeSession?.messages).toEqual([]);
    await store.selectSession(old);
    expect(store.activeSession?.title).toBe("项目架构分析");
  });
  it("keeps a failed deletion visible but blocks the conversation until retry succeeds", async () => {
    const store = await initialized();
    const id = store.activeId;
    const auth = useAuthStore();
    auth.mode = "api";
    const request = vi
      .spyOn(sessionApi, "remove")
      .mockResolvedValueOnce("failed")
      .mockResolvedValueOnce("completed");
    try {
      expect(await store.removeSession(id)).toBe("failed");
      expect(store.sessions.find((row) => row.id === id)).toMatchObject({
        deletionStatus: "failed",
        messages: [],
      });
      expect(store.recentSessions.some((row) => row.id === id)).toBe(false);
      await expect(store.selectSession(id)).rejects.toThrow("会话正在删除");
      expect(await store.removeSession(id)).toBe("completed");
      expect(store.sessions.some((row) => row.id === id)).toBe(false);
    } finally {
      request.mockRestore();
    }
  });
  it("rejects duplicate names and disabled model relations", async () => {
    const store = await initialized();
    const { id, updatedAt, ...agent } = store.agents[0]!;
    await expect(
      store.saveAgent({ ...agent, name: ` ${agent.name} ` }),
    ).rejects.toThrow("名称已存在");
    const { id: modelId, updatedAt: _, ...model } = store.models[0]!;
    await store.saveModel({ ...model, enabled: false }, modelId);
    await expect(store.saveAgent({ ...agent, name: "新助手" })).rejects.toThrow(
      "关联模型",
    );
    expect(store.enabledAgents.some((a) => a.modelConfigId === modelId)).toBe(
      false,
    );
  });
  it("preserves configurations referenced by history", async () => {
    const store = await initialized();
    await expect(store.removeAgent(store.agents[0]!.id)).rejects.toThrow(
      "已有相关会话".replace("相关", "关联"),
    );
    await expect(store.removeModel(store.models[0]!.id)).rejects.toThrow(
      "仍被 Agent 使用",
    );
  });
  it("creates, updates and removes unreferenced configurations", async () => {
    const store = await initialized();
    const { id, updatedAt, ...agent } = store.agents[0]!;
    await store.saveAgent({ ...agent, name: "专属助手" });
    const added = store.agents.find((a) => a.name === "专属助手")!;
    await store.saveAgent({ ...agent, name: "已编辑助手" }, added.id);
    expect(store.agents.find((a) => a.id === added.id)?.name).toBe(
      "已编辑助手",
    );
    await store.removeAgent(added.id);
    expect(store.agents.some((a) => a.id === added.id)).toBe(false);
  });
  it("rejects plaintext credentials, URL credentials, queries and invalid model parameters", async () => {
    const store = await initialized();
    const { id, updatedAt, ...model } = store.models[0]!;
    for (const change of [
      { credentialRef: "sk-private-secret" },
      { baseUrl: "https://user:secret@example.test" },
      { baseUrl: "https://example.test?key=secret" },
      { baseUrl: "javascript:alert(1)" },
      { temperature: 3 },
      { maxTokens: 0 },
    ]) {
      await expect(
        store.saveModel({ ...model, name: "invalid", ...change }),
      ).rejects.toThrow();
    }
    expect(store.models).toHaveLength(2);
  });
  it("enforces frontend management controls for read-only roles", async () => {
    const store = await initialized();
    useAuthStore().user!.role = "viewer";
    const { id, updatedAt, ...agent } = store.agents[0]!;
    await expect(
      store.saveAgent({ ...agent, name: "readonly" }),
    ).rejects.toThrow("没有管理权限");
    await expect(store.removeAgent(id)).rejects.toThrow("没有管理权限");
  });
  it("renames, archives and restores sessions without clearing history", async () => {
    const store = await initialized();
    const old = store.activeId;
    const count = store.activeSession!.messages.length;
    await store.updateSession(old, { title: " 已重命名 " });
    expect(store.activeSession?.title).toBe("已重命名");
    await expect(store.updateSession(old, { title: "   " })).rejects.toThrow(
      "会话名称",
    );
    await store.updateSession(old, { archived: true });
    expect(store.activeId).not.toBe(old);
    await store.updateSession(old, { archived: false });
    await store.selectSession(old);
    expect(store.activeSession?.messages).toHaveLength(count);
  });
  it("supports opt-in persistence and recovers interrupted demo messages", async () => {
    const store = await initialized();
    store.saveLocally = true;
    store.activeSession!.messages.push({
      id: "interrupted",
      role: "assistant",
      content: "partial",
      status: "streaming",
      createdAt: new Date().toISOString(),
      tools: [
        {
          id: "pending",
          name: "search",
          status: "running",
          startedAt: new Date().toISOString(),
        },
      ],
    });
    await nextTick();
    expect(localStorage.getItem("agentcore.demo.workspace.v1")).toContain(
      "interrupted",
    );
    store.reset();
    await nextTick();
    await store.initialize();
    const answer = store.sessions
      .flatMap((s) => s.messages)
      .find((m) => m.id === "interrupted")!;
    expect(answer.status).toBe("cancelled");
    expect(answer.tools[0]?.status).toBe("cancelled");
  });
  it("loads API data without silently falling back to demo after failure", async () => {
    const store = useWorkspaceStore();
    useAuthStore().mode = "api";
    vi.spyOn(agentApi, "list").mockRejectedValueOnce(
      new Error("backend unavailable"),
    );
    vi.spyOn(modelApi, "list").mockResolvedValueOnce([]);
    vi.spyOn(sessionApi, "list").mockResolvedValueOnce([]);
    await store.initialize();
    expect(store.loadError).toBe("backend unavailable");
    expect(store.agents).toEqual([]);
    expect(store.initialized).toBe(false);
  });
});

describe("streaming state ownership and resource cleanup", () => {
  it("keeps refused requests blocked and preserves the specific stop reason", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("controlled");
    run.emit("run.started");
    run.emit("harness.decision", {
      tool_call_id: "public-tool",
      name: "message",
      phase: "requested",
    });
    expect(store.activeSession?.messages.at(-1)?.tools[0]?.status).toBe(
      "requested",
    );
    run.emit("harness.decision", {
      tool_call_id: "public-tool",
      name: "message",
      phase: "blocked",
      reason: "policy",
    });
    run.emit("run.failed", { code: "budget_exceeded" });
    run.fail(new Error("transport terminal"));
    await pending;
    const answer = store.activeSession!.messages.at(-1)!;
    expect(answer.tools[0]?.status).toBe("blocked");
    expect(answer.error).toBe("已达到执行预算上限。");
    expect(answer.stopReason).toBe("budget_exceeded");
  });
  it("does not invent successful execution for an unfinished tool request", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("controlled");
    run.emit("tool.started", { tool_call_id: "tool", name: "search" });
    run.emit("run.completed", { content: "answer" });
    run.finish();
    await pending;
    expect(store.activeSession!.messages.at(-1)!.tools[0]?.status).toBe(
      "cancelled",
    );
  });
  it("updates tool calls and replaces partial text with the authoritative final answer", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("hello");
    run.emit("run.started");
    run.emit("text.delta", { delta: "partial" });
    run.emit("tool.started", { tool_call_id: "tool", name: "search" });
    run.emit("tool.completed", { tool_call_id: "tool", name: "search" });
    expect(store.activeSession?.messages.at(-1)?.content).toBe("partial");
    run.emit("run.completed", { content: "final", usage: { total_tokens: 3 } });
    run.finish();
    await pending;
    const answer = store.activeSession!.messages.at(-1)!;
    expect(answer.content).toBe("final");
    expect(answer.tools).toHaveLength(1);
    expect(answer.tools[0]?.status).toBe("completed");
    expect(store.streaming).toBe(false);
  });
  it("keeps stream output in its original session when the user switches conversations", async () => {
    const store = await initialized();
    const first = await store.createSession();
    const run = fakeRun();
    const pending = store.send("one");
    const second = await store.createSession();
    run.emit("text.delta", { delta: "belongs to first" });
    expect(store.activeId).toBe(second.id);
    expect(store.activeSession?.messages).toEqual([]);
    expect(
      store.sessions.find((s) => s.id === first.id)?.messages.at(-1)?.content,
    ).toBe("belongs to first");
    run.emit("run.completed", { content: "done" });
    run.finish();
    await pending;
  });
  it("stops the run and marks pending tool calls as cancelled", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("stop me");
    run.emit("tool.started", { tool_call_id: "tool", name: "search" });
    store.stop();
    await pending;
    expect(store.activeSession?.messages.at(-1)?.status).toBe("cancelled");
    expect(store.activeSession?.messages.at(-1)?.tools[0]?.status).toBe(
      "cancelled",
    );
    expect(store.streaming).toBe(false);
  });
  it("does not leak exception details into messages", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("fail");
    run.fail(new Error("Bearer private-token /internal/path"));
    await pending;
    const answer = store.activeSession!.messages.at(-1)!;
    expect(answer.status).toBe("failed");
    expect(answer.error).not.toContain("private-token");
    expect(store.streaming).toBe(false);
  });
  it("prevents concurrent sends and deleting or archiving an active run", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("active");
    await expect(store.send("second")).rejects.toThrow("已有任务");
    await expect(store.removeSession(store.activeId)).rejects.toThrow("先停止");
    await expect(
      store.updateSession(store.activeId, { archived: true }),
    ).rejects.toThrow("先停止");
    store.stop();
    await pending;
  });
  it("cannot resurrect cleared private data after logout", async () => {
    const store = await initialized();
    await store.createSession();
    const run = fakeRun();
    const pending = store.send("private");
    store.reset();
    useAuthStore().logout();
    run.emit("run.completed", { content: "must not reappear" });
    await pending;
    expect(store.sessions).toEqual([]);
    expect(store.busySessionId).toBe("");
    expect(useAuthStore().authenticated).toBe(false);
  });
  it("rejects oversized input before recording messages or starting a request", async () => {
    const store = await initialized();
    await store.createSession();
    await expect(store.send("x".repeat(20001))).rejects.toThrow("20000");
    expect(store.activeSession?.messages).toEqual([]);
    expect(mockedRun).not.toHaveBeenCalled();
  });
});

it("blocks duplicate sends while an API session is still being created", async () => {
  const store = await initialized();
  useAuthStore().mode = "api";
  store.activeId = "";
  let create: (
    session: NonNullable<typeof store.activeSession>,
  ) => void = () => {};
  vi.spyOn(sessionApi, "create").mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        create = resolve;
      }),
  );
  vi.spyOn(sessionApi, "update").mockResolvedValueOnce(undefined);
  const run = fakeRun();
  const pending = store.send("first task");
  expect(store.preparing).toBe(true);
  await expect(store.send("duplicate task")).rejects.toThrow("已有任务");
  create({
    id: crypto.randomUUID(),
    title: "新会话",
    agentId: store.agents[0]!.id,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    archived: false,
    starred: false,
    messages: [],
  });
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  run.emit("run.completed", { content: "done" });
  run.finish();
  await pending;
  expect(store.preparing).toBe(false);
  expect(store.streaming).toBe(false);
  expect(store.activeSession?.messages).toHaveLength(2);
});

it("ignores an API configuration response arriving after workspace reset", async () => {
  const store = await initialized();
  useAuthStore().mode = "api";
  const { id, updatedAt, ...input } = store.agents[0]!;
  let reply: (agent: (typeof store.agents)[number]) => void = () => {};
  vi.spyOn(agentApi, "save").mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        reply = resolve;
      }),
  );
  const pending = store.saveAgent({ ...input, name: "private configuration" });
  store.reset();
  useAuthStore().logout();
  reply({
    ...input,
    id: "private-agent",
    updatedAt: "now",
    name: "private configuration",
  });
  await expect(pending).rejects.toThrow("工作空间已切换");
  expect(store.agents).toEqual([]);
});

it("marks an invalid transport termination as failed rather than leaving a spinner", async () => {
  const store = await initialized();
  await store.createSession();
  mockedRun.mockResolvedValueOnce(undefined);
  await store.send("test");
  expect(store.activeSession?.messages.at(-1)?.status).toBe("failed");
  expect(store.streaming).toBe(false);
});
