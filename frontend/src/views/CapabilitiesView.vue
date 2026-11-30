<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import CapabilityManagement from "@/components/CapabilityManagement.vue";
import PageHeading from "@/components/PageHeading.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { capabilityApi } from "@/api/capabilities";
import type {
  HarnessConfig,
  MCPSelection,
  SkillSelection,
} from "@/api/capabilities";

const workspace = useWorkspaceStore(),
  auth = useAuthStore();
const agentId = ref(""),
  panel = ref("agent"),
  loading = ref(false),
  saving = ref(false),
  error = ref("");
const config = ref<HarnessConfig>(),
  mcp = ref<MCPSelection>(),
  skills = ref<SkillSelection>();
const serverIds = ref<string[]>([]),
  names = ref<string[]>([]),
  revision = ref(0);
const hasDisabledSelection = computed(
  () =>
    mcp.value?.servers.some(
      (server) => !server.enabled && serverIds.value.includes(server.id),
    ) ||
    skills.value?.skills.some(
      (skill) => !skill.enabled && names.value.includes(skill.name),
    ),
);
const reasons: Record<string, string> = {
  disabled: "已停用",
  requirements_missing: "服务依赖未就绪",
  mcp_unavailable: "需要选择同时提供检索和文档读取的知识服务",
};
let generation = 0;
let agentNeedsRefresh = false;

async function load() {
  const current = ++generation;
  error.value = "";
  if (auth.mode !== "api" || !agentId.value) {
    loading.value = false;
    return;
  }
  loading.value = true;
  try {
    const [policy, services, selection] = await Promise.all([
      capabilityApi.config(),
      capabilityApi.mcp(agentId.value),
      capabilityApi.skills(agentId.value),
    ]);
    if (current !== generation) return;
    if (services.revision !== selection.revision)
      throw new Error("配置读取期间已更新，请刷新后核对。");
    config.value = policy;
    mcp.value = services;
    skills.value = selection;
    serverIds.value = [...services.server_ids];
    names.value = [...selection.names];
    revision.value = services.revision;
    agentNeedsRefresh = false;
  } catch (e) {
    if (current === generation)
      error.value = e instanceof Error ? e.message : "能力配置加载失败。";
  } finally {
    if (current === generation) loading.value = false;
  }
}

