<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import type { FormInstance, FormRules } from "element-plus";
import {
  Plus,
  Search,
  MoreHorizontal,
  ArrowUpRight,
  Bot,
  Code2,
  ChartNoAxesCombined,
  Feather,
  Pencil,
  Copy,
  Trash2,
} from "lucide-vue-next";
import PageHeading from "@/components/PageHeading.vue";
import AgentIcon from "@/components/AgentIcon.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { relativeTime } from "@/utils/format";
import type { Agent } from "@/types";
const store = useWorkspaceStore(),
  auth = useAuthStore(),
  route = useRoute(),
  router = useRouter();
const query = ref(""),
  category = ref("全部 Agent"),
  status = ref("all"),
  dialog = ref(false),
  editing = ref(""),
  saving = ref(false),
  formRef = ref<FormInstance>();
const categories = [
  "全部 Agent",
  "通用助手",
  "研发效率",
  "数据洞察",
  "内容创作",
];
const filtered = computed(() =>
  store.agents.filter(
    (a) =>
      (category.value === "全部 Agent" || a.category === category.value) &&
      (status.value === "all" || a.enabled === (status.value === "enabled")) &&
      `${a.name}${a.description}`
        .toLowerCase()
        .includes(query.value.toLowerCase()),
  ),
);
const form = reactive<Omit<Agent, "id" | "updatedAt">>({
  name: "",
  description: "",
  category: "通用助手",
  icon: "general",
  modelConfigId: null,
  systemPrompt: "",
  enabled: true,
});
const rules: FormRules = {
  name: [
    {
      required: true,
      whitespace: true,
      message: "请输入 Agent 名称",
      trigger: "blur",
    },
    { max: 100, message: "最多 100 个字符", trigger: "blur" },
  ],
  description: [{ max: 300, message: "最多 300 个字符", trigger: "blur" }],
};
const icons = [
  { value: "general", icon: Bot, title: "通用" },
  { value: "code", icon: Code2, title: "代码" },
  { value: "data", icon: ChartNoAxesCombined, title: "数据" },
  { value: "write", icon: Feather, title: "创作" },
];
function open(agent?: Agent) {
  if (agent?.canManage === false) {
    ElMessage.error("当前 Agent 为共享只读配置，请新增个人 Agent。");
    return;
  }
  editing.value = agent?.id || "";
  Object.assign(
    form,
    agent
      ? {
          name: agent.name,
          description: agent.description,
          category: agent.category,
          icon: agent.icon,
          modelConfigId: agent.modelConfigId,
          systemPrompt: agent.systemPrompt,
          enabled: agent.enabled,
        }
      : {
          name: "",
          description: "",
          category: "通用助手",
          icon: "general",
          modelConfigId: store.models.find((m) => m.enabled)?.id || null,
          systemPrompt: "",
          enabled: true,
        },
  );
  dialog.value = true;
  setTimeout(() => formRef.value?.clearValidate(), 0);
}
watch(
  () => route.query.create,
  (value) => {
    if (value === "1" && auth.canConfigure) {
      open();
      void router.replace({ path: "/agents" });
    }
  },
  { immediate: true },
);
async function save() {
  if (!(await formRef.value?.validate().catch(() => false))) return;
  saving.value = true;
  try {
    await store.saveAgent(
      { ...form, name: form.name.trim() },
      editing.value || undefined,
    );
    dialog.value = false;
    ElMessage.success(editing.value ? "Agent 配置已更新" : "Agent 已创建");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}
async function toggle(agent: Agent) {
  try {
    const { id, updatedAt, ...input } = agent;
    await store.saveAgent({ ...input, enabled: !agent.enabled }, id);
    ElMessage.success(agent.enabled ? "Agent 已禁用" : "Agent 已启用");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function start(agent: Agent) {
  try {
    await store.createSession(agent.id);
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function action(command: string, agent: Agent) {
  if (command === "edit") return open(agent);
  try {
    if (command === "copy") {
      const { id, updatedAt, ...input } = agent;
      let name = `${agent.name} 副本`;
      let i = 2;
      while (store.agents.some((a) => a.name === name))
        name = `${agent.name} 副本 ${i++}`;
      await store.saveAgent({ ...input, name });
      ElMessage.success("副本已创建");
    }
    if (command === "delete") {
      await ElMessageBox.confirm(
        `确定删除「${agent.name}」？已有会话的 Agent 只能禁用。`,
        "删除 Agent",
        {
          type: "warning",
          confirmButtonText: "删除",
          cancelButtonText: "取消",
        },
      );
      await store.removeAgent(agent.id);
      ElMessage.success("Agent 已删除");
    }
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  }
}
</script>
<template>
  <div class="standard-page agents-page">
    <PageHeading
      eyebrow="YOUR INTELLIGENT TEAM"
      title="Agent 管理"
      description="为不同的工作，找到合适的智能伙伴。"
      ><el-button type="primary" :disabled="!auth.canConfigure" @click="open()"
        ><Plus :size="16" />创建 Agent</el-button
      ></PageHeading
    >
    <div class="management-summary">
      <div>
        <span class="small-dot"></span
        >{{ store.agents.filter((a) => a.enabled).length }} 个 Agent 已启用<span
          class="summary-divider"
          >/</span
        >{{ store.agents.length }} 个已配置
      </div>
      <span>每一位助手，都有自己的专长</span>
    </div>
    <div class="management-filters">
      <div class="filter-tabs">
        <button
          v-for="tab in categories"
          :key="tab"
          :class="{ active: category === tab }"
          @click="category = tab"
        >
          {{ tab
          }}<span v-if="tab === '全部 Agent'">{{ store.agents.length }}</span>
        </button>
      </div>
      <div class="filter-inputs">
        <el-input
          v-model="query"
          placeholder="搜索 Agent…"
          clearable
          class="search-input"
          ><template #prefix><Search :size="16" /></template></el-input
        ><el-select
          v-model="status"
          aria-label="Agent 状态筛选"
          style="width: 120px"
          ><el-option label="全部状态" value="all" /><el-option
            label="已启用"
            value="enabled" /><el-option label="已禁用" value="disabled"
        /></el-select>
      </div>
    </div>
    <div v-if="store.loading" class="surface">
      <el-skeleton :rows="5" animated />
    </div>
    <div v-else-if="filtered.length" class="agent-card-grid">
      <article
        v-for="agent in filtered"
        :key="agent.id"
        :class="['agent-card', { 'agent-card-disabled': !agent.enabled }]"
      >
        <div class="agent-card-top">
          <AgentIcon :kind="agent.icon" size="large" /><el-dropdown
            trigger="click"
            @command="(command: string) => action(command, agent)"
            :disabled="!auth.canConfigure"
            ><button class="icon-button" :aria-label="`${agent.name} 更多操作`">
              <MoreHorizontal :size="20" /></button
            ><template #dropdown
              ><el-dropdown-menu
                ><el-dropdown-item command="edit"
                  ><Pencil :size="14" />编辑配置</el-dropdown-item
                ><el-dropdown-item command="copy"
                  ><Copy :size="14" />创建副本</el-dropdown-item
                ><el-dropdown-item command="delete" divided
                  ><Trash2 :size="14" />删除 Agent</el-dropdown-item
                ></el-dropdown-menu
              ></template
            ></el-dropdown
          >
        </div>
        <span class="category-label">{{ agent.category }}</span>
        <h2>{{ agent.name }}</h2>
        <p class="agent-description">
          {{ agent.description || "为你的工作探索更多可能。" }}
        </p>
        <div class="agent-model-tag">
          <span></span
          >{{
            store.models.find((m) => m.id === agent.modelConfigId)?.model ||
            "运行时默认模型"
          }}
        </div>
        <div class="agent-card-footer">
          <div class="agent-enable">
            <el-switch
              :model-value="agent.enabled"
              :disabled="!auth.canConfigure || agent.canManage === false"
              :aria-label="`${agent.name} 启用状态`"
              size="small"
              @change="toggle(agent)"
            /><span>{{ agent.enabled ? "已启用" : "已禁用" }}</span>
          </div>
          <button
            class="agent-start"
            :disabled="!store.enabledAgents.some((a) => a.id === agent.id)"
            @click="start(agent)"
          >
            开始对话<ArrowUpRight :size="14" />
          </button>
        </div>
        <span class="agent-update"
          >更新于 {{ relativeTime(agent.updatedAt) }}</span
        >
      </article>
      <button
        v-if="category === '全部 Agent' && !query && auth.canConfigure"
        class="add-agent-card"
        @click="open()"
      >
        <span><Plus :size="25" /></span><strong>创建你的专属 Agent</strong>
        <p>从一个想法，开始新的协作方式</p>
      </button>
    </div>
    <div v-else class="surface empty-surface">
      <el-empty description="还没有符合条件的 Agent"
        ><el-button
          @click="
            query = '';
            category = '全部 Agent';
            status = 'all';
          "
          >重置筛选</el-button
        ></el-empty
      >
    </div>
    <el-dialog
      v-model="dialog"
      :title="editing ? '编辑 Agent' : '创建 Agent'"
      width="600px"
      destroy-on-close
      ><div class="dialog-subtitle">定义它的专长，让智能更贴近你的工作。</div>
      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        :disabled="!auth.canConfigure"
        ><el-form-item label="助手图标"
          ><div class="icon-choices">
            <button
              v-for="item in icons"
              :key="item.value"
              type="button"
              :class="{ active: form.icon === item.value }"
              @click="form.icon = item.value as Agent['icon']"
            >
              <component :is="item.icon" :size="20" />{{ item.title }}
            </button>
          </div></el-form-item
        >
        <div class="form-two-cols">
          <el-form-item label="Agent 名称" prop="name"
            ><el-input
              v-model="form.name"
              placeholder="例如：代码协作助手"
              maxlength="100" /></el-form-item
          ><el-form-item label="分类"
            ><el-select v-model="form.category"
              ><el-option
                v-for="item in categories.slice(1)"
                :key="item"
                :label="item"
                :value="item" /></el-select
          ></el-form-item>
        </div>
        <el-form-item label="简介" prop="description"
          ><el-input
            v-model="form.description"
            type="textarea"
            :rows="2"
            placeholder="用一句话介绍它擅长什么…"
            maxlength="300"
            show-word-limit /></el-form-item
        ><el-form-item label="关联模型"
          ><el-select
            v-model="form.modelConfigId"
            placeholder="选择模型配置"
            clearable
            ><el-option label="运行时默认模型" :value="''" /><el-option
              v-for="model in store.models"
              :key="model.id"
              :label="`${model.name} · ${model.model}${model.enabled ? '' : '（已禁用）'}`"
              :value="model.id"
              :disabled="!model.enabled" /></el-select></el-form-item
        ><el-form-item label="系统提示词"
          ><el-input
            v-model="form.systemPrompt"
            type="textarea"
            :rows="4"
            placeholder="说明角色、目标、回答风格与工作约束…"
            maxlength="8000"
            show-word-limit
        /></el-form-item>
        <div class="form-switch-row">
          <div>
            <strong>启用 Agent</strong>
            <p>启用后可在工作台中选择并开始对话</p>
          </div>
          <el-switch v-model="form.enabled" /></div></el-form
      ><template #footer
        ><el-button @click="dialog = false">取消</el-button
        ><el-button
          type="primary"
          :loading="saving"
          :disabled="!auth.canConfigure"
          @click="save"
          >{{ editing ? "保存配置" : "创建 Agent" }}</el-button
        ></template
      ></el-dialog
    >
  </div>
</template>
