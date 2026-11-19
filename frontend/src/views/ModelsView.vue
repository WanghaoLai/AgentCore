<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Plus,
  Search,
  Database,
  ShieldCheck,
  KeyRound,
  Pencil,
  Trash2,
} from "lucide-vue-next";
import ModelConfigDialog from "@/components/ModelConfigDialog.vue";
import PageHeading from "@/components/PageHeading.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { relativeTime } from "@/utils/format";
import type { ModelConfig } from "@/types";
const store = useWorkspaceStore(),
  auth = useAuthStore(),
  route = useRoute(),
  router = useRouter();
const query = ref(""),
  dialog = ref(false);
const filtered = computed(() =>
  store.models.filter((m) =>
    `${m.name} ${m.provider} ${m.model}`
      .toLowerCase()
      .includes(query.value.toLowerCase()),
  ),
);
const editingModel = ref<ModelConfig>();
function open(model?: ModelConfig) {
  editingModel.value = model;
  dialog.value = true;
}
watch(
  () => route.query.create,
  (value) => {
    if (value === "1" && auth.canConfigure) {
      open();
      void router.replace("/models");
    }
  },
  { immediate: true },
);
async function toggle(model: ModelConfig) {
  try {
    const { id, updatedAt, ...input } = model;
    await store.saveModel({ ...input, enabled: !model.enabled }, id);
    ElMessage.success(
      model.enabled ? "模型已禁用，关联 Agent 暂不可用" : "模型已启用",
    );
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function remove(model: ModelConfig) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${model.name}」？仍被 Agent 使用的模型不能删除。`,
      "删除模型配置",
      { type: "warning", confirmButtonText: "删除", cancelButtonText: "取消" },
    );
    await store.removeModel(model.id);
    ElMessage.success("模型配置已删除");
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  }
}

const canManage = computed(() => auth.canConfigure);
</script>
<template>
  <div class="standard-page models-page">
    <PageHeading
      eyebrow="THE MODELS BEHIND YOUR AGENTS"
      title="模型配置"
      description="连接合适的模型，让每一位 Agent 发挥所长。"
      ><el-button type="primary" :disabled="!canManage" @click="open()"
        ><Plus :size="16" />添加模型</el-button
      ></PageHeading
    >
    <div class="model-info-banner">
      <ShieldCheck :size="21" />
      <div>
        <strong>连接能力，守住边界</strong
        ><span>在页面配置自己的 API Key，后端加密保存；完整密钥不会回显。</span>
      </div>
      <span class="subtle-tag">CREDENTIAL SAFE</span>
    </div>
    <section class="surface">
      <div class="table-toolbar">
        <div class="table-title">
          <h2>模型列表</h2>
          <span>{{ store.models.length }}</span>
        </div>
        <el-input
          v-model="query"
          placeholder="搜索名称、服务商或模型…"
          clearable
          class="search-input"
          ><template #prefix><Search :size="16" /></template
        ></el-input>
      </div>
      <el-table
        :data="filtered"
        v-loading="store.loading"
        class="management-table"
        ><el-table-column label="配置名称" min-width="210"
          ><template #default="{ row }"
            ><div class="model-name-cell">
              <span class="provider-icon" :class="row.provider.toLowerCase()"
                ><Database :size="20"
              /></span>
              <div>
                <strong>{{ row.name }}</strong><span>{{ row.provider }}</span>
              </div>
            </div></template
          ></el-table-column
        ><el-table-column label="模型标识" min-width="180"
          ><template #default="{ row }"
            ><code class="model-code">{{ row.model }}</code></template
          ></el-table-column
        ><el-table-column label="密钥状态" min-width="200"
          ><template #default="{ row }"
            ><span class="credential-cell"
              ><KeyRound :size="13" />{{
                row.keyHint ||
                (row.hasApiKey || row.credentialRef
                  ? "已配置"
                  : row.provider.toLowerCase() === "ollama"
                    ? "无需密钥"
                    : "未配置")
              }}</span
            ></template
          ></el-table-column
        ><el-table-column label="关联 Agent" width="110"
          ><template #default="{ row }"
            >{{
              store.agents.filter((a) => a.modelConfigId === row.id).length
            }}
            个</template
          ></el-table-column
        ><el-table-column label="状态" width="110"
          ><template #default="{ row }"
            ><el-switch
              :model-value="row.enabled"
              size="small"
              :aria-label="`${row.name} 启用状态`"
              :disabled="!canManage || row.canManage === false"
              @change="toggle(row)"
            /><span class="table-switch-label">{{
              row.enabled ? "启用" : "禁用"
            }}</span></template
          ></el-table-column
        ><el-table-column label="最近更新" width="125"
          ><template #default="{ row }"
            ><span class="muted">{{
              relativeTime(row.updatedAt)
            }}</span></template
          ></el-table-column
        ><el-table-column label="操作" width="100" fixed="right"
          ><template #default="{ row }"
            ><div class="row-actions">
              <button
                class="icon-button"
                :aria-label="`编辑 ${row.name}`"
                @click="open(row)"
                :disabled="!canManage || row.canManage === false"
              >
                <Pencil :size="16" /></button
              ><button
                class="icon-button danger-hover"
                :aria-label="`删除 ${row.name}`"
                @click="remove(row)"
                :disabled="!canManage || row.canManage === false"
              >
                <Trash2 :size="16" />
              </button></div></template></el-table-column
        ><template #empty
          ><el-empty
            description="没有找到模型配置"
            :image-size="75" /></template
      ></el-table>
      <div class="table-footer">
        共 {{ filtered.length }} 条配置<span
          >模型标识与参数由对应服务商定义</span
        >
      </div>
    </section>
    <div class="model-bottom-cards">
      <div class="surface">
        <span class="bottom-card-icon"><Database :size="22" /></span>
        <h3>不同任务，不同模型</h3>
        <p>通用问答、编码协作与数据分析，可以为不同的 Agent 关联独立模型。</p>
      </div>
      <div class="surface">
        <span class="bottom-card-icon green"><KeyRound :size="22" /></span>
        <h3>让密钥留在服务端</h3>
        <p>输入时可切换显隐，保存后仅展示掩码。新配置默认归本人所有。</p>
      </div>
    </div>
    <ModelConfigDialog v-model="dialog" :model="editingModel" />
  </div>
</template>
