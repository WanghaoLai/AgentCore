<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { RouterLink, useRoute } from "vue-router";
import {
  ArrowLeft,
  Copy,
  Download,
  RefreshCw,
  RotateCcw,
  Square,
} from "lucide-vue-next";
import { ElMessage, ElMessageBox } from "element-plus";
import { downloadTaskArtifact, getTaskArtifacts } from "@/api/tasks";
import MarkdownContent from "@/components/MarkdownContent.vue";
import PageHeading from "@/components/PageHeading.vue";
import TaskStatusBadge from "@/components/TaskStatusBadge.vue";
import ToolTimeline from "@/components/ToolTimeline.vue";
import { useAuthStore } from "@/stores/auth";
import { useTasksStore } from "@/stores/tasks";
import { useWorkspaceStore } from "@/stores/workspace";
import type { TaskArtifact, TaskRun, ToolCall, WorkflowStep } from "@/types";
import {
  isResearchWorkflow,
  taskReason,
  taskTime,
  workflowLabel,
  workflowStepLabel,
} from "@/utils/tasks";

const auth = useAuthStore(),
  tasks = useTasksStore(),
  workspace = useWorkspaceStore(),
  route = useRoute();
const selectedGeneration = ref<number | null>(null);
const task = computed(() => tasks.detail);
const research = computed(() => isResearchWorkflow(task.value?.workflow));
const artifactTask = computed(() =>
  task.value?.workflow && task.value.status === "succeeded"
    ? task.value.task_id
    : null,
);
const artifacts = ref<TaskArtifact[]>([]);
const artifactError = ref(false);
const downloading = ref<string | null>(null);
let artifactScope: AbortSignal | undefined;
const agent = computed(
  () =>
    workspace.agents.find((item) => item.id === task.value?.agent_id)?.name ||
    "Agent",
);
const selectedRun = computed(() =>
  task.value?.runs.find(
    (item) =>
      item.generation === (selectedGeneration.value ?? task.value?.generation),
  ),
);
const workflowSteps = computed(
  () =>
    task.value?.steps?.filter(
      (step) => step.run_id === selectedRun.value?.id,
    ) ?? [],
);
const stepStates: Record<WorkflowStep["state"], string> = {
  pending: "待执行",
  running: "执行中",
  succeeded: "已提交",
  failed: "失败",
  interrupted: "已中断",
};
const visiblePrompt = computed(
  () => tasks.messages.find((message) => message.role === "user")?.content,
);
const reply = computed(
  () =>
    tasks.messages.find(
      (message) =>
        message.role === "assistant" && message.status === "completed",
    )?.content,
);
const liveOutput = computed(() =>
  tasks.outputGeneration === task.value?.generation ? tasks.output : "",
);
const canCancel = computed(
  () =>
    auth.canConfigure &&
    (task.value?.status === "queued" || task.value?.status === "running"),
);
const checkpointNames: Record<string, string> = {
  input_ready: "输入就绪",
  external_start_possible: "外部调用已准入",
  tool_boundary: "工具执行凭据已提交",
  result_committed: "最终结果已提交",
};
const activityNames: Record<string, string> = {
  "task.submitted": "任务已提交",
  "task.claimed": "Worker 已领取",
  "task.cancellation_requested": "已请求取消",
  "task.timeout_requested": "已请求超时停止",
  "task.retry_queued": "后继 Run 已排队",
  "task.needs_review": "执行需要核对",
  "task.native_turn_persisted": "原生会话已保存",
  "task.succeeded": "最终结果已提交",
  "task.failed": "执行失败",
  "task.timed_out": "任务超时",
  "task.cancelled": "任务已取消",
  "task.review_closed": "核对已结束",
  "task.workflow_submitted": "工作流已提交",
  "task.workflow_recovery_queued": "工作流恢复已排队",
  "task.step_started": "步骤开始",
  "task.step_succeeded": "步骤结果已提交",
  "task.step_failed": "步骤失败",
  "task.step_interrupted": "步骤中断",
  "task.step_reused": "复用已提交步骤",
};
const activity = computed(() =>
  tasks.activity
    .filter((event) => activityNames[event.type])
    .slice()
    .reverse(),
);
const receiptStates: Record<
  TaskRun["tool_executions"][number]["state"],
  ToolCall["status"]
