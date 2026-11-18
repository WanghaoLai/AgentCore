<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  UserRound,
  ShieldCheck,
  Settings,
  Mail,
  Globe,
  Database,
  KeyRound,
  Check,
  Trash2,
  Info,
} from "lucide-vue-next";
import PageHeading from "@/components/PageHeading.vue";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import { apiBase } from "@/api/http";
const auth = useAuthStore(),
  store = useWorkspaceStore(),
  tab = ref("profile"),
  name = ref(auth.user?.displayName || ""),
  saving = ref(false);
watch(
  () => auth.user?.displayName,
  (value) => (name.value = value || ""),
);
const roleName = computed(
  () =>
    ({ owner: "所有者", admin: "管理员", member: "成员", viewer: "只读成员" })[
      auth.user?.role || "member"
    ],
);
async function save() {
  if (!name.value.trim() || name.value.trim().length > 100)
    return ElMessage.warning("显示名称需为 1–100 个字符。");
  saving.value = true;
  try {
    await auth.updateName(name.value.trim());
    ElMessage.success("个人信息已更新");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}
async function clear() {
  try {
    await ElMessageBox.confirm(
      "将清除当前浏览器的演示会话与配置，并恢复初始示例。不会影响后端数据。",
      "重置演示空间",
      {
        type: "warning",
        confirmButtonText: "重置演示数据",
        cancelButtonText: "取消",
      },
    );
    await store.clearDemo();
    ElMessage.success("演示空间已重置");
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  }
}
</script>
<template>
  <div class="standard-page profile-page">
    <PageHeading
      eyebrow="MAKE YOURSELF AT HOME"
      title="个人中心"
      description="管理你的个人信息与工作空间偏好。"
    />
    <div class="profile-layout">
      <section class="surface profile-sidebar">
        <div class="profile-identity">
          <span class="profile-avatar">{{
            auth.user?.displayName?.slice(0, 1)
          }}</span>
          <h2>{{ auth.user?.displayName }}</h2>
          <p>{{ auth.user?.email }}</p>
          <span class="role-badge"
            ><ShieldCheck :size="13" />{{ roleName }}</span
          >
        </div>
        <div class="profile-tabs">
          <button
            :class="{ active: tab === 'profile' }"
            @click="tab = 'profile'"
          >
            <UserRound :size="17" />个人信息</button
          ><button
            :class="{ active: tab === 'workspace' }"
            @click="tab = 'workspace'"
          >
            <Settings :size="17" />工作空间</button
          ><button
            :class="{ active: tab === 'connection' }"
            @click="tab = 'connection'"
          >
            <Globe :size="17" />服务连接
          </button>
        </div>
      </section>
      <div class="profile-main">
        <section v-if="tab === 'profile'" class="surface profile-section">
          <div class="section-heading">
            <div>
              <h2>个人信息</h2>
              <p>让你的工作空间更有自己的样子</p>
            </div>
            <UserRound :size="20" />
          </div>
          <el-form label-position="top" @submit.prevent="save"
            ><el-form-item label="显示名称"
              ><el-input
                v-model="name"
                maxlength="100"
                placeholder="大家该如何称呼你" /></el-form-item
            ><el-form-item label="邮箱地址"
              ><el-input :model-value="auth.user?.email" disabled
                ><template #prefix><Mail :size="16" /></template></el-input
              ><span class="field-hint"
                >登录邮箱由管理员管理。</span
              ></el-form-item
            >
            <div class="form-two-cols">
              <el-form-item label="所属工作空间"
                ><el-input
                  :model-value="auth.user?.tenantName"
                  disabled /></el-form-item
              ><el-form-item label="当前角色"
                ><el-input :model-value="roleName" disabled
              /></el-form-item>
            </div>
            <div class="profile-form-footer">
              <span>{{
                auth.mode === "demo"
                  ? "演示资料仅用于当前体验。"
                  : "信息将保存到后端服务。"
              }}</span><el-button
                type="primary"
                native-type="submit"
                :loading="saving"
                ><Check :size="16" />保存修改</el-button
              >
            </div></el-form
          >
        </section>
        <section
          v-else-if="tab === 'workspace'"
          class="surface profile-section"
        >
          <div class="section-heading">
            <div>
              <h2>工作空间偏好</h2>
              <p>为专注的工作，留出恰当的空间</p>
            </div>
            <Settings :size="20" />
          </div>
          <div class="setting-row">
            <div>
              <strong>显示语言</strong>
              <p>当前界面使用简体中文</p>
            </div>
            <span class="subtle-tag">简体中文</span>
          </div>
          <div class="setting-row">
            <div>
              <strong>界面主题</strong>
              <p>明亮、清晰的工作环境</p>
            </div>
            <span class="subtle-tag">浅色</span>
          </div>
          <template v-if="auth.mode === 'demo'"
            ><div class="setting-row">
              <div>
                <strong>在浏览器保留演示数据</strong>
                <p>开启后会将会话和配置保存到此浏览器，请勿输入敏感内容。</p>
              </div>
              <el-switch
                v-model="store.saveLocally"
                aria-label="在浏览器保留演示数据"
              />
            </div>
            <div class="setting-row">
              <div>
                <strong>重置演示空间</strong>
                <p>清除本地修改，恢复初始演示内容。</p>
              </div>
              <el-button type="danger" plain @click="clear"
                ><Trash2 :size="14" />重置</el-button
              >
            </div></template
          >
          <div v-else class="setting-row">
            <div>
              <strong>会话数据</strong>
              <p>由后端平台管理，不保存在浏览器本地存储。</p>
            </div>
            <Database :size="20" />
          </div>
        </section>
        <section v-else class="surface profile-section">
          <div class="section-heading">
            <div>
              <h2>服务连接</h2>
              <p>了解当前使用的数据与对话服务</p>
            </div>
            <Globe :size="20" />
          </div>
          <div class="connection-mode-card">
            <span class="stat-icon purple"><Database :size="22" /></span>
            <div>
              <h3>
                {{ auth.mode === "demo" ? "本地演示模式" : "后端接口模式" }}
              </h3>
              <p>
                {{
                  auth.mode === "demo"
                    ? "使用模拟回复和浏览器内的数据，不会调用真实模型。"
                    : "使用后端提供的身份、配置与流式对话接口。"
                }}
              </p>
            </div>
            <span class="subtle-tag">{{
              auth.mode === "demo" ? "DEMO" : "API"
            }}</span>
          </div>
          <div class="setting-row">
            <div>
              <strong>接口地址</strong>
              <p>由前端构建配置提供</p>
            </div>
            <code>{{ apiBase }}</code>
          </div>
          <div class="setting-row">
            <div>
              <strong>对话传输</strong>
              <p>
                {{
                  auth.mode === "demo"
                    ? "模拟逐步输出与工具状态"
                    : "POST SSE · Fetch API"
                }}
              </p>
            </div>
            <span class="tiny-status"
              ><span></span>{{ auth.mode === "demo" ? "演示" : "SSE" }}</span
            >
          </div>
          <div class="setting-row">
            <div>
              <strong>凭据管理</strong>
              <p>模型密钥由服务端管理；访问令牌仅在页面内存中使用。</p>
            </div>
            <KeyRound :size="20" />
          </div>
          <div class="profile-info-note">
            <Info :size="17" />
            <p>
              真实登录、配置和会话接口由后端接入后启用。演示空间中的角色与设置不代表服务端授权。
            </p>
          </div>
        </section>
        <div class="profile-privacy">
          <ShieldCheck :size="18" />
          <p>
            <strong>明确的数据边界</strong
            ><br />平台管理可见消息与业务配置，模型上下文和内部状态由 nanobot
            原生存储维护。
          </p>
        </div>
      </div>
    </div>
  </div>
</template>