async function saveSelection() {
  if (
    saving.value ||
    loading.value ||
    error.value ||
    hasDisabledSelection.value ||
    !mcp.value?.can_manage ||
    !skills.value?.can_manage
  )
    return;
  saving.value = true;
  try {
    await capabilityApi.select(
      agentId.value,
      revision.value,
      serverIds.value,
      names.value,
    );
    await load();
    ElMessage.success("配置已保存，下次运行生效。");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "配置未保存，请刷新后核对。";
  } finally {
    saving.value = false;
  }
}
function workspaceChanged() {
  agentNeedsRefresh = true;
  if (panel.value === "agent") void load();
}
watch(panel, (active) => {
  if (active === "agent" && agentNeedsRefresh) void load();
});
watch(agentId, () => {
  mcp.value = undefined;
  skills.value = undefined;
  void load();
});
watch(
  () => workspace.agents.map((a) => a.id),
  (ids) => {
    if (!ids.includes(agentId.value)) agentId.value = ids[0] || "";
  },
  { immediate: true },
);
onMounted(() => {
  void workspace.initialize();
});
onBeforeUnmount(() => {
  ++generation;
});
</script>
<template>
  <div class="standard-page capabilities-page">
    <PageHeading
      title="能力与技能"
      description="为 Agent 分配知识服务和业务技能，配置从下次运行生效。"
    >
      <el-button
        v-if="panel === 'agent' && auth.mode === 'api'"
        :loading="loading"
        :disabled="saving || !agentId"
        @click="load"
        >刷新配置</el-button
      >
    </PageHeading>
    <el-alert
      v-if="auth.mode !== 'api'"
      title="演示空间不连接实际服务，请登录后管理能力配置。"
      type="info"
      :closable="false"
    />
    <el-tabs v-else v-model="panel">
      <el-tab-pane label="Agent 配置" name="agent">
        <el-alert v-if="error" :title="error" type="error" :closable="false" />
        <label class="agent-picker"
          >选择 Agent
          <select
            v-model="agentId"
            aria-label="能力配置 Agent"
            :disabled="saving || loading"
          >
            <option
              v-for="agent in workspace.agents"
              :key="agent.id"
              :value="agent.id"
            >
              {{ agent.name }}
            </option>
          </select>
        </label>
        <el-alert
          v-if="!workspace.agents.length && !workspace.loading"
          title="请先创建一个 Agent。"
          type="info"
          :closable="false"
        />
        <div v-if="config" class="capability-state" role="status">
          <strong>{{
            config.enabled
              ? "安全准入生效，执行优化已启用"
              : "安全准入生效，执行优化已关闭"
          }}</strong>
          <p>
            每次运行：最多 {{ config.limits.max_model_attempts }} 次模型尝试、{{
              config.limits.max_tool_calls
            }}
            次工具调用、{{ config.limits.execution_timeout_s }}
            秒。子任务暂未开放。
          </p>
        </div>
        <div v-if="mcp && skills" class="capability-grid" :aria-busy="loading">
          <section class="capability-card">
            <h2>知识与 MCP 服务</h2>
            <p>已登记表示配置存在，实际连接状态以本次运行结果为准。</p>
            <p v-if="!mcp.servers.length">暂无已登记服务，请联系管理员。</p>
            <label
              v-for="server in mcp.servers"
              :key="server.id"
              class="capability-option"
            >
              <input
                v-model="serverIds"
                type="checkbox"
                :value="server.id"
                :disabled="
                  !mcp.can_manage ||
                  saving ||
                  loading ||
                  error !== '' ||
                  (!server.enabled && !serverIds.includes(server.id))
                "
                :aria-label="'选择服务 ' + server.name"
              />
              <span
                ><strong>{{ server.name }}</strong
                ><small>{{
                  server.enabled ? "可选择" : "已停用，后续运行不可用"
                }}</small></span
              >
            </label>
          </section>
          <section class="capability-card">
            <h2>可信业务技能</h2>
            <p>技能提供处理流程，工具权限仍由执行治理决定。</p>
            <p v-if="!skills.skills.length">暂无已发布技能，请联系管理员。</p>
            <label
              v-for="skill in skills.skills"
              :key="skill.name"
              class="capability-option"
            >
              <input
                v-model="names"
                type="checkbox"
                :value="skill.name"
                :disabled="
                  !skills.can_manage ||
                  saving ||
                  loading ||
                  error !== '' ||
                  (!skill.enabled && !names.includes(skill.name))
                "
                :aria-label="'选择技能 ' + skill.name"
              />
              <span
                ><strong>{{ skill.name }}</strong
                ><small>{{ skill.description }}</small
                ><small
                  >{{
                    skill.available
                      ? "可用"
                      : reasons[skill.reason || ""] || "暂不可用"
                  }}
                  · {{ skill.invocation }} · 版本
                  {{ skill.sha256.slice(0, 12) }}</small
                ></span
              >
            </label>
          </section>
        </div>
        <div v-if="mcp && skills" class="capability-actions">
          <p v-if="!mcp.can_manage">当前 Agent 为只读配置。</p>
          <p v-else-if="hasDisabledSelection">
            请先取消勾选已停用的项目，再保存配置。
          </p>
          <el-button
            type="primary"
            :loading="saving"
            :disabled="
              !mcp.can_manage ||
              !skills.can_manage ||
              hasDisabledSelection ||
              loading ||
              error !== ''
            "
            @click="saveSelection"
            >保存 Agent 能力</el-button
          >
        </div>
      </el-tab-pane>
      <el-tab-pane
        v-if="auth.canManage"
        label="工作空间管理"
        name="workspace"
        :disabled="saving"
        lazy
      >
        <CapabilityManagement
          :active="panel === 'workspace'"
          @changed="workspaceChanged"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>
<style scoped>
.agent-picker {
  display: flex;
  gap: 16px;
  align-items: center;
  margin: 20px 0;
}
.agent-picker select {
  padding: 9px 12px;
  border: 1px solid #d8dfe1;
  border-radius: 8px;
  background: white;
  min-width: 220px;
  font: inherit;
}
.capability-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}
.capability-card,
.capability-state {
  border: 1px solid #e0e6e7;
  background: white;
  padding: 20px;
  border-radius: 12px;
  margin-bottom: 20px;
}
.capability-card h2 {
  margin: 0 0 10px;
  font-size: 17px;
}
.capability-card p,
.capability-state p {
  color: #69777b;
  font-size: 13px;
  line-height: 1.7;
}
.capability-option {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 0;
  border-bottom: 1px solid #edf0f1;
}
.capability-option input {
  margin-top: 4px;
  accent-color: #087c71;
}
.capability-option small {
  display: block;
  color: #6b777b;
  margin-top: 5px;
  line-height: 1.6;
}
.capability-actions {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 20px;
  margin-bottom: 24px;
}
@media (max-width: 760px) {
  .capability-grid {
    grid-template-columns: 1fr;
  }
  .agent-picker {
    flex-wrap: wrap;
  }
}
</style>
