<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import type { FormInstance, FormRules } from "element-plus";
import { KeyRound, RefreshCw } from "lucide-vue-next";
import { modelApi } from "@/api";
import { useAuthStore } from "@/stores/auth";
import { useWorkspaceStore } from "@/stores/workspace";
import type { ModelConfig, ModelProvider, ModelWrite } from "@/types";

const props = defineProps<{ modelValue: boolean; model?: ModelConfig }>();
const emit = defineEmits<{ "update:modelValue": [boolean] }>();
const auth = useAuthStore(),
  store = useWorkspaceStore();
const formRef = ref<FormInstance>();
const form = ref<ModelWrite>({
  name: "",
  provider: "openai",
  model: "",
  baseUrl: "",
  credentialRef: "",
  temperature: 0.7,
  maxTokens: 8192,
  enabled: true,
});
// Raw keys exist only inside this dialog, never in a persisted Pinia model.
const apiKey = ref(""),
  clearKey = ref(false),
  saving = ref(false),
  discovering = ref(false),
  testing = ref(false);
const providers = ref<ModelProvider[]>([]),
  modelOptions = ref<{ id: string; label: string }[]>([]);
const notice = ref(""),
  testResult = ref(""),
  providerError = ref("");
let generation = 0,
  directoryGeneration = 0;
let controller: AbortController | null = null,
  directoryController: AbortController | null = null;
