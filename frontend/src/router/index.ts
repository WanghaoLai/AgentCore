import { createRouter, createWebHistory } from "vue-router";
import { useAuthStore } from "@/stores/auth";
export const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: "/login",
      name: "login",
      component: () => import("@/views/LoginView.vue"),
      meta: { title: "登录" },
    },
    {
      path: "/",
      component: () => import("@/layouts/AppLayout.vue"),
      children: [
        { path: "", redirect: "/workbench" },
        {
          path: "overview",
          name: "overview",
          component: () => import("@/views/OverviewView.vue"),
          meta: { title: "系统概览" },
        },
        {
          path: "workbench",
          name: "workbench",
          component: () => import("@/views/WorkbenchView.vue"),
          meta: { title: "Agent 工作台" },
        },
        {
          path: "sessions",
          name: "sessions",
          component: () => import("@/views/SessionsView.vue"),
          meta: { title: "会话历史" },
        },
        {
          path: "tasks",
          name: "tasks",
          component: () => import("@/views/TasksView.vue"),
          meta: { title: "任务中心" },
        },
        {
          path: "tasks/:taskId",
          name: "task-detail",
          component: () => import("@/views/TaskDetailView.vue"),
          meta: { title: "执行详情" },
        },
        {
          path: "agents",
          name: "agents",
          component: () => import("@/views/AgentsView.vue"),
          meta: { title: "Agent 管理" },
        },
        {
          path: "models",
          name: "models",
          component: () => import("@/views/ModelsView.vue"),
          meta: { title: "模型配置" },
        },
        {
          path: "profile",
          name: "profile",
          component: () => import("@/views/ProfileView.vue"),
          meta: { title: "个人中心" },
        },
        {
          path: "capabilities",
          name: "capabilities",
          component: () => import("@/views/CapabilitiesView.vue"),
          meta: { title: "能力与技能" },
        },
      ],
    },
    {
      path: "/:pathMatch(.*)*",
      name: "not-found",
      component: () => import("@/views/NotFoundView.vue"),
      meta: { title: "页面不存在" },
    },
  ],
});
router.beforeEach(async (to) => {
  const auth = useAuthStore();
  await auth.restore();
  if (to.name !== "login" && !auth.authenticated)
    return { name: "login", query: { redirect: to.fullPath } };
  if (to.name === "login" && auth.authenticated) return { name: "workbench" };
});
router.afterEach((to) => {
  document.title = `${to.meta.title || "智能工作空间"} · AgentCore`;
});
