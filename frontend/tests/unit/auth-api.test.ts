import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { authApi, agentApi, modelApi, sessionApi } from "@/api";
import { dataMode } from "@/api/http";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
const user = {
  id: "user",
  email: "local@example.test",
  displayName: "本地用户",
  role: "owner" as const,
  tenantId: "tenant",
  tenantName: "开发空间",
};
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  setActivePinia(createPinia());
});
afterEach(() => vi.restoreAllMocks());
describe("real platform authentication", () => {
  it("uses API mode by default and keeps bearer credentials in memory", async () => {
    expect(dataMode).toBe("api");
    vi.spyOn(authApi, "login").mockResolvedValue({
      token: "private-token",
      user,
    });
    const auth = useAuthStore();
    await auth.login({ email: user.email, password: "private-password" });
    expect(auth.authenticated).toBe(true);
    expect(auth.mode).toBe("api");
    expect(auth.token).toBe("private-token");
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toMatch(
      /private-token|private-password/,
    );
  });
  it("restores identity through the HttpOnly session endpoint once", async () => {
    const restore = vi
      .spyOn(authApi, "session")
      .mockResolvedValue({ token: "restored-token", user });
    const auth = useAuthStore();
    await auth.restore();
    await auth.restore();
    expect(restore).toHaveBeenCalledTimes(1);
    expect(auth.user?.id).toBe("user");
    expect(auth.token).toBe("restored-token");
  });
  it("does not enter a demo identity when a real session expires", async () => {
    vi.spyOn(authApi, "session").mockRejectedValue(new Error("expired"));
    const auth = useAuthStore();
    await auth.restore();
    expect(auth.authenticated).toBe(false);
    expect(auth.mode).toBe("api");
  });
  it("loads the selected session's persisted messages on initial entry", async () => {
    vi.spyOn(authApi, "login").mockResolvedValue({ token: "token", user });
    await useAuthStore().login({ email: user.email, password: "password" });
    vi.spyOn(agentApi, "list").mockResolvedValue([]);
    vi.spyOn(modelApi, "list").mockResolvedValue([]);
    vi.spyOn(sessionApi, "list").mockResolvedValue([
      {
        id: "session",
        title: "会话",
        agentId: "agent",
        createdAt: "now",
        updatedAt: "now",
        archived: false,
        starred: false,
        messages: [],
      },
    ]);
    vi.spyOn(sessionApi, "messages").mockResolvedValue([
      {
        id: "message",
        role: "assistant",
        content: "数据库历史",
        status: "completed",
        createdAt: "now",
        tools: [],
      },
    ]);
    const workspace = useWorkspaceStore();
    await workspace.initialize();
    expect(workspace.activeSession?.messages[0]?.content).toBe("数据库历史");
  });
});