> = {
  started: "running",
  succeeded: "completed",
  failed_known_no_effect: "no_effect",
  unknown: "unknown",
};
const receipts = computed<ToolCall[]>(() =>
  (selectedRun.value?.tool_executions ?? []).map((item) => ({
    id: item.id,
    receiptId: item.id,
    name: item.capability_id,
    status: receiptStates[item.state],
    startedAt: item.started_at,
    finishedAt: item.finished_at ?? undefined,
  })),
);

function reload() {
  if (auth.mode === "api" && auth.authenticated)
    void tasks.openTask(String(route.params.taskId));
}
watch(
  () => [route.params.taskId, auth.mode, auth.user?.id, auth.user?.tenantId],
  () => {
    selectedGeneration.value = null;
    tasks.closeDetail();
    reload();
  },
  { immediate: true },
);
onBeforeUnmount(tasks.closeDetail);

watch(artifactTask, async (taskId, _, cleanup) => {
  artifacts.value = [];
  artifactError.value = false;
  downloading.value = null;
  if (!taskId) return;
  const request = new AbortController();
  artifactScope = request.signal;
  cleanup(() => request.abort());
  try {
    const items = await getTaskArtifacts(taskId, request.signal);
    if (!request.signal.aborted) artifacts.value = items;
  } catch {
    if (!request.signal.aborted) artifactError.value = true;
  }
});

