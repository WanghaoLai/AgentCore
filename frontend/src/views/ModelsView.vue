<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import type { FormInstance, FormRules } from "element-plus";
import {
  Plus,
  Search,
  Database,
  ShieldCheck,
  KeyRound,
  Pencil,
  Trash2,
} from "lucide-vue-next";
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
  dialog = ref(false),
  editing = ref(""),
  saving = ref(false),
  formRef = ref<FormInstance>();
const filtered = computed(() =>
  store.models.filter((m) =>
    `${m.name} ${m.provider} ${m.model}`
      .toLowerCase()
      .includes(query.value.toLowerCase()),
  ),
);
const form = ref<Omit<ModelConfig, "id" | "updatedAt">>({
  name: "",
  provider: "OpenAI",
  model: "",
  baseUrl: "",
  credentialRef: "",
  temperature: 0.7,
  maxTokens: 8192,
  enabled: true,
});
const rules: FormRules = {
  name: [
    {
      required: true,
      whitespace: true,
      message: "请输入配置名称",
      trigger: "blur",
    },
  ],
  provider: [{ required: true, message: "请选择服务商", trigger: "change" }],
  model: [
    {
      required: true,
      whitespace: true,
      message: "请输入模型标识",
      trigger: "blur",
    },
  ],
  credentialRef: [
    {
      validator: (_, value, callback) =>
        !value || /^(env|secret):[A-Za-z0-9_./:-]+$/.test(value)
          ? callback()
          : callback(
              new Error("只填写 env:变量名 或 secret:引用，请勿输入实际密钥"),
            ),
      trigger: "blur",
    },
  ],
};
function open(model?: ModelConfig) {
  editing.value = model?.id || "";
  Object.assign(
    form.value,
    model
      ? {
          name: model.name,
          provider: model.provider,
          model: model.model,
          baseUrl: model.baseUrl,
          credentialRef: model.credentialRef,
          temperature: model.temperature,
          maxTokens: model.maxTokens,
          enabled: model.enabled,
        }
      : {
          name: "",
          provider: "OpenAI",
          model: "",
          baseUrl: "https://api.openai.com/v1",
          credentialRef: "",
          temperature: 0.7,
          maxTokens: 8192,
          enabled: true,
        },
  );
  dialog.value = true;
  setTimeout(() => formRef.value?.clearValidate(), 0);
}
watch(
  () => route.query.create,
  (value) => {
    if (value === "1" && auth.canManage) {
      open();
      void router.replace("/models");
    }
  },
  { immediate: true },
);
async function save() {
  if (!(await formRef.value?.validate().catch(() => false))) return;
  saving.value = true;
  try {
    await store.saveModel(
      {
        ...form.value,
        name: form.value.name.trim(),
        model: form.value.model.trim(),
      },
      editing.value || undefined,
    );
    dialog.value = false;
    ElMessage.success("模型配置已保存");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}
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

const canManage = computed(() => auth.canManage);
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
        ><span>这里只管理模型参数和凭据引用，不保存或展示实际 API 密钥。</span>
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
        ><el-table-column label="凭据引用" min-width="200"
          ><template #default="{ row }"
            ><span class="credential-cell"
              ><KeyRound :size="13" />{{
                row.credentialRef || "运行时默认"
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
              :disabled="!canManage"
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
                :disabled="!canManage"
              >
                <Pencil :size="16" /></button
              ><button
                class="icon-button danger-hover"
                :aria-label="`删除 ${row.name}`"
                @click="remove(row)"
                :disabled="!canManage"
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
        <p>使用环境变量或密钥服务引用，浏览器无需接触你的模型凭据。</p>
      </div>
    </div>
    <el-dialog
      v-model="dialog"
      :title="editing ? '编辑模型配置' : '添加模型配置'"
      width="600px"
      destroy-on-close
      ><div class="dialog-subtitle">
        填写服务商信息与模型参数，凭据由后端安全解析。
      </div>
      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        :disabled="!canManage"
        ><div class="form-two-cols">
          <el-form-item label="配置名称" prop="name"
            ><el-input
              v-model="form.name"
              placeholder="例如：通用对话模型"
              maxlength="100" /></el-form-item
          ><el-form-item label="服务商" prop="provider"
            ><el-select v-model="form.provider" filterable allow-create
              ><el-option
                v-for="provider in [
                  'OpenAI',
                  'Anthropic',
                  'DeepSeek',
                  'Qwen',
                  'OpenAI Compatible',
                ]"
                :key="provider"
                :label="provider"
                :value="provider" /></el-select
          ></el-form-item>
        </div>
        <el-form-item label="模型标识" prop="model"
          ><el-input
            v-model="form.model"
            placeholder="填写服务商提供的模型 ID"
            maxlength="255" /></el-form-item
        ><el-form-item label="服务地址"
          ><el-input
            v-model="form.baseUrl"
            placeholder="https://api.example.com/v1"
            maxlength="2048"
          /><span class="field-hint"
            >可留空以使用运行时默认地址；不要在 URL 中添加密钥。</span
          ></el-form-item
        ><el-form-item label="凭据引用" prop="credentialRef"
          ><el-input
            v-model="form.credentialRef"
            placeholder="env:MODEL_API_KEY"
            maxlength="255"
            ><template #prefix><KeyRound :size="15" /></template></el-input
          ><span class="field-hint"
            >仅支持 env:变量名 或 secret:引用，不填写实际密钥。</span
          ></el-form-item
        >
        <div class="form-two-cols">
          <el-form-item label="Temperature"
            ><el-input-number
              v-model="form.temperature"
              :min="0"
              :max="2"
              :step="0.1"
              :precision="1"
              controls-position="right" /></el-form-item
          ><el-form-item label="最大输出 Tokens"
            ><el-input-number
              v-model="form.maxTokens"
              :min="1"
              :max="1000000"
              :step="1024"
              controls-position="right"
          /></el-form-item>
        </div>
        <div class="form-switch-row">
          <div>
            <strong>启用模型配置</strong>
            <p>禁用后，关联 Agent 将暂时无法开始新对话</p>
          </div>
          <el-switch v-model="form.enabled" /></div></el-form
      ><template #footer
        ><el-button @click="dialog = false">取消</el-button
        ><el-button
          type="primary"
          :loading="saving"
          :disabled="!canManage"
          @click="save"
          >保存配置</el-button
        ></template
      ></el-dialog
    >
  </div>
</template>
