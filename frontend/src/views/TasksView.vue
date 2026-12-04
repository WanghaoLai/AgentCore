<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { ArrowRight, ListTodo, Plus, RefreshCw } from "lucide-vue-next";
import PageHeading from "@/components/PageHeading.vue";
import TaskStatusBadge from "@/components/TaskStatusBadge.vue";
import { HttpError } from "@/api/http";
import { submitTask } from "@/api/tasks";
import { useAuthStore } from "@/stores/auth";
import { useTasksStore } from "@/stores/tasks";
import { useWorkspaceStore } from "@/stores/workspace";
import type { TaskStatus } from "@/types";
import { newId } from "@/utils/format";
import {
  isResearchWorkflow,
  taskStatuses,
  taskTime,
  workflowLabel,
} from "@/utils/tasks";

const auth = useAuthStore(),
  tasks = useTasksStore(),
  workspace = useWorkspaceStore(),
  router = useRouter();
const filter = ref<TaskStatus | "">("");
const statusOptions = Object.entries(taskStatuses).filter(
  ([status]) => status !== "interrupted",
);
const agents = computed(() =>
  workspace.agents.filter((agent) => agent.enabled && agent.modelConfigId),
);
const agentNames = computed(
  () => new Map(workspace.agents.map((agent) => [agent.id, agent.name])),
);
const dialog = ref(false),
  agentId = ref(""),
  prompt = ref(""),
  workflowKey = ref(""),
  submitting = ref(false),
  submitError = ref("");
const selectedWorkflow = computed(() =>
  tasks.workflows.find(
    (item) => `${item.workflow_id}:${item.version}` === workflowKey.value,
  ),
);
const research = computed(() => isResearchWorkflow(selectedWorkflow.value));
let previous:
  | { agentId: string; message: string; workflowKey: string; key: string }
  | undefined;
const canSubmit = computed(
  () =>
    auth.mode === "api" &&
    auth.canConfigure &&
    !tasks.listUnavailable &&
    !tasks.submissionsPaused,
);

watch(
  [filter, () => auth.mode],
  () => {
    if (auth.mode === "api") void tasks.loadList(filter.value || undefined);
  },
  { immediate: true },
);

function create() {
  if (!canSubmit.value) return;
  if (!agents.value.some((agent) => agent.id === agentId.value))
    agentId.value = agents.value[0]?.id ?? "";
  if (!selectedWorkflow.value) workflowKey.value = "";
  submitError.value = "";
  dialog.value = true;
}

