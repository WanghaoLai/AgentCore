<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Plus, RefreshCw } from "lucide-vue-next";
import {
  capabilityApi,
  type MCPRegistration,
  type MCPServer,
  type SkillCatalog,
} from "@/api/capabilities";
import { HttpError } from "@/api/http";
import CustomSkillEditor from "@/components/CustomSkillEditor.vue";

const emit = defineEmits<{ changed: [] }>();
const props = defineProps<{ active: boolean }>();
const servers = ref<MCPServer[]>([]);
const catalog = ref<SkillCatalog>();
const loading = ref(false);
const saving = ref(false);
const loadError = ref("");
const actionError = ref("");
const formError = ref("");
const dialog = ref(false);
const skillEditor = ref<{ name?: string; revision: number }>();
const busy = computed(() => loading.value || saving.value);
const canManage = computed(
  () => !busy.value && !!catalog.value && !loadError.value,
);
const releases = computed(
  () =>
    new Map(catalog.value?.releases.map((release) => [release.name, release])),
);
const form = reactive({
  name: "",
  transport: "knowledge" as MCPServer["transport"],
  url: "",
  authorizationRef: "",
  tools: "",
  resources: "",
  prompts: "",
});

async function load() {
  loading.value = true;
  loadError.value = "";
  try {
    const [services, skills] = await Promise.all([
      capabilityApi.servers(),
      capabilityApi.catalog(),
    ]);
    if (services.revision !== skills.revision) {
      throw new Error("工作空间配置已更新，请刷新列表。");
    }
    servers.value = services.servers;
    catalog.value = skills;
  } catch (error) {
    loadError.value =
      error instanceof Error ? error.message : "工作空间配置加载失败。";
  } finally {
    loading.value = false;
  }
}

function refresh() {
  actionError.value = "";
  return load();
}

async function mutate(
  invoke: (revision: number) => Promise<unknown>,
  success: string,
) {
  if (!canManage.value || !catalog.value) return false;
  saving.value = true;
  actionError.value = "";
  try {
    await invoke(catalog.value.revision);
    emit("changed");
    await load();
    ElMessage.success(success);
    return true;
  } catch (error) {
    if (
      error instanceof HttpError &&
      error.status === 409 &&
      error.code !== "skill_conflict"
    ) {
      emit("changed");
      await load();
      actionError.value = "工作空间配置已更新，请核对最新配置后重试。";
    } else if (
      error instanceof HttpError &&
      error.status === 422 &&
      !error.code
    ) {
      actionError.value = "配置未通过校验，请检查输入内容和数量限制。";
    } else {
      actionError.value =
        error instanceof Error ? error.message : "操作失败，请重试。";
    }
    return false;
  } finally {
    saving.value = false;
  }
}

function openSkillEditor(name?: string) {
  if (!canManage.value || !catalog.value) return;
  actionError.value = "";
  skillEditor.value = { name, revision: catalog.value.revision };
}

async function skillSaved(published: boolean) {
  skillEditor.value = undefined;
  emit("changed");
  await load();
  ElMessage.success(published ? "技能已发布。" : "草稿已保存。");
}

function openRegistration() {
  Object.assign(form, {
    name: "业务知识服务",
    transport: "knowledge",
    url: "",
    authorizationRef: "",
    tools: "",
    resources: "",
    prompts: "",
  });
  actionError.value = "";
  formError.value = "";
  dialog.value = true;
}

function lines(value: string) {
  return [
    ...new Set(
      value
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean),
    ),
  ];
}

