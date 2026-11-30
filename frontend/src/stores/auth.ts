import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { authApi } from "@/api";
import { dataMode } from "@/api/http";
import type { AppUser, LoginInput, DataMode } from "@/types";
const DEMO_KEY = "agentcore.demo.identity";
export const useAuthStore = defineStore("auth", () => {
  const user = ref<AppUser | null>(null);
  const token = ref(""); // Access tokens stay in memory; passwords are never persisted.
  const mode = ref<DataMode>(dataMode);
  let restored = false;
  try {
    if (sessionStorage.getItem(DEMO_KEY) === "active") {
      mode.value = "demo";
      user.value = demoUser();
    }
  } catch {
    /* Private browsing may disable storage. */
  }
  const authenticated = computed(() => user.value !== null);
  const canConfigure = computed(
    () => !!user.value && user.value.role !== "viewer",
  );
  const canManage = computed(
    () => user.value?.role === "owner" || user.value?.role === "admin",
  );
  async function login(input: LoginInput) {
    if (dataMode === "demo") return enterDemo(input.email);
    const result = await authApi.login(input);
    if (!result.token || !result.user.id || !result.user.tenantId)
      throw new Error("登录响应不完整，请联系管理员。");
    mode.value = "api";
    token.value = result.token;
    user.value = result.user;
    try {
      sessionStorage.removeItem(DEMO_KEY);
    } catch {
      /* Optional. */
    }
  }
  async function restore() {
    if (restored || authenticated.value || dataMode === "demo") return;
    restored = true;
    try {
      const result = await authApi.session();
      token.value = result.token;
      user.value = result.user;
      mode.value = "api";
    } catch {
      /* Expired or absent cookie returns to login. */
    }
  }
  function demoUser(email = "developer@agentcore.local"): AppUser {
    return {
      id: "demo-user",
      email,
      displayName: "开发者",
      role: "owner",
      tenantId: "demo-tenant",
      tenantName: "个人工作空间",
    };
  }
  function enterDemo(email?: string) {
    mode.value = "demo";
    token.value = "";
    user.value = demoUser(email);
    try {
      sessionStorage.setItem(DEMO_KEY, "active");
    } catch {
      /* Optional. */
    }
  }
  function logout() {
    token.value = "";
    user.value = null;
    try {
      sessionStorage.removeItem(DEMO_KEY);
    } catch {
      /* Optional. */
    }
  }
  async function updateName(name: string) {
    if (!user.value) return;
    if (mode.value === "api") user.value = await authApi.updateProfile(name);
    else user.value.displayName = name;
  }
  return {
    user,
    token,
    mode,
    authenticated,
    canManage,
    canConfigure,
    login,
    restore,
    enterDemo,
    logout,
    updateName,
  };
});