const demoProviders: ModelProvider[] = [
  {
    id: "openai",
    label: "OpenAI",
    default_base_url: "https://api.openai.com/v1",
    requires_api_key: true,
    endpoints: [{ label: "默认", url: "https://api.openai.com/v1" }],
  },
  {
    id: "custom",
    label: "OpenAI Compatible",
    default_base_url: "",
    requires_api_key: true,
    endpoints: [],
  },
  {
    id: "ollama",
    label: "Ollama",
    default_base_url: "http://localhost:11434/v1",
    requires_api_key: false,
    endpoints: [{ label: "本机", url: "http://localhost:11434/v1" }],
  },
];
function canonical(value: string) {
  return (
    (
      {
        qwen: "dashscope",
        "qwen / 百炼": "dashscope",
        "openai compatible": "custom",
      } as Record<string, string>
    )[value.toLowerCase()] || value.toLowerCase()
  );
}
const isDemo = computed(() => auth.mode === "demo");
const selected = computed(() =>
  providers.value.find((p) => p.id === form.value.provider),
);
const requiresKey = computed(
  () => selected.value?.requires_api_key ?? form.value.provider !== "ollama",
);
const editable = computed(
  () => auth.canConfigure && props.model?.canManage !== false,
);
const storedKey = computed(
  () => !!props.model?.hasApiKey || !!props.model?.credentialRef,
);
const canReuse = computed(
  () =>
    storedKey.value &&
    !clearKey.value &&
    canonical(props.model?.provider || "") === form.value.provider &&
    (props.model?.baseUrl || selected.value?.default_base_url || "").replace(
      /\/$/,
      "",
    ) === form.value.baseUrl.replace(/\/$/, ""),
);
const canProbe = computed(
  () =>
    auth.mode === "api" &&
    editable.value &&
    !!form.value.baseUrl &&
    (!requiresKey.value || !!apiKey.value.trim() || canReuse.value),
);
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
      message: "请选择或输入模型 ID",
      trigger: "change",
    },
  ],
  baseUrl: [{ required: true, message: "请填写服务地址", trigger: "blur" }],
};
function invalidate() {
  generation++;
  controller?.abort();
  controller = null;
  discovering.value = testing.value = false;
  notice.value = testResult.value = "";
}
watch(
  () => [form.value.provider, form.value.baseUrl, apiKey.value, clearKey.value],
  () => {
    invalidate();
    modelOptions.value = [];
  },
  { flush: "sync" },
);
watch(
  () => form.value.model,
  () => {
    invalidate();
  },
  { flush: "sync" },
);
onBeforeUnmount(() => {
  invalidate();
  directoryController?.abort();
  apiKey.value = "";
});
watch(
  () => props.modelValue,
  async (visible) => {
    directoryGeneration++;
    directoryController?.abort();
    invalidate();
    apiKey.value = "";
    clearKey.value = false;
    modelOptions.value = [];
    providerError.value = "";
    if (!visible) return;
    const model = props.model;
    Object.assign(form.value, {
      name: model?.name || "",
      provider: canonical(model?.provider || "openai"),
      model: model?.model || "",
      baseUrl: model?.baseUrl || "",
      credentialRef: model?.credentialRef || "",
      temperature: model?.temperature ?? 0.7,
      maxTokens: model?.maxTokens ?? 8192,
      enabled: model?.enabled ?? true,
    });
    providers.value = demoProviders;
    if (!form.value.baseUrl)
      form.value.baseUrl = selected.value?.default_base_url || "";
    if (auth.mode === "api") {
      const current = directoryGeneration;
      const metadataController = new AbortController();
      directoryController = metadataController;
      try {
        const result = await modelApi.providers(metadataController.signal);
        if (current !== directoryGeneration || !props.modelValue) return;
        providers.value = result;
        if (!form.value.baseUrl)
          form.value.baseUrl = selected.value?.default_base_url || "";
      } catch {
        if (current === directoryGeneration)
          providerError.value =
            "服务商目录暂不可用，可手动设置服务地址后重试。";
      }
    }
  },
);
function changeProvider() {
  apiKey.value = "";
  form.value.credentialRef = "";
  clearKey.value = false;
  form.value.baseUrl = selected.value?.default_base_url || "";
  form.value.model = "";
}
function keyInput(value: string | number) {
  if (String(value).trim()) clearKey.value = false;
}
function removeKey() {
  apiKey.value = "";
  clearKey.value = true;
  form.value.credentialRef = "";
  form.value.enabled = false;
}
function draft(): ModelWrite {
  return {
    ...form.value,
    name: form.value.name || "连接测试",
    apiKey: apiKey.value || undefined,
    clearApiKey: clearKey.value,
  };
}
async function discover() {
  if (!canProbe.value || discovering.value || testing.value) return;
  invalidate();
  const current = generation;
  controller = new AbortController();
  discovering.value = true;
  try {
    const result = await modelApi.discover(
      draft(),
      props.model?.id,
      controller.signal,
    );
    if (current !== generation) return;
    modelOptions.value = result.models;
    notice.value = result.models.length
      ? `已获取 ${result.models.length} 个模型，可搜索选择；也支持手动输入。`
      : "服务商没有返回模型，请手动输入模型 ID。";
  } catch (error) {
    if (current === generation)
      notice.value = `${(error as Error).message} 仍可手动输入模型 ID。`;
  } finally {
    if (current === generation) discovering.value = false;
  }
}
async function test() {
  if (
    !canProbe.value ||
    !form.value.model.trim() ||
    discovering.value ||
    testing.value
  )
    return;
  invalidate();
  const current = generation;
  controller = new AbortController();
  testing.value = true;
  try {
    await modelApi.test(draft(), props.model?.id, controller.signal);
    if (current === generation)
      testResult.value = "连接成功：所选模型已完成一次生成请求。";
  } catch (error) {
    if (current === generation) testResult.value = (error as Error).message;
  } finally {
    if (current === generation) testing.value = false;
  }
}
async function save() {
  if (!(await formRef.value?.validate().catch(() => false))) return;
  if (
    auth.mode === "api" &&
    form.value.enabled &&
    requiresKey.value &&
    !apiKey.value.trim() &&
    !canReuse.value
  ) {
    ElMessage.error("请输入 API Key，或关闭启用开关后保存。");
    return;
  }
  saving.value = true;
  invalidate();
  try {
    await store.saveModel(draft(), props.model?.id);
    apiKey.value = "";
    emit("update:modelValue", false);
    ElMessage.success("模型配置已保存");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}
function close() {
  if (!saving.value) {
    invalidate();
    apiKey.value = "";
    emit("update:modelValue", false);
  }
}
</script>
<template>
  <el-dialog
    :model-value="modelValue"
    @update:model-value="close"
    :title="model ? '编辑模型配置' : '添加模型配置'"
    width="660px"
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
  >
    <div class="dialog-subtitle">
      选择服务商，填写自己的 API
      Key，再获取模型或手动输入。新配置默认仅本人可用。
    </div>
    <el-alert
      v-if="isDemo"
      title="演示空间不录入真实密钥，不访问服务商。请真实登录后配置。"
      type="info"
      :closable="false"
    />
    <el-alert
      v-if="providerError"
      :title="providerError"
      type="warning"
      :closable="false"
    />
    <el-form
      ref="formRef"
      :model="form"
      :rules="rules"
      label-position="top"
      :disabled="!editable || saving"
    >
      <div class="form-two-cols">
        <el-form-item label="配置名称" prop="name"
          ><el-input
            v-model="form.name"
            placeholder="例如：通用对话模型"
            maxlength="100"
        /></el-form-item>
        <el-form-item label="服务商" prop="provider"
          ><el-select
            v-model="form.provider"
            @change="changeProvider"
            filterable
          >
            <el-option
              v-for="provider in providers"
              :key="provider.id"
              :label="provider.label"
              :value="provider.id"
            />
            <el-option
              v-if="!selected"
              :label="form.provider"
              :value="form.provider"
            /> </el-select
        ></el-form-item>
      </div>
      <el-form-item
        v-if="selected && selected.endpoints.length > 1"
        label="地域 / 接入点"
        ><el-select v-model="form.baseUrl"
          ><el-option
            v-for="endpoint in selected.endpoints"
            :key="endpoint.url"
            :label="endpoint.label"
            :value="endpoint.url" /></el-select
      ></el-form-item>
      <el-form-item label="服务地址" prop="baseUrl"
        ><el-input
          v-model="form.baseUrl"
          placeholder="https://api.example.com/v1"
          maxlength="2048"
        /><span class="field-hint"
          >自动填充默认地址，也可编辑为自建服务或网关地址。不要包含密钥。</span
        ></el-form-item
      >
      <el-form-item label="API Key">
        <el-input
          v-model="apiKey"
          @input="keyInput"
          type="password"
          show-password
          autocomplete="new-password"
          :disabled="isDemo"
          :placeholder="
            storedKey && !clearKey
              ? '已配置，留空保持原密钥；输入新值可更换'
              : '输入服务商 API Key'
          "
          maxlength="4096"
          @blur="apiKey.trim() && discover()"
          ><template #prefix><KeyRound :size="15" /></template
        ></el-input>
        <span class="field-hint" v-if="storedKey && !clearKey"
          >{{
            model?.keyHint ||
            (model?.credentialRef ? "现有环境变量凭据" : "已配置")
          }}
          · 保存后不回显完整密钥。<el-button
            link
            type="danger"
            @click="removeKey"
            >移除凭据</el-button
          ></span
        >
        <span class="field-hint" v-else
          >密钥加密保存在后端；小眼睛仅切换本次输入的可见性。</span
        >
        <span class="field-hint" v-if="storedKey && !canReuse && !clearKey"
          >服务商或地址已改变，请重新输入对应密钥。</span
        >
        <span
          class="field-hint"
          v-if="
            model?.ownerUserId === null && model?.credentialSource === 'env'
          "
          >此为原有共享配置，支持继续使用环境变量。个人 API Key
          请新增配置。</span
        >
      </el-form-item>
      <el-form-item label="模型标识" prop="model"
        ><div class="model-picker-row">
          <el-select
            v-model="form.model"
            filterable
            allow-create
            default-first-option
            placeholder="选择或输入模型 ID"
            :loading="discovering"
            ><el-option
              v-for="option in modelOptions"
              :key="option.id"
              :label="option.label"
              :value="option.id"
          /></el-select>
          <el-button
            :loading="discovering"
            :disabled="!canProbe || testing"
            @click="discover"
            ><RefreshCw :size="14" />获取模型</el-button
          >
        </div>
        <span class="field-hint" role="status">{{
          notice || "获取列表不保证支持对话或工具调用，可通过测试连接确认。"
        }}</span></el-form-item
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
          <p>移除凭据后自动禁用；重新配置密钥后可启用。</p>
        </div>
        <el-switch v-model="form.enabled" />
      </div>
      <div class="model-test-row">
        <el-button
          :loading="testing"
          :disabled="!canProbe || !form.model.trim() || discovering"
          @click="test"
          >测试连接</el-button
        ><span class="field-hint"
          >会发送一次简短生成请求，可能消耗少量额度。</span
        >
      </div>
      <p v-if="testResult" class="field-hint" role="status">{{ testResult }}</p>
    </el-form>
    <template #footer
      ><el-button @click="close" :disabled="saving">取消</el-button
      ><el-button
        type="primary"
        :loading="saving"
        :disabled="!editable"
        @click="save"
        >保存配置</el-button
      ></template
    >
  </el-dialog>
</template>
<style scoped>
.model-picker-row {
  display: flex;
  gap: 10px;
  width: 100%;
}
.model-picker-row .el-select {
  flex: 1;
  min-width: 0;
}
.model-test-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 20px;
}
@media (max-width: 540px) {
  .model-picker-row,
  .model-test-row {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