async function register() {
  formError.value = "";
  actionError.value = "";
  const name = form.name.trim();
  if (!name) {
    formError.value = "请输入服务名称。";
    return;
  }
  let service: MCPRegistration = {
    name,
    transport: "knowledge",
    tools: ["search", "get_document"],
    resources: ["knowledge://catalog"],
    prompts: ["research"],
  };
  if (form.transport === "https") {
    const url = form.url.trim();
    const authorizationRef = form.authorizationRef.trim();
    const tools = lines(form.tools),
      resources = lines(form.resources),
      prompts = lines(form.prompts);
    if (
      !url.startsWith("https://") ||
      !(tools.length || resources.length || prompts.length)
    ) {
      formError.value = "请提供 HTTPS 服务地址，并填写至少一项已授权能力。";
      return;
    }
    if (
      authorizationRef &&
      !/^env:AGENTCORE_MCP_[0-9A-F]{32}_[A-Z0-9_]{1,32}_(TOKEN|KEY|SECRET)$/.test(
        authorizationRef,
      )
    ) {
      formError.value = "请填写服务端为该工作空间配置的凭据环境变量引用。";
      return;
    }
    service = {
      name,
      transport: "https",
      url,
      authorization_ref: authorizationRef || undefined,
      tools,
      resources,
      prompts,
    };
  }
  if (
    await mutate(
      (revision) => capabilityApi.register(revision, service),
      "MCP 服务已登记。",
    )
  )
    dialog.value = false;
}

async function changeServer(server: MCPServer, action: "toggle" | "delete") {
  if (!canManage.value) return;
  const revision = catalog.value?.revision;
  const deleting = action === "delete";
  if (deleting || server.enabled) {
    const title = deleting ? "删除 MCP 服务" : "停用 MCP 服务";
    const effect = deleting
      ? "这会解除所有 Agent 对该服务的绑定，并保留知识文档。"
      : "仍然绑定该服务的 Agent 后续运行可能失败。可以先在 Agent 配置中解除绑定。";
    try {
      await ElMessageBox.confirm(
        `「${server.name}」(${server.id})。${effect}`,
        title,
        {
          type: "warning",
          customStyle: {
            width: "min(480px, calc(100vw - 32px))",
            overflowWrap: "anywhere",
          },
          confirmButtonType: deleting ? "danger" : "warning",
          confirmButtonText: deleting ? "删除服务" : "停用服务",
          cancelButtonText: "取消",
        },
      );
    } catch {
      return;
    }
  }
  if (catalog.value?.revision !== revision) return;
  if (deleting) {
    await mutate(
      (version) => capabilityApi.remove(server.id, version),
      "MCP 服务已删除。",
    );
  } else {
    await mutate(
      (version) => capabilityApi.enable(server.id, version, !server.enabled),
      server.enabled ? "MCP 服务已停用。" : "MCP 服务已启用。",
    );
  }
}

watch(
  () => props.active,
  (active) => {
    if (active && !busy.value) void refresh();
  },
  { immediate: true },
);
</script>

