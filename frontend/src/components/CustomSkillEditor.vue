<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { capabilityApi, type CustomSkillContent } from "@/api/capabilities";
import { HttpError } from "@/api/http";
import MarkdownContent from "@/components/MarkdownContent.vue";

const props = defineProps<{ name?: string; revision: number }>();
const emit = defineEmits<{ close: []; saved: [published: boolean] }>();
const editing = props.name !== undefined;
const name = ref(props.name ?? "");
const revision = ref(props.revision);
const content = reactive<CustomSkillContent>({
  description: "",
  body: "",
  requires_knowledge_mcp: false,
});
const preview = ref(false);
const loading = ref(false);
const saving = ref(false);
const error = ref("");
const needsReload = ref(false);
const busy = computed(() => loading.value || saving.value);
const validName = computed(() =>
  /^(?!.*--)[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/.test(name.value.trim()),
);
const canSave = computed(
  () => !busy.value && !needsReload.value && validName.value,
);
const complete = computed(
  () => !!content.description.trim() && !!content.body.trim(),
);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    if (props.name !== undefined) {
      const latest = await capabilityApi.customSkill(props.name);
      revision.value = latest.revision;
      Object.assign(content, latest.content);
    } else {
      revision.value = (await capabilityApi.catalog()).revision;
    }
    needsReload.value = false;
  } catch (failure) {
    needsReload.value = true;
    error.value =
      failure instanceof Error ? failure.message : "无法读取最新配置，请重试。";
  } finally {
    loading.value = false;
  }
}

async function save(publish: boolean) {
  if (!canSave.value || (publish && !complete.value)) return;
  saving.value = true;
  error.value = "";
  try {
    await capabilityApi.saveCustomSkill(
      name.value.trim(),
      revision.value,
      { ...content },
      publish,
      !editing,
    );
    emit("saved", publish);
  } catch (failure) {
    if (failure instanceof HttpError && failure.code === "revision_conflict") {
      needsReload.value = true;
      error.value = editing
        ? "工作空间配置已更新。可先复制当前编辑内容，再加载最新草稿。"
        : "工作空间配置已更新。刷新目录后可继续保存当前填写内容。";
    } else {
      error.value =
        failure instanceof Error ? failure.message : "保存失败，请重试。";
    }
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  if (editing) void load();
});
</script>

<template>
  <el-dialog
    :model-value="true"
    :title="editing ? '编辑自定义技能' : '新建自定义技能'"
    width="min(720px, calc(100vw - 32px))"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @update:model-value="emit('close')"
  >
    <form class="skill-editor" :aria-busy="busy" @submit.prevent="save(false)">
      <div class="skill-editor-fields">
        <label>
          技能标识
          <input
            v-model="name"
            :disabled="editing || busy"
            maxlength="64"
            placeholder="meeting-summary"
            spellcheck="false"
          />
          <small v-if="!editing && (!name.trim() || !validName)"
            >使用小写字母、数字和单个连字符，发布后用此标识调用。</small
          >
          <small v-else
            >调用方式 <code>${{ name.trim() }}</code></small
          >
        </label>
        <label>
          简介
          <input
            v-model="content.description"
            :disabled="busy"
            maxlength="200"
            placeholder="说明适用场景和预期输出"
          />
        </label>
      </div>
      <label class="skill-dependency">
        <input
          v-model="content.requires_knowledge_mcp"
          type="checkbox"
          :disabled="busy"
        />
        需要已选中同时提供检索和原文读取的知识 MCP
      </label>
      <div class="skill-body-heading">
        <label for="custom-skill-body">技能正文</label>
        <el-button
          size="small"
          :disabled="busy"
          :aria-pressed="preview"
          @click="preview = !preview"
          >{{ preview ? "返回编辑" : "预览" }}</el-button
        >
      </div>
      <div v-if="preview" class="skill-preview" aria-label="Markdown 预览">
        <MarkdownContent v-if="content.body.trim()" :content="content.body" />
        <p v-else>输入技能正文后可预览。</p>
      </div>
      <textarea
        v-else
        id="custom-skill-body"
        v-model="content.body"
        :disabled="busy"
        rows="9"
        maxlength="16384"
        placeholder="用 Markdown 写下 Agent 应遵循的步骤和输出要求。"
      />
      <p class="skill-editor-note">
        填完简介和正文即可发布。已发布的技能可在「Agent 配置」中分配。
      </p>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <div v-if="needsReload">
        <el-button :loading="loading" @click="load">{{
          editing ? "加载最新草稿" : "刷新配置"
        }}</el-button>
      </div>
    </form>
    <template #footer>
      <el-button :disabled="busy" @click="emit('close')">取消</el-button>
      <el-button :disabled="!canSave" @click="save(false)">保存草稿</el-button>
      <el-button
        type="primary"
        :disabled="!canSave || !complete"
        @click="save(true)"
        >保存并发布</el-button
      >
    </template>
  </el-dialog>
</template>

<style scoped>
.skill-editor {
  display: grid;
  gap: 14px;
}
.skill-editor-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr);
  gap: 14px;
  align-items: start;
}
.skill-editor-fields label {
  display: grid;
  gap: 5px;
  min-width: 0;
}
.skill-editor-fields input,
textarea,
.skill-preview {
  width: 100%;
  min-width: 0;
  border: 1px solid var(--el-border-color);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 10px;
  background: white;
}
.skill-editor label,
.skill-body-heading label {
  font-weight: 600;
}
.skill-dependency,
.skill-body-heading {
  display: flex;
  align-items: center;
  gap: 8px;
}
.skill-body-heading {
  justify-content: space-between;
}
.skill-dependency input {
  margin: 0;
  accent-color: var(--primary);
}
.skill-editor small,
.skill-editor-note {
  color: #59647b;
  font-weight: 400;
  margin: 0;
}
.skill-preview {
  min-height: 140px;
  max-height: 260px;
  overflow: auto;
  overflow-wrap: anywhere;
}
.skill-editor textarea {
  resize: vertical;
  line-height: 1.55;
}
@media (max-width: 520px) {
  .skill-editor-fields {
    grid-template-columns: 1fr;
  }
}
</style>
