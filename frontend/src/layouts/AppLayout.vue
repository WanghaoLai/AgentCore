<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Bot,
  LayoutDashboard,
  MessageSquare,
  Boxes,
  Database,
  History,
  ListTodo,
  Plus,
  Search,
  X,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  ChevronDown,
  ArrowUpRight,
  HelpCircle,
  LogOut,
  UserRound,
  Check,
  LoaderCircle,
} from "lucide-vue-next";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import { useTasksStore } from "@/stores/tasks";
import { authApi } from "@/api";
const auth = useAuthStore(),
  workspace = useWorkspaceStore(),
  route = useRoute(),
  router = useRouter();
const collapsed = ref(false),
  mobileOpen = ref(false),
  searchOpen = ref(false),
  helpOpen = ref(false),
  query = ref("");
const links = [
  { path: "/overview", title: "系统概览", icon: LayoutDashboard },
  { path: "/workbench", title: "Agent 工作台", icon: MessageSquare },
  { path: "/tasks", title: "任务中心", icon: ListTodo },
  { path: "/agents", title: "Agent 管理", icon: Boxes },
  { path: "/models", title: "模型配置", icon: Database },
  { path: "/capabilities", title: "能力与技能", icon: Settings },
  { path: "/sessions", title: "会话历史", icon: History },
];
const filtered = computed(() =>
  workspace.sessions
    .filter(
      (s) =>
        !s.archived &&
        s.title.toLowerCase().includes(query.value.toLowerCase()),
    )
    .slice(0, 10),
);
function shortcuts(event: KeyboardEvent) {
  if (event.key === "Escape") mobileOpen.value = false;
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    searchOpen.value = true;
    return;
  }
  const target = event.target as HTMLElement;
  if (
    target.closest?.(
      'input, textarea, select, [contenteditable="true"], [role="dialog"]',
    )
  )
    return;
  if (
    event.key.toLowerCase() === "n" &&
    !event.metaKey &&
    !event.ctrlKey &&
    !event.altKey
  ) {
    event.preventDefault();
    void newSession();
  }
}
onMounted(() => {
  void workspace.initialize();
  window.addEventListener("keydown", shortcuts);
});
onBeforeUnmount(() => window.removeEventListener("keydown", shortcuts));
async function newSession() {
  try {
    await workspace.createSession();
    mobileOpen.value = false;
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function openSession(id: string) {
  try {
    await workspace.selectSession(id);
    searchOpen.value = false;
    mobileOpen.value = false;
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function logout() {
  if (workspace.streaming) {
    try {
      await ElMessageBox.confirm("退出将停止正在生成的回答。", "退出工作空间", {
        confirmButtonText: "停止并退出",
        cancelButtonText: "继续工作",
        type: "warning",
      });
    } catch {
      return;
    }
  }
  workspace.reset();
  if (auth.mode === "api") {
    try {
      await authApi.logout();
    } catch {
      ElMessage.error("退出未完成，请检查连接后重试。");
      return;
    }
  }
  auth.logout();
  useTasksStore().reset();
  await router.replace("/login");
}
function menuCommand(command: string) {
  if (command === "logout") void logout();
  else void router.push("/profile");
}
</script>
<template>
  <div
    :class="[
      'app-shell',
      { 'sidebar-collapsed': collapsed, 'mobile-open': mobileOpen },
    ]"
  >
    <div
      v-if="mobileOpen"
      class="sidebar-backdrop"
      @click="mobileOpen = false"
    ></div>
    <aside class="sidebar">
      <button
        class="icon-button sidebar-close"
        aria-label="关闭导航"
        @click="mobileOpen = false"
      >
        <X :size="18" />
      </button>
      <router-link class="brand" to="/workbench" aria-label="AgentCore 工作台"
        ><span class="brand-mark"><Bot :size="22" :stroke-width="1.8" /></span
        ><span class="brand-word"
          >AgentCore<span class="brand-dot">.</span></span
        ><span class="version-label">BETA</span></router-link
      >
      <div class="sidebar-content">
        <button
          class="new-chat-button"
          @click="newSession"
          :disabled="workspace.loading"
        >
          <Plus :size="19" /><span>新建会话</span><kbd>N</kbd>
        </button>
        <button class="sidebar-search" @click="searchOpen = true">
          <Search :size="16" /><span>搜索会话</span><kbd>⌕</kbd>
        </button>
        <div class="nav-label">工作空间</div>
        <nav aria-label="工作空间导航">
          <router-link
            v-for="link in links"
            :key="link.path"
            :to="link.path"
            class="nav-item"
            :class="{
              'router-link-active':
                link.path === '/tasks' && route.name === 'task-detail',
            }"
            :aria-label="link.title"
            :title="link.title"
            @click="mobileOpen = false"
            ><component
              :is="link.icon"
              :size="19"
              :stroke-width="1.7"
            /><span>{{ link.title }}</span
            ><span v-if="link.path === '/agents'" class="nav-count">{{
              workspace.agents.length
            }}</span></router-link
          >
        </nav>
        <div class="recent-header">
          <span>最近会话</span
          ><router-link to="/sessions" aria-label="查看全部会话"
            ><ArrowUpRight :size="14"
          /></router-link>
        </div>
        <div class="recent-list">
          <button
            v-for="session in workspace.recentSessions"
            :key="session.id"
            :class="[
              'recent-item',
              {
                selected:
                  route.name === 'workbench' &&
                  workspace.activeId === session.id,
              },
            ]"
            @click="openSession(session.id)"
          >
            <span
              class="recent-dot"
              :class="{ busy: workspace.busySessionId === session.id }"
            ></span
            ><span>{{ session.title }}</span
            ><LoaderCircle
              v-if="workspace.busySessionId === session.id"
              :size="12"
              class="spin"
            />
          </button>
          <p v-if="!workspace.recentSessions.length" class="recent-empty">
            让新的想法从这里开始
          </p>
        </div>
      </div>
      <div class="sidebar-bottom">
        <div class="workspace-card">
          <span class="workspace-letter">A</span>
          <div>
            <strong>{{ auth.user?.tenantName }}</strong><span>{{
              auth.mode === "demo" ? "本地演示空间" : "团队工作空间"
            }}</span>
          </div>
          <Check :size="15" />
        </div>
        <div class="sidebar-footer">
          <span
            ><span class="small-dot"></span>
            {{
              auth.mode === "demo" ? "演示数据 · 仅供体验" : "已登录工作空间"
            }}</span
          ><button
            class="icon-button"
            :aria-label="collapsed ? '展开侧栏' : '收起侧栏'"
            @click="collapsed = !collapsed"
          >
            <PanelLeftOpen v-if="collapsed" :size="17" /><PanelLeftClose
              v-else
              :size="17"
            />
          </button>
        </div>
      </div>
    </aside>
    <div class="main-shell">
      <header class="topbar">
        <div class="breadcrumb">
          <button
            class="icon-button mobile-menu"
            aria-label="打开导航"
            @click="mobileOpen = true"
          >
            <PanelLeftOpen :size="20" /></button
          ><span class="breadcrumb-space">工作空间</span
          ><span class="breadcrumb-slash">/</span
          ><strong>{{ route.meta.title }}</strong>
        </div>
        <div class="topbar-right">
          <span :class="['mode-pill', { live: auth.mode === 'api' }]"
            ><span></span
            >{{ auth.mode === "demo" ? "演示模式" : "接口模式" }}</span
          ><span class="topbar-divider"></span
          ><button
            class="icon-button"
            aria-label="使用帮助"
            @click="helpOpen = true"
          >
            <HelpCircle :size="19" /></button
          ><button
            class="icon-button"
            aria-label="个人设置"
            @click="router.push('/profile')"
          >
            <Settings :size="19" /></button
          ><el-dropdown trigger="click" @command="menuCommand"
            ><button class="user-menu" aria-label="用户菜单">
              <span class="avatar">{{
                auth.user?.displayName?.slice(0, 1) || "A"
              }}</span><ChevronDown :size="13" /></button
            ><template #dropdown
              ><el-dropdown-menu
                ><el-dropdown-item command="profile"
                  ><UserRound :size="15" />个人中心</el-dropdown-item
                ><el-dropdown-item divided command="logout"
                  ><LogOut :size="15" />退出登录</el-dropdown-item
                ></el-dropdown-menu
              ></template
            ></el-dropdown
          >
        </div>
      </header>
      <main class="route-content">
        <div v-if="workspace.loadError" class="load-error">
          <p>{{ workspace.loadError }}</p>
          <el-button @click="workspace.initialize(true)">重新加载</el-button>
        </div>
        <router-view v-else v-slot="{ Component }"
          ><component :is="Component"
        /></router-view>
      </main>
    </div>
    <el-dialog
      v-model="searchOpen"
      title="搜索会话"
      width="520px"
      class="search-dialog"
      ><el-input v-model="query" placeholder="输入会话名称…" clearable autofocus
        ><template #prefix><Search :size="17" /></template
      ></el-input>
      <div class="search-results">
        <button
          v-for="session in filtered"
          :key="session.id"
          @click="openSession(session.id)"
        >
          <MessageSquare :size="17" /><span>{{ session.title }}</span
          ><ArrowUpRight :size="15" /></button
        ><el-empty
          v-if="!filtered.length"
          description="没有找到相关会话"
          :image-size="60"
        /></div
    ></el-dialog>
    <el-drawer v-model="helpOpen" title="欢迎来到 AgentCore" size="380px"
      ><div class="help-content">
        <span class="brand-mark"><Bot :size="25" /></span>
        <h2>让想法成为行动</h2>
        <p>
          在工作台选择
          Agent，创建会话，即可开始交流。回答会逐步出现，工具执行进度也会同步展示。
        </p>
        <div class="help-item">
          <MessageSquare :size="20" />
          <div>
            <strong>随时开始，也随时暂停</strong>
            <p>生成过程中可点击停止。切换会话不会混入其他会话的回答。</p>
          </div>
        </div>
        <div class="help-item">
          <Database :size="20" />
          <div>
            <strong>清楚知道数据来自哪里</strong>
            <p>
              {{
                auth.mode === "demo"
                  ? "当前使用本地演示数据和模拟回复，不会调用真实模型。可在个人中心选择是否保存演示数据。"
                  : "当前连接后端服务，身份与权限由服务端校验。"
              }}
            </p>
          </div>
        </div>
        <el-button type="primary" @click="helpOpen = false" style="width: 100%"
          >开始探索</el-button
        >
      </div></el-drawer
    >
  </div>
</template>