async function submit() {
  const message = prompt.value.trim();
  if (
    !auth.canConfigure ||
    auth.mode !== "api" ||
    !agentId.value ||
    !message ||
    submitting.value
  )
    return;
  if (workflowKey.value && (!selectedWorkflow.value || message.length > 4000)) {
    submitError.value =
      "请选择当前可用的工作流版本，并将分析主题限制在 4000 字符内。";
    return;
  }
  const identity = auth.user;
  if (
    previous?.agentId !== agentId.value ||
    previous.message !== message ||
    previous.workflowKey !== workflowKey.value
  ) {
    previous = {
      agentId: agentId.value,
      message,
      workflowKey: workflowKey.value,
      key: newId(),
    };
  }
  submitting.value = true;
  submitError.value = "";
  try {
    const task = await submitTask(
      selectedWorkflow.value
        ? {
            kind: "workflow",
            agent_id: agentId.value,
            workflow: selectedWorkflow.value,
            input: { topic: message },
          }
        : { agent_id: agentId.value, message },
      previous.key,
    );
    if (auth.user !== identity) return;
    previous = undefined;
    dialog.value = false;
    prompt.value = "";
    await router.push({
      name: "task-detail",
      params: { taskId: task.task_id },
    });
  } catch (error) {
    if (auth.user !== identity) return;
    submitError.value =
      error instanceof HttpError && error.code === "task_submissions_paused"
        ? error.message
        : error instanceof HttpError && error.status === 403
          ? "当前角色没有提交任务的权限。"
          : error instanceof HttpError && error.status === 409
            ? "Agent 配置或任务提交发生冲突，请核对后重试。"
            : "提交未确认，可以保留当前内容重试。";
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="standard-page tasks-page">
    <PageHeading
      title="任务中心"
      description="提交后台任务，查看执行进度和结果。"
    >
      <el-button
        :disabled="auth.mode !== 'api'"
        :icon="RefreshCw"
        @click="tasks.loadList(filter || undefined)"
        >刷新</el-button
      >
      <el-button v-if="canSubmit" type="primary" :icon="Plus" @click="create"
        >新建任务</el-button
      >
    </PageHeading>
    <section class="surface task-list" aria-label="后台任务列表">
      <div class="section-heading">
        <h2>我的任务</h2>
        <label v-if="auth.mode === 'api'" class="task-filter">
          <span>状态</span>
          <select v-model="filter" aria-label="状态">
            <option value="">全部</option>
            <option
              v-for="[value, label] in statusOptions"
              :key="value"
              :value="value"
            >
              {{ label }}
            </option>
          </select>
        </label>
      </div>

      <p
        v-if="auth.mode === 'api' && tasks.submissionsPaused"
        class="task-list-note"
        role="status"
      >
        任务提交与手动重试已暂停。仍可查看和取消已有任务。
      </p>

      <p v-if="auth.mode === 'demo'" class="task-list-note">
        登录接口模式后可提交和查看后台任务。
      </p>
      <p
        v-else-if="tasks.listError && !tasks.items.length"
        class="task-list-note"
        role="alert"
      >
        {{ tasks.listError }}
      </p>
      <p
        v-else-if="tasks.listLoading && !tasks.items.length"
        class="task-list-note"
        role="status"
      >
        正在加载任务…
      </p>
      <div v-else-if="!tasks.items.length" class="task-empty">
        <ListTodo :size="22" />
        <p>{{ filter ? "没有符合状态的任务" : "还没有后台任务" }}</p>
        <el-button
          v-if="!filter && canSubmit"
          text
          type="primary"
          @click="create"
          >提交第一个任务</el-button
        >
      </div>
      <template v-else>
        <div class="task-list-label task-list-row" aria-hidden="true">
          <span>任务</span><span>Agent</span><span>状态</span
          ><span>尝试次数</span><span>提交时间</span><span></span>
        </div>
        <RouterLink
          v-for="task in tasks.items"
          :key="task.task_id"
          :to="{ name: 'task-detail', params: { taskId: task.task_id } }"
          class="task-list-row task-link"
        >
          <strong>{{ task.title }}</strong>
          <span class="task-agent">{{
            agentNames.get(task.agent_id) ?? "Agent"
          }}</span>
          <span><TaskStatusBadge :status="task.status" /></span>
          <span class="task-generation">{{ task.generation }} 次</span>
          <time :datetime="task.created_at">{{
            taskTime(task.created_at)
          }}</time>
          <ArrowRight :size="15" aria-hidden="true" />
        </RouterLink>
        <p v-if="tasks.listError" class="task-list-note" role="alert">
          {{ tasks.listError }}
        </p>
        <div v-if="tasks.nextCursor" class="task-more">
          <el-button
            :loading="tasks.listLoading"
            @click="tasks.loadList(filter || undefined, true)"
            >加载更多</el-button
          >
        </div>
      </template>
    </section>

    <el-dialog
      v-model="dialog"
      title="新建后台任务"
      width="520px"
      :close-on-click-modal="!submitting"
      :close-on-press-escape="!submitting"
      :show-close="!submitting"
    >
      <form id="task-form" class="task-form" @submit.prevent="submit">
        <label
          >Agent
          <select v-model="agentId" aria-label="Agent" :disabled="submitting">
            <option value="" disabled>请选择 Agent</option>
            <option v-for="agent in agents" :key="agent.id" :value="agent.id">
              {{ agent.name }}
            </option>
          </select>
        </label>
        <p v-if="!agents.length" class="form-note">
          请先在 Agent 管理中启用已配置模型的 Agent。
        </p>
        <label v-if="tasks.workflows.length || workflowKey">
          执行方式
          <select v-model="workflowKey" :disabled="submitting">
            <option value="">普通 Agent 任务</option>
            <option
              v-for="workflow in tasks.workflows"
              :key="`${workflow.workflow_id}:${workflow.version}`"
              :value="`${workflow.workflow_id}:${workflow.version}`"
            >
              {{ workflowLabel(workflow) }}
            </option>
          </select>
        </label>
        <label
          >{{
            research ? "研究主题" : selectedWorkflow ? "分析主题" : "任务内容"
          }}
          <textarea
            v-model="prompt"
            rows="5"
            :maxlength="selectedWorkflow ? 4000 : 20000"
            :disabled="submitting"
            :placeholder="
              research
                ? '例如：比较 Atlas v1.4 正式批量导入规范和旧培训记录的每批行数上限，并列出原文依据。可分别搜索「正式接口限制」和「培训讲义」。'
                : selectedWorkflow
                  ? '输入要分析的主题'
                  : '描述你希望 Agent 完成的任务'
            "
          ></textarea>
        </label>
        <p v-if="research" class="form-note">
          选择已绑定企业知识源的
          Agent。报告将标明已核验引用、资料冲突及证据缺口。
        </p>
        <p v-if="submitError" class="form-error" role="alert">
          {{ submitError }}
        </p>
      </form>
      <template #footer>
        <el-button :disabled="submitting" @click="dialog = false"
          >取消</el-button
        >
        <el-button
          native-type="submit"
          form="task-form"
          type="primary"
          :loading="submitting"
          :disabled="!agentId || !prompt.trim()"
          >提交任务</el-button
        >
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.task-list .section-heading {
  padding-bottom: 20px;
}
.task-list h2 {
  margin: 0;
  font-size: 15px;
}
.task-filter {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.task-filter select,
.task-form select,
.task-form textarea {
  font: inherit;
  color: inherit;
  background: #fff;
  border: 1px solid #dce3ee;
  border-radius: 6px;
  padding: 8px 10px;
}
.task-list-row {
  display: grid;
  grid-template-columns:
    minmax(150px, 2fr) minmax(78px, 1fr) 90px 80px minmax(130px, 0.8fr)
    15px;
  align-items: center;
  gap: 15px;
  padding: 15px 25px;
  font-size: 13px;
}
.task-list-label {
  font-size: 12px;
  color: #5e6d82;
  background: #f6f8fc;
}
.task-link {
  color: #526176;
  border-bottom: 1px solid #edf0f6;
  text-decoration: none;
  min-height: 61px;
}
.task-link:hover,
.task-link:focus-visible {
  background: #f5f8fe;
  color: #2c50a1;
}
.task-link:last-child {
  border-bottom: 0;
}
.task-link strong,
.task-agent {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-link strong {
  color: #203052;
  font-weight: 600;
}
.task-empty {
  padding: 48px 24px;
  display: grid;
  justify-items: center;
  color: #63738d;
}
.task-empty p {
  margin: 10px 0 4px;
}
.task-list-note,
.task-more {
  padding: 12px 25px;
  color: #526176;
}
.task-more {
  display: flex;
  justify-content: center;
}
.task-form {
  display: grid;
  gap: 16px;
}
.task-form label {
  display: grid;
  gap: 7px;
  font-weight: 550;
}
.task-form textarea {
  resize: vertical;
}
.task-form p {
  margin: 0;
}
.form-note {
  color: #5e6d82;
}
.form-error {
  color: #a2454f;
}
@media (max-width: 1000px) {
  .task-list-row {
    grid-template-columns:
      minmax(120px, 2fr) minmax(72px, 1fr) 84px minmax(125px, 0.8fr)
      15px;
  }
  .task-generation,
  .task-list-label > :nth-child(4) {
    display: none;
  }
}
@media (max-width: 720px) {
  .task-list-row {
    padding: 12px 16px;
    grid-template-columns: minmax(0, 1fr) auto 15px;
    gap: 10px;
  }
  .task-agent,
  .task-link time,
  .task-list-label {
    display: none;
  }
}
</style>
