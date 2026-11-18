<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import {
  ArrowUpRight,
  Boxes,
  Database,
  MessageSquare,
  CircleCheck,
  Activity,
  RefreshCw,
  ChevronRight,
  Sparkles,
  ShieldCheck,
} from "lucide-vue-next";
import { ElMessage } from "element-plus";
import PageHeading from "@/components/PageHeading.vue";
import AgentIcon from "@/components/AgentIcon.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { useAuthStore } from "@/stores/auth";
import { checkBackend } from "@/api";
import { relativeTime } from "@/utils/format";
const store = useWorkspaceStore(),
  auth = useAuthStore(),
  router = useRouter();
const backend = ref<boolean | null>(null),
  checking = ref(false);
const completed = computed(() =>
  store.sessions.reduce(
    (n, s) =>
      n +
      s.messages.filter(
        (m) => m.role === "assistant" && m.status === "completed",
      ).length,
    0,
  ),
);
const stats = computed(() => [
  {
    label: "可用 Agent",
    value: store.enabledAgents.length,
    caption: `${store.agents.length} 个已配置`,
    icon: Boxes,
    color: "purple",
  },
  {
    label: "全部会话",
    value: store.sessions.length,
    caption: `${store.sessions.filter((s) => !s.archived).length} 个活跃会话`,
    icon: MessageSquare,
    color: "blue",
  },
  {
    label: "模型配置",
    value: store.models.length,
    caption: `${store.models.filter((m) => m.enabled).length} 个已启用`,
    icon: Database,
    color: "orange",
  },
  {
    label: "已完成对话",
    value: completed.value,
    caption: auth.mode === "demo" ? "包含演示会话" : "当前已加载记录",
    icon: CircleCheck,
    color: "green",
  },
]);
async function health() {
  checking.value = true;
  backend.value = await checkBackend();
  checking.value = false;
}
onMounted(health);
async function start(agentId?: string) {
  try {
    await store.createSession(agentId);
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function open(id: string) {
  try {
    await store.selectSession(id);
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
</script>
<template>
  <div class="standard-page overview-page">
    <PageHeading
      eyebrow="YOUR WORKSPACE, AT A GLANCE"
      title="每个想法，都值得被认真对待。"
      :description="`欢迎回来，${auth.user?.displayName || '开发者'}。这是你的工作空间近况。`"
      ><el-button @click="health" :loading="checking"
        ><RefreshCw :size="15" />刷新状态</el-button
      ></PageHeading
    >
    <div class="overview-hero">
      <div>
        <span class="hero-label"><Sparkles :size="14" />让工作多一点可能</span>
        <h2>从一句话开始，<br />让智能与你并肩。</h2>
        <p>连接你的 Agent，探索问题，拆解任务，创造下一个可能。</p>
        <el-button type="primary" @click="start()"
          >开始新会话<ArrowUpRight :size="16"
        /></el-button>
      </div>
      <div class="hero-graphic" aria-hidden="true">
        <div class="hero-grid"></div>
        <span class="hero-ring ring-one"></span
        ><span class="hero-ring ring-two"></span
        ><span class="hero-orb"
          ><Sparkles :size="37" :stroke-width="1.3" /></span
        ><span class="floating-label label-top"
          ><span class="small-dot"></span>想法已连接</span
        ><span class="floating-label label-bottom"
          ><CircleCheck :size="14" />准备开始下一次探索</span
        >
      </div>
    </div>
    <div class="stat-grid">
      <div v-for="stat in stats" :key="stat.label" class="stat-card">
        <div>
          <span>{{ stat.label }}</span><span :class="['stat-icon', stat.color]"
            ><component :is="stat.icon" :size="19"
          /></span>
        </div>
        <strong>{{ stat.value }}<small>个</small></strong>
        <p>{{ stat.caption }}</p>
      </div>
    </div>
    <div class="overview-columns">
      <section class="surface">
        <div class="section-heading">
          <div>
            <h2>你的 Agent</h2>
            <p>各有所长，为你的工作而来</p>
          </div>
          <router-link to="/agents"
            >查看全部<ChevronRight :size="14"
          /></router-link>
        </div>
        <div class="overview-agent-list">
          <button
            v-for="agent in store.agents.slice(0, 3)"
            :key="agent.id"
            @click="agent.enabled ? start(agent.id) : router.push('/agents')"
          >
            <AgentIcon :kind="agent.icon" />
            <div>
              <strong>{{ agent.name }}</strong><span>{{
                agent.description
              }}</span>
            </div>
            <span :class="['tiny-status', { disabled: !agent.enabled }]"
              ><span></span>{{ agent.enabled ? "已启用" : "已禁用" }}</span
            ><ArrowUpRight :size="16" /></button
          ><el-empty
            v-if="!store.agents.length"
            description="添加你的第一个 Agent"
            :image-size="65"
          />
        </div>
      </section>
      <section class="surface">
        <div class="section-heading">
          <div>
            <h2>最近动态</h2>
            <p>
              {{
                auth.mode === "demo"
                  ? "演示空间内的操作记录"
                  : "当前页面的操作记录"
              }}
            </p>
          </div>
          <Activity :size="19" />
        </div>
        <div class="activity-list">
          <div v-for="item in store.activities.slice(0, 4)" :key="item.id">
            <span class="activity-icon"
              ><MessageSquare v-if="item.kind === 'session'" :size="15" /><Boxes
                v-else-if="item.kind === 'agent'"
                :size="15" /><Database v-else :size="15"
            /></span>
            <div>
              <strong>{{ item.title }}</strong>
              <p>{{ item.detail }}</p>
            </div>
            <time>{{ relativeTime(item.createdAt) }}</time>
          </div>
          <el-empty
            v-if="!store.activities.length"
            description="新的动态将在这里出现"
            :image-size="50"
          />
        </div>
      </section>
    </div>
    <div class="overview-columns">
      <section class="surface">
        <div class="section-heading">
          <div>
            <h2>继续之前的思考</h2>
            <p>每一段对话，都是新的起点</p>
          </div>
          <router-link to="/sessions"
            >会话历史<ChevronRight :size="14"
          /></router-link>
        </div>
        <div class="overview-session-list">
          <button
            v-for="session in store.recentSessions.slice(0, 3)"
            :key="session.id"
            @click="open(session.id)"
          >
            <MessageSquare :size="17" /><strong>{{ session.title }}</strong
            ><time>{{ relativeTime(session.updatedAt) }}</time
            ><ArrowUpRight :size="15" />
          </button>
        </div>
      </section>
      <section class="surface status-surface">
        <div class="section-heading">
          <div>
            <h2>空间状态</h2>
            <p>随时了解你的工作环境</p>
          </div>
          <ShieldCheck :size="20" />
        </div>
        <div class="system-status-row">
          <span>当前模式</span
          ><span class="subtle-tag">{{
            auth.mode === "demo" ? "前端演示" : "后端接口"
          }}</span>
        </div>
        <div class="system-status-row">
          <span>后端服务</span
          ><strong :class="['connection-status', { connected: backend }]"
            ><span></span
            >{{
              checking ? "检查中" : backend === true ? "已连接" : "未连接"
            }}</strong
          >
        </div>
        <div class="system-status-row">
          <span>数据保存</span
          ><strong>{{
            auth.mode === "demo"
              ? store.saveLocally
                ? "当前浏览器"
                : "当前页面内存"
              : "后端服务"
          }}</strong>
        </div>
      </section>
    </div>
  </div>
</template>