<template>
  <section class="workspace-capabilities" :aria-busy="busy">
    <div class="workspace-toolbar">
      <p>登记服务和发布技能后，可在「Agent 配置」中分配给各个 Agent。</p>
      <el-button
        :icon="RefreshCw"
        :loading="loading"
        :disabled="saving"
        @click="refresh"
        >刷新目录</el-button
      >
    </div>
    <el-alert
      v-if="loadError || (actionError && !dialog)"
      :title="loadError || actionError"
      type="error"
      :closable="false"
    />
    <div class="directory-card">
      <header class="directory-heading">
        <h2>知识与 MCP 服务</h2>
        <el-button
          type="primary"
          :icon="Plus"
          :disabled="!canManage"
          @click="openRegistration"
          >登记知识服务</el-button
        >
      </header>
      <p v-if="!servers.length" class="directory-note">
        {{
          loading
            ? "正在加载服务…"
            : catalog
              ? "暂无已登记服务。"
              : "服务目录暂不可用。"
        }}
      </p>
      <ul v-else class="directory-list">
        <li v-for="server in servers" :key="server.id" class="directory-row">
          <div class="directory-item">
            <div class="directory-title">
              <strong>{{ server.name }}</strong>
              <el-tag
                size="small"
                effect="light"
                :type="server.enabled ? 'success' : 'info'"
                >{{ server.enabled ? "已启用" : "已停用" }}</el-tag
              >
            </div>
            <p>
              {{
                server.transport === "knowledge" ? "内置只读知识" : "HTTPS MCP"
              }}
              · {{ server.tools.length }} 项工具 ·
              {{ server.resources.length }} 项资源 ·
              {{ server.prompts.length }} 项提示
            </p>
            <code>{{ server.id }}</code>
          </div>
          <div class="directory-actions">
            <el-button
              size="small"
              :disabled="!canManage"
              :aria-label="
                (server.enabled ? '停用服务 ' : '启用服务 ') + server.name
              "
              @click="changeServer(server, 'toggle')"
              >{{ server.enabled ? "停用" : "启用" }}</el-button
            >
            <el-button
              size="small"
              type="danger"
              plain
              :disabled="!canManage"
              :aria-label="'删除服务 ' + server.name"
              @click="changeServer(server, 'delete')"
              >删除</el-button
            >
          </div>
        </li>
      </ul>
    </div>
    <div class="directory-card">
      <header class="directory-heading">
        <h2>可信业务技能</h2>
        <el-button
          type="primary"
          :icon="Plus"
          :disabled="!canManage"
          @click="openSkillEditor()"
          >新建技能</el-button
        >
      </header>
      <p v-if="!catalog?.catalog.length" class="directory-note">
        {{
          loading
            ? "正在加载技能…"
            : catalog
              ? "暂无可管理的技能。"
              : "技能目录暂不可用。"
        }}
      </p>
      <ul v-else class="directory-list">
        <li
          v-for="skill in catalog.catalog"
          :key="skill.name"
          class="directory-row"
        >
          <div class="directory-item">
            <div class="directory-title">
              <strong>{{ skill.name }}</strong>
              <span class="skill-origin">{{
                skill.source === "workspace" ? "自定义" : "仓库内置"
              }}</span>
              <el-tag
                size="small"
                effect="light"
                :type="releases.get(skill.name)?.enabled ? 'success' : 'info'"
              >
                {{
                  releases.get(skill.name)?.enabled
                    ? "已发布"
                    : releases.has(skill.name)
                      ? "已停用"
                      : skill.source === "workspace"
                        ? "草稿"
                        : "未发布"
                }}
              </el-tag>
            </div>
            <p v-if="skill.description">{{ skill.description }}</p>
            <p>
              {{ skill.source === "workspace" ? "草稿版本" : "仓库版本" }}
              <code>{{ skill.sha256.slice(0, 12) }}</code>
              <template v-if="releases.has(skill.name)">
                · 发布版本
                <code>{{
                  releases.get(skill.name)?.sha256.slice(0, 12)
                }}</code></template
              >
              <template
                v-if="
                  skill.source === 'workspace' &&
                  releases.has(skill.name) &&
                  releases.get(skill.name)?.sha256 !== skill.sha256
                "
              >
                · 有未发布修改</template
              >
            </p>
          </div>
          <div class="directory-actions">
            <el-button
              v-if="skill.source === 'workspace'"
              size="small"
              :disabled="!canManage"
              :aria-label="'编辑技能 ' + skill.name"
              @click="openSkillEditor(skill.name)"
              >编辑</el-button
            >
            <el-button
              v-else
              size="small"
              type="primary"
              plain
              :disabled="!canManage"
              :aria-label="'发布技能 ' + skill.name"
              @click="
                mutate(
                  (revision) => capabilityApi.publish(skill.name, revision),
                  '技能已发布。',
                )
              "
            >
              {{ releases.get(skill.name)?.enabled ? "重新发布" : "发布技能" }}
            </el-button>
            <el-button
              v-if="releases.get(skill.name)?.enabled"
              size="small"
              :disabled="!canManage"
              :aria-label="'停用技能 ' + skill.name"
              @click="
                mutate(
                  (revision) =>
                    capabilityApi.publish(skill.name, revision, false),
                  '技能已停用。',
                )
              "
              >停用</el-button
            >
          </div>
        </li>
      </ul>
    </div>
    <CustomSkillEditor
      v-if="skillEditor"
      :name="skillEditor.name"
      :revision="skillEditor.revision"
      @close="skillEditor = undefined"
      @saved="skillSaved"
    />
    <el-dialog
      v-model="dialog"
      title="登记 MCP 服务"
      width="min(540px, calc(100vw - 32px))"
      :close-on-click-modal="!saving"
      :close-on-press-escape="!saving"
      :show-close="!saving"
    >
      <form
        id="mcp-registration"
        class="registration-form"
        @submit.prevent="register"
      >
        <label
          >服务名称<input
            v-model="form.name"
            required
            maxlength="80"
            :disabled="saving"
        /></label>
        <label
          >服务类型<select v-model="form.transport" :disabled="saving">
            <option value="knowledge">内置只读知识</option>
            <option value="https">HTTPS MCP</option>
          </select></label
        >
        <p v-if="form.transport === 'knowledge'">
          内置服务默认读取公开演示文档，正式知识目录由部署管理员发布。
        </p>
        <template v-else>
          <label
            >HTTPS 服务地址<input
              v-model="form.url"
              type="url"
              required
              maxlength="2048"
              placeholder="https://mcp.example.com/mcp"
              :disabled="saving"
          /></label>
          <label
            >凭据环境变量引用（可选）<input
              v-model="form.authorizationRef"
              maxlength="160"
              placeholder="env:AGENTCORE_MCP_…_TOKEN"
              autocomplete="off"
              :disabled="saving"
          /></label>
          <p>按行填写至少一项能力，使用服务端公布的原始名称或资源 URI。</p>
          <div class="registration-grants">
            <label
              >只读工具<textarea
                v-model="form.tools"
                rows="2"
                :disabled="saving"
              />
            </label>
            <label
              >资源 URI<textarea
                v-model="form.resources"
                rows="2"
                :disabled="saving"
              />
            </label>
            <label
              >提示名称<textarea
                v-model="form.prompts"
                rows="2"
                :disabled="saving"
              />
            </label>
          </div>
        </template>
        <el-alert
          v-if="formError || actionError || loadError"
          :title="formError || actionError || loadError"
          type="error"
          :closable="false"
        />
      </form>
      <template #footer>
        <el-button :disabled="saving" @click="dialog = false">取消</el-button>
        <el-button
          type="primary"
          native-type="submit"
          form="mcp-registration"
          :loading="saving"
          :disabled="!canManage"
          >登记服务</el-button
        >
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.workspace-capabilities {
  display: grid;
  gap: 16px;
  padding: 4px 0 24px;
}
.workspace-toolbar,
.directory-heading,
.directory-row,
.directory-title,
.directory-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.workspace-toolbar,
.directory-heading,
.directory-row {
  justify-content: space-between;
  flex-wrap: wrap;
}
.workspace-toolbar p,
.directory-item p,
.directory-note,
.registration-form p {
  margin: 0;
  color: #59647b;
  font-size: 13px;
  line-height: 1.6;
}
.directory-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  background: white;
  padding: 20px;
}
.directory-heading h2 {
  margin: 0;
  font-size: 17px;
}
.directory-list {
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
}
.directory-row {
  padding: 14px 0;
  border-top: 1px solid var(--line);
}
.directory-row:last-child {
  padding-bottom: 0;
}
.directory-item {
  min-width: 0;
}
.directory-title {
  flex-wrap: wrap;
}
.directory-item p {
  margin-top: 5px;
}
.directory-item code {
  color: #59647b;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.directory-actions {
  gap: 8px;
}
.directory-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
.directory-note {
  padding-top: 14px;
}
.skill-origin {
  color: #59647b;
  font-size: 12px;
}
.registration-form {
  display: grid;
  gap: 12px;
}
.registration-form label {
  display: grid;
  gap: 5px;
  min-width: 0;
}
.registration-form input,
.registration-form select,
.registration-form textarea {
  width: 100%;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid #d8dfe1;
  border-radius: 8px;
  color: var(--text);
  background: white;
}
.registration-grants {
  display: grid;
  gap: 10px;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
}
</style>
