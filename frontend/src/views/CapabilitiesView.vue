<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import PageHeading from "@/components/PageHeading.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { capabilityApi } from "@/api/capabilities";
import type {
  HarnessConfig,
  MCPSelection,
  SkillSelection,
  MCPServer,
  SkillCatalog,
} from "@/api/capabilities";

const workspace = useWorkspaceStore(),
  auth = useAuthStore();
const agentId = ref(""),
  loading = ref(false),
  saving = ref(false),
  error = ref("");
const config = ref<HarnessConfig>(),
  mcp = ref<MCPSelection>(),
  skills = ref<SkillSelection>();
const servers = ref<MCPServer[]>([]),
  catalog = ref<SkillCatalog>();
const serverIds = ref<string[]>([]),
  names = ref<string[]>([]),
  revision = ref(0);
const reasons: Record<string, string> = {
  disabled: "已停用",
  requirements_missing: "服务依赖未就绪",
  mcp_unavailable: "需要选择同时提供检索和文档读取的知识服务",
};
let generation = 0;

async function load() {
  const current = ++generation;
  if (auth.mode !== "api" || !agentId.value) return;
  loading.value = true;
  error.value = "";
  try {
    const [policy, services, selection, adminServers, adminSkills] =
      await Promise.all([
        capabilityApi.config(),
        capabilityApi.mcp(agentId.value),
        capabilityApi.skills(agentId.value),
        auth.canManage ? capabilityApi.servers() : Promise.resolve(undefined),
        auth.canManage ? capabilityApi.catalog() : Promise.resolve(undefined),
      ]);
    if (current !== generation) return;
    const revisions = [
      services.revision,
      selection.revision,
      adminServers?.revision,
      adminSkills?.revision,
    ].filter((v) => v !== undefined);
    if (new Set(revisions).size !== 1)
      throw new Error("配置读取期间已更新，请刷新后核对。");
    config.value = policy;
    mcp.value = services;
    skills.value = selection;
    servers.value = adminServers?.servers || [];
    catalog.value = adminSkills;
    serverIds.value = [...services.server_ids];
    names.value = [...selection.names];
    revision.value = services.revision;
  } catch (e) {
    if (current === generation)
      error.value = e instanceof Error ? e.message : "能力配置加载失败。";
  } finally {
    if (current === generation) loading.value = false;
  }
}

async function mutate(invoke: () => Promise<unknown>) {
  if (saving.value || loading.value || error.value) return;
  saving.value = true;
  try {
    await invoke();
    await load();
    ElMessage.success("配置已保存，下次运行生效。");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "配置未保存，请刷新后核对。";
  } finally {
    saving.value = false;
  }
}
function saveSelection() {
  if (!mcp.value?.can_manage || !skills.value?.can_manage) return;
  return mutate(() =>
    capabilityApi.select(
      agentId.value,
      revision.value,
      serverIds.value,
      names.value,
    ),
  );
}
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
      eyebrow="AGENT CAPABILITIES"
      title="能力与技能"
      description="为 Agent 选择已授权服务与可信技能，变更从下次运行生效。"
    >
      <el-button
        :loading="loading"
        :disabled="saving || !agentId || auth.mode !== 'api'"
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
    <template v-else>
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
            ? "执行治理已启用"
            : "执行治理未启用，所选服务与技能暂不装配"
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
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!mcp.can_manage || loading || error !== ''"
          @click="saveSelection"
          >保存 Agent 能力</el-button
        >
      </div>
      <section
        v-if="auth.canManage && mcp && skills"
        class="capability-card admin-capabilities"
      >
        <h2>管理员发布</h2>
        <p>
          知识服务默认使用公开演示文档；企业数据须由部署管理员明确发布。此页面不接收密钥、任意脚本或技能上传。
        </p>
        <el-button
          :disabled="saving || loading || error !== ''"
          @click="mutate(() => capabilityApi.registerKnowledge(revision))"
          >登记知识服务</el-button
        >
        <ul>
          <li v-for="server in servers" :key="server.id">
            <span
              >{{ server.name }} ·
              {{ server.transport === "knowledge" ? "只读知识" : "HTTPS MCP" }}
              · {{ server.enabled ? "已启用" : "已停用" }}</span
            ><el-button
              size="small"
              :disabled="saving || loading || error !== ''"
              :aria-label="
                (server.enabled ? '停用服务 ' : '启用服务 ') + server.name
              "
              @click="
                mutate(() =>
                  capabilityApi.enable(server.id, revision, !server.enabled),
                )
              "
              >{{ server.enabled ? "停用" : "启用" }}</el-button
            >
          </li>
          <li v-for="skill in catalog?.catalog" :key="skill.name">
            <span
              >{{ skill.name }} · 仓库版本 {{ skill.sha256.slice(0, 12) }}</span
            ><el-button
              size="small"
              :disabled="saving || loading || error !== ''"
              :aria-label="'发布技能 ' + skill.name"
              @click="mutate(() => capabilityApi.publish(skill.name, revision))"
              >发布技能</el-button
            ><el-button
              v-if="
                catalog?.releases.some(
                  (s) => s.name === skill.name && s.enabled,
                )
              "
              size="small"
              :disabled="saving || loading || error !== ''"
              @click="
                mutate(() => capabilityApi.publish(skill.name, revision, false))
              "
              >停用技能</el-button
            >
          </li>
        </ul>
      </section>
    </template>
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
.admin-capabilities ul {
  padding: 0;
  list-style: none;
}
.admin-capabilities li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 12px 0;
}
.admin-capabilities li > span {
  flex: 1;
  min-width: 220px;
  font-size: 13px;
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
