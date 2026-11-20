<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Activity,
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronDown,
  Copy,
  FileText,
  LayoutPanelLeft,
  MoreHorizontal,
  Paperclip,
  Plus,
  Sparkles,
  Square,
  Terminal,
  X,
  CircleCheck,
  LoaderCircle,
  ShieldCheck,
  Code2,
  ChartNoAxesCombined,
  Feather,
} from "lucide-vue-next";
import AgentIcon from "@/components/AgentIcon.vue";
import MarkdownContent from "@/components/MarkdownContent.vue";
import ToolTimeline from "@/components/ToolTimeline.vue";
import HarnessPanel from "@/components/HarnessPanel.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { downloadText, timeOf } from "@/utils/format";
const store = useWorkspaceStore(),
  auth = useAuthStore(),
  router = useRouter();
const draft = ref(""),
  panelOpen = ref(true),
  scrollEl = ref<HTMLElement>(),
  fileInput = ref<HTMLInputElement>(),
  attachments = ref<Array<{ name: string; text: string }>>([]);
const autoScroll = ref(true),
  agentChoice = ref(""),
  copied = ref(""),
  currentTime = ref(Date.now());
const timer = setInterval(() => {
  currentTime.value = Date.now();
}, 1000);
onBeforeUnmount(() => clearInterval(timer));
const session = computed(() => store.activeSession);
const agent = computed(
  () =>
    store.agents.find((a) => a.id === session.value?.agentId) ||
    store.enabledAgents.find((a) => a.id === agentChoice.value) ||
    store.enabledAgents[0],
);
const model = computed(() =>
  store.models.find((m) => m.id === agent.value?.modelConfigId),
);
const latest = computed(() =>
  [...(session.value?.messages || [])]
    .reverse()
    .find((m) => m.role === "assistant"),
);
const isCurrentStreaming = computed(
  () => !!session.value && store.busySessionId === session.value.id,
);
const elapsed = computed(() =>
  latest.value && isCurrentStreaming.value
    ? Math.max(
        0,
        Math.floor(
          (currentTime.value - new Date(latest.value.createdAt).getTime()) /
            1000,
        ),
      )
    : null,
);
const suggestions = [
  {
    title: "梳理项目架构",
    text: "帮我梳理项目架构，并给出下一阶段的实施建议。",
    icon: Code2,
  },
  {
    title: "发现数据洞察",
    text: "我想分析一份业务数据，请先帮我规划分析思路。",
    icon: ChartNoAxesCombined,
  },
  {
    title: "整理灵感与文字",
    text: "帮我把零散的项目想法整理成一份清晰的行动计划。",
    icon: Feather,
  },
];
watch(
  () => store.activeId,
  () => {
    draft.value = "";
    attachments.value = [];
    autoScroll.value = true;
    void scrollBottom();
  },
);
watch(
  () => [
    session.value?.messages.length,
    latest.value?.content,
    latest.value?.tools.map((t) => t.status).join(","),
  ],
  () => {
    if (autoScroll.value) void scrollBottom();
  },
);
async function scrollBottom() {
  await nextTick();
  if (scrollEl.value) scrollEl.value.scrollTop = scrollEl.value.scrollHeight;
}
function onScroll() {
  const el = scrollEl.value;
  if (el)
    autoScroll.value = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
}
async function send(text = draft.value) {
  if (store.streaming) return;
  const visible =
    text.trim() || (attachments.value.length ? "请分析以下附件。" : "");
  if (!visible) return;
  const payload =
    visible +
    attachments.value
      .map((file) => `\n\n附件（${file.name}）：\n${file.text}`)
      .join("");
  if (payload.length > 20000)
    return ElMessage.warning(
      "消息与附件总长度不能超过 20000 字符，请精简后重试。",
    );
  const files = [...attachments.value];
  const names = files.map((f) => f.name);
  try {
    if (!session.value) await store.createSession(agent.value?.id);
    draft.value = "";
    attachments.value = [];
    autoScroll.value = true;
    await store.send(payload, names, visible);
  } catch (error) {
    draft.value = visible;
    attachments.value = files;
    ElMessage.error((error as Error).message);
  }
}
function keydown(event: KeyboardEvent) {
  if (
    event.key === "Enter" &&
    !event.shiftKey &&
    !event.isComposing &&
    event.keyCode !== 229
  ) {
    event.preventDefault();
    void send();
  }
}
async function attach(event: Event) {
  const input = event.target as HTMLInputElement;
  for (const file of Array.from(input.files || [])) {
    if (!/\.(txt|md|csv)$/i.test(file.name) || file.size > 64 * 1024) {
      ElMessage.warning("请选择 64 KB 以内的 TXT、Markdown 或 CSV 文本文件。");
      continue;
    }
    if (attachments.value.length >= 3) {
      ElMessage.warning("每次最多添加 3 个文本附件。");
      break;
    }
    try {
      const text = await file.text();
      if (text.includes("\u0000")) throw new Error();
      attachments.value.push({ name: file.name, text });
    } catch {
      ElMessage.error("无法读取该文本文件。");
    }
  }
  input.value = "";
}
async function copy(id: string, text: string) {
  try {
    await navigator.clipboard.writeText(text);
    copied.value = id;
    setTimeout(() => {
      copied.value = "";
    }, 1500);
  } catch {
    ElMessage.warning("无法访问剪贴板，请手动选择文本复制。");
  }
}
async function sessionAction(command: string) {
  if (!session.value) return;
  try {
    if (command === "rename") {
      const { value } = await ElMessageBox.prompt(
        "为这个会话起一个新名字",
        "重命名会话",
        {
          inputValue: session.value.title,
          inputPattern: /^.{1,80}$/,
          inputErrorMessage: "名称需为 1–80 个字符",
          confirmButtonText: "保存",
          cancelButtonText: "取消",
        },
      );
      await store.updateSession(session.value.id, { title: value.trim() });
      ElMessage.success("会话名称已更新");
    } else if (command === "export") {
      downloadText(
        `${session.value.title}.md`,
        session.value.messages
          .map(
            (m) =>
              `## ${m.role === "user" ? "你" : agent.value?.name || "Agent"}\n\n${m.content}`,
          )
          .join("\n\n"),
      );
      ElMessage.success("会话已导出");
    } else if (command === "archive") {
      await store.updateSession(session.value.id, { archived: true });
      ElMessage.success("会话已归档");
    } else if (command === "new") await store.createSession(agent.value?.id);
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  }
}
async function chooseAgent(id: string) {
  try {
    await store.createSession(id);
    agentChoice.value = id;
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
</script>
<template>
  <div class="workbench">
    <div class="workbench-main">
      <div class="chat-toolbar">
        <div class="agent-picker">
          <AgentIcon :kind="agent?.icon" /><el-dropdown
            trigger="click"
            @command="chooseAgent"
            ><button class="agent-select">
              <strong>{{ agent?.name || "选择你的 Agent" }}</strong><ChevronDown
                :size="14"
              /></button
            ><template #dropdown
              ><el-dropdown-menu
                ><el-dropdown-item
                  v-for="item in store.enabledAgents"
                  :key="item.id"
                  :command="item.id"
                  ><AgentIcon :kind="item.icon" size="small" />{{
                    item.name
                  }}</el-dropdown-item
                ></el-dropdown-menu
              ></template
            ></el-dropdown
          ><span class="chat-agent-meta"
            >{{ model?.model || "运行时默认模型" }}<span>·</span
            ><span class="available-dot"></span
            >{{ auth.mode === "demo" ? "演示就绪" : "已选择" }}</span
          >
        </div>
        <div class="chat-toolbar-actions">
          <el-tooltip content="新建会话"
            ><button
              class="icon-button"
              aria-label="新建当前 Agent 会话"
              @click="sessionAction('new')"
            >
              <Plus :size="19" /></button></el-tooltip
          ><el-tooltip content="运行概览"
            ><button
              :class="['icon-button', { active: panelOpen }]"
              aria-label="切换运行概览"
              @click="panelOpen = !panelOpen"
            >
              <LayoutPanelLeft :size="19" /></button></el-tooltip
          ><el-dropdown trigger="click" @command="sessionAction"
            ><button class="icon-button" aria-label="会话操作">
              <MoreHorizontal :size="20" /></button
            ><template #dropdown
              ><el-dropdown-menu
                ><el-dropdown-item command="rename" :disabled="!session"
                  >重命名会话</el-dropdown-item
                ><el-dropdown-item
                  command="export"
                  :disabled="!session?.messages.length"
                  >导出 Markdown</el-dropdown-item
                ><el-dropdown-item
                  command="archive"
                  :disabled="!session || isCurrentStreaming"
                  >归档会话</el-dropdown-item
                ></el-dropdown-menu
              ></template
            ></el-dropdown
          >
        </div>
      </div>
      <div
        ref="scrollEl"
        class="chat-scroll"
        role="region"
        aria-label="对话内容"
        tabindex="0"
        @scroll="onScroll"
      >
        <div v-if="!session?.messages.length" class="chat-welcome">
          <span class="welcome-spark"
            ><Sparkles :size="29" :stroke-width="1.5" /></span
          ><span class="eyebrow">A LITTLE MORE POSSIBLE</span>
          <h1>让想法，开始发生。</h1>
          <p>提一个问题，探索一个想法，或交给我一项任务。</p>
          <div class="suggestion-grid">
            <button
              v-for="item in suggestions"
              :key="item.title"
              @click="send(item.text)"
              :disabled="store.streaming || !agent"
            >
              <component :is="item.icon" :size="20" /><strong>{{
                item.title
              }}</strong
              ><span>从一个清晰的思路开始<ArrowUpRight :size="14" /></span>
            </button>
          </div>
          <span class="welcome-demo" v-if="auth.mode === 'demo'"
            >当前使用演示回复，不会调用真实模型。</span
          >
        </div>
        <div v-else class="conversation">
          <div class="conversation-divider">
            <span></span><span>今天的探索，从这里开始</span><span></span>
          </div>
          <article
            v-for="message in session.messages"
            :key="message.id"
            :class="['chat-message', message.role]"
          >
            <template v-if="message.role === 'user'"
              ><div class="user-message-content">
                <div class="user-message-bubble">{{ message.content }}</div>
                <div
                  v-if="message.attachments?.length"
                  class="message-attachments"
                >
                  <span v-for="name in message.attachments" :key="name"
                    ><FileText :size="13" />{{ name }}</span
                  >
                </div>
                <div class="message-time">{{ timeOf(message.createdAt) }}</div>
              </div>
              <span class="avatar user-message-avatar">{{
                auth.user?.displayName?.slice(0, 1)
              }}</span></template
            ><template v-else
              ><AgentIcon :kind="agent?.icon" size="small" />
              <div class="assistant-content">
                <div class="assistant-heading">
                  <strong>{{ agent?.name || "Agent" }}</strong><span>AGENT</span
                  ><time>{{ timeOf(message.createdAt) }}</time>
                </div>
                <HarnessPanel
                  :budget="message.budget"
                  :warnings="message.warnings"
                /><ToolTimeline :tools="message.tools" /><MarkdownContent
                  v-if="message.content"
                  :content="message.content"
                />
                <div
                  v-else-if="message.status === 'streaming'"
                  class="thinking"
                >
                  <span></span><span></span><span></span
                  ><span>正在准备回答</span>
                </div>
                <div
                  v-if="message.error"
                  :class="['message-error', message.status]"
                >
                  <Square v-if="message.status === 'cancelled'" :size="12" />{{
                    message.error
                  }}
                </div>
                <div
                  v-if="message.status !== 'streaming'"
                  class="message-actions"
                >
                  <button
                    class="icon-button"
                    :aria-label="'复制回答 ' + message.id"
                    @click="copy(message.id, message.content)"
                  >
                    <Check v-if="copied === message.id" :size="14" /><Copy
                      v-else
                      :size="14"
                    /></button
                  ><span>{{
                    message.status === "completed"
                      ? "回答完成"
                      : message.status === "cancelled"
                        ? "已停止"
                        : "执行失败"
                  }}</span
                  ><span
                    v-if="message.usage?.total_tokens"
                    class="message-token"
                    >{{
                      message.usage.total_tokens.toLocaleString()
                    }}
                    tokens</span
                  >
                </div>
                <span v-else class="streaming-cursor"></span></div
            ></template>
          </article>
        </div>
      </div>
      <div class="composer-wrap">
        <div v-if="session?.archived" class="other-session-running">
          <span>这个会话已归档，可继续查看历史内容。</span
          ><button
            class="text-button"
            @click="store.updateSession(session.id, { archived: false })"
          >
            恢复会话
          </button>
        </div>
        <div v-if="store.preparing" class="other-session-running">
          <LoaderCircle :size="14" class="spin" /><span
            >正在准备会话，请稍候</span
          >
        </div>
        <div
          v-if="store.busySessionId && !isCurrentStreaming"
          class="other-session-running"
        >
          <LoaderCircle :size="14" class="spin" /><span
            >另一个会话正在生成回答</span
          ><button
            class="text-button"
            @click="store.selectSession(store.busySessionId)"
          >
            前往查看
          </button>
        </div>
        <div :class="['composer', { 'composer-busy': isCurrentStreaming }]">
          <div v-if="attachments.length" class="attachment-chips">
            <span v-for="(file, index) in attachments" :key="index"
              ><FileText :size="14" />{{ file.name
              }}<button
                aria-label="移除附件"
                @click="attachments.splice(index, 1)"
              >
                <X :size="12" /></button
            ></span>
          </div>
          <textarea
            v-model="draft"
            aria-label="消息输入框"
            :disabled="session?.archived || store.loading || !store.initialized"
            placeholder="输入你的任务或问题，让我们一起开始…"
            :maxlength="20000"
            rows="2"
            @keydown="keydown"
          ></textarea>
          <div class="composer-bottom">
            <div class="composer-tools">
              <el-tooltip content="添加 TXT / MD / CSV 文本，作为消息发送"
                ><button
                  class="icon-button"
                  aria-label="添加文本附件"
                  @click="fileInput?.click()"
                  :disabled="store.streaming || session?.archived"
                >
                  <Paperclip :size="19" /></button></el-tooltip
              ><input
                ref="fileInput"
                type="file"
                accept=".txt,.md,.csv"
                multiple
                hidden
                @change="attach"
              /><span class="composer-agent"
                ><span class="small-dot"></span
                >{{ agent?.name || "选择 Agent" }}</span
              >
            </div>
            <div class="composer-send">
              <span class="keyboard-hint">{{
                isCurrentStreaming
                  ? "正在生成回答"
                  : "Enter 发送 · Shift + Enter 换行"
              }}</span><button
                v-if="isCurrentStreaming"
                class="send-button stop-button"
                aria-label="停止生成"
                @click="store.stop()"
              >
                <Square :size="16" fill="currentColor" /></button
              ><button
                v-else
                class="send-button"
                aria-label="发送消息"
                :disabled="
                  store.streaming ||
                  store.loading ||
                  !store.initialized ||
                  (!draft.trim() && !attachments.length) ||
                  session?.archived ||
                  !agent
                "
                @click="send()"
              >
                <ArrowUp :size="21" />
              </button>
            </div>
          </div>
        </div>
        <p class="composer-caption">
          {{
            auth.mode === "demo"
              ? store.saveLocally
                ? "演示空间 · 演示会话与配置保存在当前浏览器"
                : "演示空间 · 模拟回复，数据仅在当前页面保留"
              : "专注当下，让每一个想法都有回响"
          }}
        </p>
      </div>
    </div>
    <aside v-if="panelOpen" class="run-panel">
      <div class="run-panel-heading">
        <span><Activity :size="16" />运行概览</span
        ><button
          class="icon-button"
          aria-label="关闭运行概览"
          @click="panelOpen = false"
        >
          <X :size="16" />
        </button>
      </div>
      <div class="run-agent-summary">
        <AgentIcon :kind="agent?.icon" />
        <div>
          <strong>{{ agent?.name || "暂无 Agent" }}</strong><span>{{
            agent?.category || "选择 Agent 开始"
          }}</span>
        </div>
      </div>
      <div
        :class="[
          'run-status-card',
          latest?.status,
          { running: isCurrentStreaming },
        ]"
      >
        <span>{{
          isCurrentStreaming
            ? "任务正在进行"
            : latest?.status === "failed"
              ? "任务执行失败"
              : latest?.status === "cancelled"
                ? "生成已停止"
                : latest
                  ? "任务已完成"
                  : "准备就绪"
        }}</span><LoaderCircle
          v-if="isCurrentStreaming"
          :size="17"
          class="spin"
        /><X v-else-if="latest?.status === 'failed'" :size="17" /><Square
          v-else-if="latest?.status === 'cancelled'"
          :size="17"
        /><CircleCheck v-else :size="17" />
      </div>
      <div class="run-details">
        <div>
          <span>运行模式</span
          ><strong>{{ auth.mode === "demo" ? "演示运行" : "后端服务" }}</strong>
        </div>
        <div>
          <span>模型</span><strong>{{ model?.model || "默认配置" }}</strong>
        </div>
        <div>
          <span>{{
            latest?.budget ? "实际工具调用" : "过程记录"
          }}</span><strong>{{
            latest?.budget
              ? latest.budget.tool_calls + " 次"
              : latest?.tools.length
                ? latest.tools.length + " 条请求记录"
                : "未保留过程记录"
          }}</strong>
        </div>
        <div v-if="elapsed !== null">
          <span>已用时间</span><strong>{{ elapsed }} 秒</strong>
        </div>
        <div v-if="latest?.usage?.total_tokens">
          <span>Token 用量</span
          ><strong>{{ latest.usage.total_tokens.toLocaleString() }}</strong>
        </div>
      </div>
      <div class="panel-section-label">执行流程</div>
      <div class="execution-steps">
        <div :class="['execution-step', { done: !!latest }]">
          <span class="step-symbol"
            ><Check v-if="latest" :size="12" /><span v-else>1</span></span
          >
          <div>
            <strong>接收任务</strong>
            <p>{{ latest ? "任务已进入执行流程" : "等待你的下一项任务" }}</p>
          </div>
        </div>
        <div
          :class="[
            'execution-step',
            {
              done:
                latest?.tools.length &&
                latest.tools.every((t) => t.status === 'completed'),
            },
          ]"
        >
          <span class="step-symbol"><Terminal :size="12" /></span>
          <div>
            <strong>工具协作</strong>
            <p>
              {{
                latest?.tools.length
                  ? `完成 ${latest.tools.filter((t) => t.status === "completed").length} · 拦截 ${latest.tools.filter((t) => t.status === "blocked").length} · 失败 ${latest.tools.filter((t) => t.status === "failed").length}`
                  : "按需调用可用工具"
              }}
            </p>
          </div>
        </div>
        <div
          :class="[
            'execution-step',
            {
              done: latest?.status === 'completed',
              active: isCurrentStreaming,
            },
          ]"
        >
          <span class="step-symbol"
            ><LoaderCircle
              v-if="isCurrentStreaming"
              :size="12"
              class="spin"
            /><Check
              v-else-if="latest?.status === 'completed'"
              :size="12"
            /><span v-else>3</span></span
          >
          <div>
            <strong>生成回答</strong>
            <p>
              {{
                isCurrentStreaming
                  ? "内容正在逐步呈现"
                  : latest?.status === "completed"
                    ? "回答已完整呈现"
                    : latest?.status === "cancelled"
                      ? "已按你的请求停止"
                      : "组织信息，清晰表达"
              }}
            </p>
          </div>
        </div>
      </div>
      <div class="run-panel-bottom">
        <ShieldCheck :size="19" /><strong>清晰可见，安心专注</strong>
        <p>这里只展示回答与工具状态，内部推理和工具凭据不会显示。</p>
        <router-link to="/agents"
          >管理我的 Agent <ArrowUpRight :size="13"
        /></router-link>
      </div>
    </aside>
  </div>
</template>
<style scoped>
.run-status-card.failed {
  background: #fff2f2;
  color: #a2525b;
  border-color: #edcdd0;
}
.run-status-card.cancelled {
  background: #f3f4f6;
  color: #69747c;
  border-color: #dce0e4;
}
</style>