async function download(artifact: TaskArtifact) {
  const taskId = artifactTask.value;
  const signal = artifactScope;
  if (!taskId || !signal || signal.aborted || downloading.value) return;
  downloading.value = artifact.id;
  try {
    const blob = await downloadTaskArtifact(taskId, artifact.id, signal);
    if (signal.aborted) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = artifact.filename;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch {
    if (!signal.aborted) ElMessage.error("产物下载失败，请重新加载任务详情。");
  } finally {
    if (!signal.aborted) downloading.value = null;
  }
}

async function cancel() {
  const target = task.value;
  if (!target) return;
  try {
    await ElMessageBox.confirm(
      "任务将停止后续执行。已经发生的外部效果仍需核对。",
      "取消当前任务",
      {
        confirmButtonText: "确认取消",
        cancelButtonText: "继续运行",
        type: "warning",
      },
    );
  } catch {
    return;
  }
  if (
    task.value?.task_id === target.task_id &&
    task.value.generation === target.generation
  )
    await tasks.act("cancel");
}

async function closeReview() {
  const target = task.value;
  if (!target) return;
  try {
    await ElMessageBox.confirm(
      "关闭后，这次核对将结束，任务无法重试。既有执行证据会保留，外部影响仍可能未知。",
      "结束人工核对",
      {
        confirmButtonText: "确认结束",
        cancelButtonText: "返回",
        type: "warning",
      },
    );
  } catch {
    return;
  }
  if (
    task.value?.task_id === target.task_id &&
    task.value.generation === target.generation &&
    task.value.close_review_available
  )
    await tasks.act("review/close");
}

async function copyTrace(trace: string) {
  try {
    await navigator.clipboard.writeText(trace);
    ElMessage.success("已复制 Trace ID");
  } catch {
    ElMessage.error("复制失败，可选中 Trace ID 后复制。");
  }
}
</script>

<template>
  <div class="standard-page task-detail-page">
    <RouterLink to="/tasks" class="back"
      ><ArrowLeft :size="16" />任务中心</RouterLink
    >
    <PageHeading
      :title="research ? '企业知识研究' : task?.title || '执行详情'"
      :description="task ? agent : '查看后台任务的执行记录。'"
    >
      <el-button v-if="auth.mode === 'api'" :icon="RefreshCw" @click="reload"
        >重新加载</el-button
      >
      <el-button
        v-if="canCancel"
        type="danger"
        plain
        :loading="tasks.acting"
        :icon="Square"
        @click="cancel"
        >取消任务</el-button
      >
      <el-button
        v-if="task?.retry_available && auth.canConfigure"
        type="primary"
        :loading="tasks.acting"
        :icon="RotateCcw"
        @click="tasks.act('retry')"
        >{{ task.workflow ? "安全恢复" : "安全重试" }}</el-button
      >
      <el-button
        v-if="task?.close_review_available && auth.canConfigure"
        :loading="tasks.acting"
        @click="closeReview"
        >结束人工核对</el-button
      >
    </PageHeading>
    <p v-if="auth.mode === 'demo'" class="surface task-feedback">
      登录接口模式后可查看后台任务。
    </p>
    <p v-else-if="tasks.viewing" class="surface task-feedback" role="status">
      正在加载执行详情…
    </p>
    <p v-else-if="tasks.detailError" class="surface task-feedback" role="alert">
      {{ tasks.detailError }}
    </p>
    <template v-else-if="task">
      <div
        v-if="tasks.actionError || tasks.messageError"
        class="surface task-feedback"
        role="alert"
      >
        {{ tasks.actionError || tasks.messageError }}
      </div>
      <div
        v-if="tasks.streamError"
        class="surface task-feedback reconnect"
        role="status"
      >
        <span>{{ tasks.streamError }}</span><el-button
          size="small"
          @click="tasks.reconnect()"
          >重新连接</el-button
        >
      </div>
      <section class="surface task-overview" aria-label="任务状态">
        <div class="task-current">
          <TaskStatusBadge :status="task.status" />
          <span>第 {{ task.generation }} 次 / 最多 {{ task.max_runs }} 次</span>
          <span v-if="task.reason">{{ taskReason(task.reason) }}</span>
        </div>
        <dl class="task-facts">
          <div>
            <dt>提交时间</dt>
            <dd>{{ taskTime(task.created_at) }}</dd>
          </div>
          <div>
            <dt>任务截止</dt>
            <dd>{{ taskTime(task.deadline_at) }}</dd>
          </div>
          <div v-if="task.stop_intent">
            <dt>停止请求</dt>
            <dd>{{ taskReason(task.stop_intent) }}</dd>
          </div>
          <div>
            <dt>Task ID</dt>
            <dd>
              <code>{{ task.task_id }}</code>
            </dd>
          </div>
        </dl>
      </section>
      <section
        v-if="task.workflow && task.budget"
        class="surface task-section"
        aria-labelledby="task-workflow"
      >
        <h2 id="task-workflow">工作流步骤</h2>
        <p class="task-muted">
          {{ workflowLabel(task.workflow) }}
        </p>
        <ol class="task-events">
          <li v-for="step in workflowSteps" :key="step.id">
            <span
              >{{ workflowStepLabel(task.workflow, step.step_id) }}
              <small>{{
                step.source ? "已复用" : stepStates[step.state]
              }}</small></span
            >
            <el-button
              v-if="step.source"
              size="small"
              text
              @click="selectedGeneration = step.source.generation"
              >来源 第 {{ step.source.generation }} 次</el-button
            >
            <button
              v-if="step.trace_id"
              type="button"
              class="icon-button"
              :aria-label="`复制 ${step.step_id} 的 Trace ID`"
              @click="copyTrace(step.trace_id)"
            >
              <Copy :size="15" />
            </button>
          </li>
        </ol>
        <h3>任务级累计预算</h3>
        <dl class="task-facts">
          <div>
            <dt>模型尝试</dt>
            <dd>
              {{ task.budget.model_attempts }} /
              {{ task.budget.max_model_attempts }}
            </dd>
          </div>
          <div>
            <dt>工具调用</dt>
            <dd>
              {{ task.budget.tool_calls }} / {{ task.budget.max_tool_calls }}
            </dd>
          </div>
          <div>
            <dt>已扣 Token</dt>
            <dd>
              {{ task.budget.tokens_charged }} / {{ task.budget.max_tokens }}
            </dd>
          </div>
          <div v-if="task.budget.in_flight || task.budget.unknown">
            <dt>用量回执</dt>
            <dd>
              {{ task.budget.in_flight }} 项待结算 ·
              {{ task.budget.unknown }} 项未知
            </dd>
          </div>
        </dl>
      </section>
      <section
        v-if="task.reviews?.length"
        class="surface task-section"
        aria-labelledby="task-reviews"
      >
        <h2 id="task-reviews">人工核对记录</h2>
        <ul>
          <li v-for="review in task.reviews" :key="review.run_id">
            第 {{ review.generation }} 次执行 ·
            {{ review.decision === "close" ? "结束核对" : "安全重试" }} ·
            <TaskStatusBadge :status="review.result_status" /> ·
            {{ taskTime(review.created_at) }} · 操作者
            <code>{{ review.actor_user_id }}</code>
          </li>
        </ul>
      </section>
      <div class="task-detail-grid">
        <div class="task-left">
          <section class="surface task-section" aria-labelledby="task-output">
            <h2 id="task-output">
              {{ research ? "研究结论摘要" : "任务结果" }}
            </h2>
            <div v-if="visiblePrompt && !task.workflow" class="task-prompt">
              <strong>提交内容</strong>
              <p>{{ visiblePrompt }}</p>
            </div>
            <MarkdownContent
              v-if="task.status === 'succeeded' && reply"
              :content="reply"
            />
            <template v-else-if="liveOutput && task.status !== 'succeeded'">
              <p class="task-muted">执行过程中已收到的内容</p>
              <p v-if="tasks.partialHistory" class="task-muted">
                当前仅显示仍可读取的输出。
              </p>
              <MarkdownContent :content="liveOutput" />
            </template>
            <p v-else class="task-muted">
              {{
                task.status === "succeeded"
                  ? "正在读取已提交的结果。"
                  : "暂无可显示的结果。"
              }}
            </p>
          </section>
          <section
            v-if="artifacts.length || artifactError"
            class="surface task-section"
            aria-labelledby="task-artifacts"
          >
            <h2 id="task-artifacts">交付产物</h2>
            <p v-if="artifactError" class="task-muted" role="alert">
              无法读取交付产物，请重新加载任务详情。
            </p>
            <ul v-else class="task-events artifact-list">
              <li v-for="artifact in artifacts" :key="artifact.id">
                <div>
                  <strong>{{ artifact.filename }}</strong>
                  <small>
                    {{ artifact.format === "json" ? "JSON" : "Markdown" }} ·
                    {{ artifact.size_bytes }} B ·
                    {{ workflowStepLabel(task.workflow, artifact.step_id) }} ·
                    第 {{ artifact.generation }} 次执行
                  </small>
                </div>
                <el-button
                  size="small"
                  :icon="Download"
                  :loading="downloading === artifact.id"
                  :disabled="downloading !== null"
                  :aria-label="`下载 ${artifact.filename}`"
                  @click="download(artifact)"
                  >下载</el-button
                >
              </li>
            </ul>
          </section>
          <section
            v-if="activity.length"
            class="surface task-section"
            aria-labelledby="task-activity"
          >
            <h2 id="task-activity">最近动态</h2>
            <ol class="task-events">
              <li v-for="event in activity" :key="event.seq">
                <span
                  >{{ activityNames[event.type] }}
                  <small>{{
                    event.data.step_id
                      ? workflowStepLabel(task.workflow, event.data.step_id)
                      : `第 ${event.generation} 次`
                  }}</small></span
                >
                <time :datetime="event.created_at">{{
                  taskTime(event.created_at)
                }}</time>
              </li>
            </ol>
          </section>
        </div>
        <section
          class="surface task-section run-panel"
          aria-labelledby="task-runs"
        >
          <h2 id="task-runs">执行记录</h2>
          <label class="run-select"
            >执行次数
            <select
              aria-label="执行次数"
              :value="selectedGeneration ?? task.generation"
              @change="
                selectedGeneration = Number(
                  ($event.target as HTMLSelectElement).value,
                )
              "
            >
              <option
                v-for="run in task.runs"
                :key="run.id"
                :value="run.generation"
              >
                第 {{ run.generation }} 次
              </option>
            </select>
          </label>
          <template v-if="selectedRun">
            <div class="run-current">
              <TaskStatusBadge :status="selectedRun.status" /><span
                v-if="selectedRun.reason"
                >{{ taskReason(selectedRun.reason) }}</span
              >
            </div>
            <dl class="run-facts">
              <div>
                <dt>Run ID</dt>
                <dd>
                  <code>{{ selectedRun.id }}</code>
                </dd>
              </div>
              <div v-if="selectedRun.retry_of_run_id">
                <dt>前次 Run</dt>
                <dd>
                  <code>{{ selectedRun.retry_of_run_id }}</code>
                </dd>
              </div>
              <div v-if="selectedRun.trace_id">
                <dt>Langfuse Trace ID</dt>
                <dd>
                  <code>{{ selectedRun.trace_id }}</code><button
                    type="button"
                    class="icon-button"
                    aria-label="复制 Trace ID"
                    @click="copyTrace(selectedRun.trace_id)"
                  >
                    <Copy :size="15" />
                  </button>
                </dd>
              </div>
              <div>
                <dt>启动</dt>
                <dd>{{ taskTime(selectedRun.started_at) }}</dd>
              </div>
              <div>
                <dt>最后心跳</dt>
                <dd>{{ taskTime(selectedRun.heartbeat_at) }}</dd>
              </div>
              <div>
                <dt>
                  {{ selectedRun.run_deadline_at ? "运行截止" : "排队截止" }}
                </dt>
                <dd>
                  {{
                    taskTime(
                      selectedRun.run_deadline_at ??
                        selectedRun.queue_deadline_at,
                    )
                  }}
                </dd>
              </div>
              <div>
                <dt>结束</dt>
                <dd>{{ taskTime(selectedRun.finished_at) }}</dd>
              </div>
              <div v-if="selectedRun.total_tokens !== null">
                <dt>总 Token</dt>
                <dd>{{ selectedRun.total_tokens }}</dd>
              </div>
            </dl>
            <div v-if="selectedRun.checkpoints.length" class="task-checkpoints">
              <h3>Checkpoint</h3>
              <ul>
                <li
                  v-for="checkpoint in selectedRun.checkpoints"
                  :key="checkpoint.event_id"
                >
                  <span>{{
                    checkpointNames[checkpoint.kind] ?? checkpoint.kind
                  }}</span>
                  <time :datetime="checkpoint.created_at">{{
                    taskTime(checkpoint.created_at)
                  }}</time>
                </li>
              </ul>
            </div>
            <ToolTimeline :key="selectedRun.id" :tools="receipts" />
          </template>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.back {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 10px;
  color: #456092;
  font-size: 13px;
  text-decoration: none;
}
.task-detail-page :deep(.page-heading h1) {
  overflow-wrap: anywhere;
}
.task-overview {
  padding: 20px 24px;
  margin-bottom: 16px;
}
.task-current,
.run-current {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
  color: #53617b;
}
.task-facts,
.run-facts {
  margin: 16px 0 0;
  display: grid;
  gap: 12px;
}
.task-facts {
  grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
}
dt {
  font-size: 12px;
  color: #596a80;
}
dd {
  margin: 4px 0 0;
  color: #23324f;
  font-size: 13px;
  overflow-wrap: anywhere;
}
dd code {
  font-size: 12px;
  overflow-wrap: anywhere;
}
.run-facts dd .icon-button {
  display: inline-flex;
  vertical-align: middle;
}
.task-detail-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(285px, 1fr);
  gap: 16px;
  align-items: start;
}
.task-left {
  min-width: 0;
  display: grid;
  gap: 16px;
}
.task-section {
  padding: 21px 24px;
  overflow-wrap: anywhere;
}
.task-section h2 {
  margin: 0 0 15px;
  font-size: 15px;
}
.task-section h3 {
  margin: 0 0 8px;
  font-size: 13px;
}
.task-prompt {
  padding: 11px 13px;
  margin: 0 0 15px;
  border-radius: 7px;
  background: #f6f8fc;
  color: #3a4a66;
  font-size: 13px;
}
.task-prompt p {
  margin: 6px 0 0;
  white-space: pre-wrap;
}
.task-muted,
.task-feedback {
  color: #526176;
  font-size: 13px;
}
.task-feedback {
  padding: 13px 24px;
  margin: 0 0 14px;
}
.reconnect {
  display: flex;
  align-items: center;
  gap: 10px;
  justify-content: space-between;
}
.run-select {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  color: #48566d;
  font-size: 13px;
  margin-bottom: 13px;
}
.run-select select {
  padding: 6px 9px;
  border: 1px solid #dce3ee;
  border-radius: 6px;
  color: #253b60;
  background: #fff;
}
.task-checkpoints {
  margin: 18px 0 14px;
  border-top: 1px solid #edf0f6;
  padding-top: 14px;
}
.task-events,
.task-checkpoints ul {
  list-style: none;
  padding: 0;
  margin: 0;
}
.task-events li,
.task-checkpoints li {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 10px;
  padding: 8px 0;
  border-bottom: 1px solid #eff1f6;
  color: #364862;
  font-size: 12px;
}
.task-events time,
.task-checkpoints time,
.task-events small {
  color: #596a80;
}
.artifact-list li {
  align-items: center;
}
.artifact-list small {
  display: block;
  margin-top: 3px;
}
.run-panel :deep(.tool-row) {
  flex-wrap: wrap;
}
@media (max-width: 900px) {
  .task-detail-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
