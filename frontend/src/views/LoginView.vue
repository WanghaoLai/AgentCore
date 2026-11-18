<script setup lang="ts">
import { reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Bot,
  ArrowRight,
  ArrowUpRight,
  ShieldCheck,
  Sparkles,
  Layers,
  Workflow,
  Eye,
  EyeOff,
  Mail,
  LockKeyhole,
} from "lucide-vue-next";
import { ElMessage, ElMessageBox } from "element-plus";
import type { FormInstance, FormRules } from "element-plus";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import { dataMode } from "@/api/http";
const auth = useAuthStore(),
  workspace = useWorkspaceStore(),
  router = useRouter(),
  route = useRoute();
const form = reactive({ email: "", password: "" }),
  remember = ref(false),
  reveal = ref(false),
  loading = ref(false),
  formRef = ref<FormInstance>();
try {
  form.email = localStorage.getItem("agentcore.remembered-email") || "";
  remember.value = !!form.email;
} catch {
  /* Optional. */
}
const rules: FormRules = {
  email: [
    { required: true, message: "请输入邮箱", trigger: "blur" },
    { type: "email", message: "请输入有效的邮箱地址", trigger: "blur" },
  ],
  password: [{ required: true, message: "请输入密码", trigger: "blur" }],
};
async function finish() {
  workspace.reset();
  const redirect =
    typeof route.query.redirect === "string" &&
    /^\/(?!\/)/.test(route.query.redirect) &&
    !route.query.redirect.startsWith("/login")
      ? route.query.redirect
      : "/workbench";
  await router.replace(redirect);
}
async function submit() {
  if (!(await formRef.value?.validate().catch(() => false))) return;
  loading.value = true;
  try {
    await auth.login(form);
    try {
      if (remember.value)
        localStorage.setItem("agentcore.remembered-email", form.email);
      else localStorage.removeItem("agentcore.remembered-email");
    } catch {
      /* Optional. */
    }
    await finish();
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    loading.value = false;
    form.password = "";
  }
}
async function demo() {
  auth.enterDemo();
  await finish();
}
function forgot() {
  void ElMessageBox.alert(
    "请联系工作空间管理员重置密码。当前前端不提供密码邮件服务。",
    "找回访问权限",
    { confirmButtonText: "知道了" },
  );
}
</script>
<template>
  <div class="login-page">
    <section class="login-story">
      <router-link to="/" class="brand login-brand"
        ><span class="brand-mark"><Bot :size="23" /></span
        ><span class="brand-word"
          >AgentCore<span class="brand-dot">.</span></span
        ></router-link
      >
      <div class="login-story-content">
        <span class="story-pill"><span></span>YOUR IDEAS, IN MOTION</span>
        <h1>连接智能，<br />让想法<span>成为行动。</span></h1>
        <p>
          一个空间，连接你的 Agent、模型与灵感。<br />把复杂留给智能，把专注还给自己。
        </p>
        <div class="login-orbit">
          <div class="orbit orbit-one"></div>
          <div class="orbit orbit-two"></div>
          <span class="orbit-node node-code"><Workflow :size="23" /></span
          ><span class="orbit-node node-data"><Layers :size="24" /></span
          ><span class="orbit-node node-spark"><Sparkles :size="20" /></span>
          <div class="orbit-core"><Bot :size="48" :stroke-width="1.2" /></div>
          <div class="orbit-caption">
            <span class="small-dot"></span> A LITTLE MORE POSSIBLE.
          </div>
        </div>
      </div>
      <footer>
        AgentCore Workspace <span>Designed for focused work.</span>
      </footer>
    </section>
    <section class="login-form-panel">
      <div class="login-form-wrap">
        <div class="login-intro">
          <span class="eyebrow">WELCOME BACK</span>
          <h2>欢迎回到工作空间</h2>
          <p>登录 AgentCore，继续你的探索。</p>
        </div>
        <div v-if="dataMode === 'demo'" class="login-demo-notice">
          <Sparkles :size="16" /><span
            >当前为前端演示，不会发送或保存密码。</span
          >
        </div>
        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          @submit.prevent="submit"
          size="large"
          ><el-form-item label="邮箱地址" prop="email"
            ><el-input
              v-model="form.email"
              placeholder="your@email.com"
              autocomplete="username"
              ><template #prefix
                ><Mail :size="17" /></template></el-input></el-form-item
          ><el-form-item label="密码" prop="password"
            ><el-input
              v-model="form.password"
              :type="reveal ? 'text' : 'password'"
              placeholder="请输入你的密码"
              autocomplete="current-password"
              ><template #prefix><LockKeyhole :size="17" /></template
              ><template #suffix
                ><button
                  type="button"
                  class="icon-button"
                  :aria-label="reveal ? '隐藏密码' : '显示密码'"
                  @click="reveal = !reveal"
                >
                  <EyeOff v-if="reveal" :size="17" /><Eye
                    v-else
                    :size="17"
                  /></button></template></el-input
          ></el-form-item>
          <div class="login-options">
            <el-checkbox v-model="remember">记住邮箱</el-checkbox
            ><button type="button" class="text-button" @click="forgot">
              忘记密码？
            </button>
          </div>
          <el-button
            type="primary"
            size="large"
            class="login-submit"
            native-type="submit"
            :loading="loading"
            >{{ dataMode === "demo" ? "登录演示空间" : "登录工作空间"
            }}<ArrowRight :size="17" /></el-button
        ></el-form>
        <div class="login-or-divider"><span></span> 或 <span></span></div>
        <button class="demo-entry" :disabled="loading" @click="demo">
          免登录体验演示空间 <ArrowUpRight :size="16" />
        </button>
        <p class="login-admin">
          还没有账号？<button class="text-button" @click="forgot">
            联系工作空间管理员
          </button>
        </p>
        <div class="login-trust">
          <ShieldCheck :size="15" /><span>专注你的工作，尊重你的数据</span>
        </div>
      </div>
      <div class="login-copyright">
        © {{ new Date().getFullYear() }} AgentCore · 让每个想法，多一种可能
      </div>
    </section>
  </div>
</template>
