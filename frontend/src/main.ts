import { createApp } from "vue";
import { createPinia } from "pinia";
import ElementPlus from "element-plus";
import zhCn from "element-plus/es/locale/lang/zh-cn";
import "element-plus/dist/index.css";
import "./style.css";
import App from "./App.vue";
import { router } from "./router";
import { configureAuth } from "./api/http";
import { useAuthStore } from "./stores/auth";
import { useWorkspaceStore } from "./stores/workspace";
import { useTasksStore } from "./stores/tasks";
const app = createApp(App);
app.use(createPinia());
const auth = useAuthStore();
configureAuth(
  () => auth.token,
  () => {
    useWorkspaceStore().reset();
    useTasksStore().reset();
    auth.logout();
    const current = router.currentRoute.value;
    if (current.name && current.name !== "login") {
      void router.replace({
        name: "login",
        query: { redirect: current.fullPath },
      });
    }
  },
);
app.use(router).use(ElementPlus, { locale: zhCn }).mount("#app");
