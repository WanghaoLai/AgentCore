<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Plus,
  Search,
  MessageSquare,
  Star,
  MoreHorizontal,
  ArrowUpRight,
  History,
} from "lucide-vue-next";
import PageHeading from "@/components/PageHeading.vue";
import AgentIcon from "@/components/AgentIcon.vue";
import { useWorkspaceStore } from "@/stores/workspace";
import { relativeTime, downloadText } from "@/utils/format";
import type { ChatSession } from "@/types";
const store = useWorkspaceStore(),
  router = useRouter(),
  query = ref(""),
  filter = ref("active"),
  agentFilter = ref("all"),
  page = ref(1);
const pageSize = 8;
const filtered = computed(() =>
  store.sessions
    .filter(
      (s) =>
        (filter.value === "archived" ? s.archived : !s.archived) &&
        (filter.value !== "starred" || s.starred) &&
        (agentFilter.value === "all" || s.agentId === agentFilter.value) &&
        s.title.toLowerCase().includes(query.value.toLowerCase()),
    )
    .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)),
);
const visible = computed(() =>
  filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize),
);
async function start() {
  try {
    await store.createSession();
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function open(session: ChatSession) {
  try {
    await store.selectSession(session.id);
    await router.push("/workbench");
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function star(session: ChatSession) {
  try {
    await store.updateSession(session.id, { starred: !session.starred });
  } catch (error) {
    ElMessage.error((error as Error).message);
  }
}
async function action(command: string, session: ChatSession) {
  try {
    if (command === "rename") {
      const { value } = await ElMessageBox.prompt(
        "为会话设置一个容易找到的名称",
        "重命名会话",
        {
          inputValue: session.title,
          inputPattern: /^.{1,80}$/,
          inputErrorMessage: "名称需为 1–80 个字符",
          confirmButtonText: "保存",
          cancelButtonText: "取消",
        },
      );
      await store.updateSession(session.id, { title: value.trim() });
      ElMessage.success("会话已重命名");
    }
    if (command === "archive") {
      await store.updateSession(session.id, { archived: !session.archived });
      ElMessage.success(session.archived ? "会话已归档" : "会话已恢复");
    }
    if (command === "export") {
      if (!session.messages.length && store.initialized)
        await store.selectSession(session.id);
      downloadText(
        `${session.title}.md`,
        session.messages
          .map(
            (m) => `## ${m.role === "user" ? "你" : "Agent"}\n\n${m.content}`,
          )
          .join("\n\n"),
      );
    }
    if (command === "delete") {
      await ElMessageBox.confirm(
        `确定删除「${session.title}」的会话历史？共享长期记忆和工作区会保留。`,
        "删除会话",
        {
          type: "warning",
          confirmButtonText: "删除",
          cancelButtonText: "取消",
        },
      );
      const status = await store.removeSession(session.id);
      if (status === "completed") ElMessage.success("会话已删除");
      else if (status === "failed")
        ElMessage.warning("清理失败，可以重试删除。");
      else ElMessage.info("已记录删除请求，请稍后重试清理。");
    }
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  }
}
function setFilter(value: string) {
  filter.value = value;
  page.value = 1;
}
</script>
<template>
  <div class="standard-page sessions-page">
    <PageHeading
      eyebrow="EVERY CONVERSATION, A NEW POSSIBILITY"
      title="会话历史"
      description="让每一段思考都有迹可循，随时回到灵感开始的地方。"
      ><el-button type="primary" @click="start"
        ><Plus :size="16" />新建会话</el-button
      ></PageHeading
    >
    <section class="surface">
      <div class="sessions-toolbar">
        <div class="filter-tabs">
          <button
            :class="{ active: filter === 'active' }"
            @click="setFilter('active')"
          >
            全部会话<span>{{
              store.sessions.filter((s) => !s.archived).length
            }}</span></button
          ><button
            :class="{ active: filter === 'starred' }"
            @click="setFilter('starred')"
          >
            <Star :size="14" />已收藏</button
          ><button
            :class="{ active: filter === 'archived' }"
            @click="setFilter('archived')"
          >
            已归档
          </button>
        </div>
        <div class="filter-inputs">
          <el-select
            v-model="agentFilter"
            aria-label="按 Agent 筛选"
            style="width: 165px"
            @change="page = 1"
            ><el-option label="全部 Agent" value="all" /><el-option
              v-for="agent in store.agents"
              :key="agent.id"
              :label="agent.name"
              :value="agent.id" /></el-select
          ><el-input
            v-model="query"
            placeholder="搜索会话名称…"
            clearable
            class="search-input"
            @input="page = 1"
            ><template #prefix><Search :size="16" /></template
          ></el-input>
        </div>
      </div>
      <el-table
        :data="visible"
        class="management-table session-table"
        v-loading="store.loading"
        ><el-table-column label="会话名称" min-width="300"
          ><template #default="{ row }"
            ><div class="session-name-cell">
              <button
                :class="['star-button', { starred: row.starred }]"
                :aria-label="`${row.starred ? '取消收藏' : '收藏'} ${row.title}`"
                :disabled="!!row.deletionStatus"
                @click="star(row)"
              >
                <Star
                  :size="16"
                  :fill="row.starred ? 'currentColor' : 'none'"
                /></button
              ><span class="session-cell-icon"
                ><MessageSquare :size="18" /></span
              ><button
                class="session-title-button"
                :disabled="!!row.deletionStatus"
                @click="open(row)"
              >
                <strong>{{ row.title }}</strong><span>{{
                  row.deletionStatus === "failed"
                    ? "清理失败，可重试"
                    : row.deletionStatus === "pending"
                      ? "等待清理"
                      : row.messages
                          .at(-1)
                          ?.content.slice(0, 55)
                          .replace(/[#*\n]/g, " ") || "开始你的下一段对话"
                }}</span>
              </button>
            </div></template
          ></el-table-column
        ><el-table-column label="Agent" min-width="175"
          ><template #default="{ row }"
            ><div class="session-agent-cell">
              <AgentIcon
                :kind="store.agents.find((a) => a.id === row.agentId)?.icon"
                size="small"
              /><span>{{
                store.agents.find((a) => a.id === row.agentId)?.name || "Agent"
              }}</span>
            </div></template
          ></el-table-column
        ><el-table-column label="消息数" width="90"
          ><template #default="{ row }"
            ><span class="muted">{{
              row.messages.length || "—"
            }}</span></template
          ></el-table-column
        ><el-table-column label="最近更新" width="130"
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
                :aria-label="`打开 ${row.title}`"
                :disabled="!!row.deletionStatus"
                @click="open(row)"
              >
                <ArrowUpRight :size="17" /></button
              ><el-dropdown
                trigger="click"
                @command="(command: string) => action(command, row)"
                ><button
                  class="icon-button"
                  :aria-label="`${row.title} 更多操作`"
                >
                  <MoreHorizontal :size="19" /></button
                ><template #dropdown
                  ><el-dropdown-menu
                    ><el-dropdown-item
                      v-if="!row.deletionStatus"
                      command="rename"
                      >重命名</el-dropdown-item
                    ><el-dropdown-item
                      v-if="!row.deletionStatus"
                      command="export"
                      >导出 Markdown</el-dropdown-item
                    ><el-dropdown-item
                      v-if="!row.deletionStatus"
                      command="archive"
                      >{{
                        row.archived ? "恢复会话" : "归档会话"
                      }}</el-dropdown-item
                    ><el-dropdown-item command="delete" divided>{{
                      row.deletionStatus ? "重试清理" : "删除会话"
                    }}</el-dropdown-item></el-dropdown-menu
                  ></template
                ></el-dropdown
              >
            </div></template
          ></el-table-column
        ><template #empty
          ><el-empty
            :description="
              query
                ? '没有找到相关会话'
                : filter === 'archived'
                  ? '归档的会话会出现在这里'
                  : filter === 'starred'
                    ? '点击会话旁的星标，即可收藏'
                    : '新的探索，从第一段对话开始'
            "
            :image-size="95"
            ><el-button
              v-if="filter === 'active' && !query"
              type="primary"
              @click="start"
              >开始新会话</el-button
            ></el-empty
          ></template
        ></el-table
      >
      <div class="table-footer">
        <span>共 {{ filtered.length }} 个会话</span
        ><el-pagination
          v-if="filtered.length > pageSize"
          v-model:current-page="page"
          :page-size="pageSize"
          :total="filtered.length"
          layout="prev, pager, next"
          small
        />
      </div>
    </section>
    <div class="sessions-note">
      <History :size="15" />这里保存的是用户可见对话；Agent
      的内部上下文由运行时独立维护。
    </div>
  </div>
</template>
