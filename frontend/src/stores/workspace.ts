import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import { agentApi, modelApi, sessionApi } from "@/api";
import { runChat } from "@/api/chat";
import { failureMessage } from "@/chat-stream";
import { demoData, DEFAULT_AGENT_ID } from "@/data/demo";
import { useAuthStore } from "./auth";
import { newId, now } from "@/utils/format";
import type {
  Agent,
  ModelConfig,
  ModelWrite,
  ChatSession,
  ChatMessage,
  ActivityItem,
  RunEvent,
  HarnessBudget,
} from "@/types";
const STORAGE_KEY = "agentcore.demo.workspace.v1";
export const useWorkspaceStore = defineStore("workspace", () => {
  const auth = useAuthStore();
  const agents = ref<Agent[]>([]),
    models = ref<ModelConfig[]>([]),
    sessions = ref<ChatSession[]>([]),
    activities = ref<ActivityItem[]>([]);
  const activeId = ref(""),
    busySessionId = ref(""),
    loading = ref(false),
    loadError = ref(""),
    initialized = ref(false);
  const saveLocally = ref(false);
  let controller: AbortController | null = null;
  let generation = 0;
  const preparing = ref(false);
  function ensureCurrent(expected: number) {
    if (expected !== generation) throw new Error("工作空间已切换，请重试。");
  }
  const activeSession = computed(() =>
    sessions.value.find((s) => s.id === activeId.value && !s.deletionStatus),
  );
  const enabledAgents = computed(() =>
    agents.value.filter(
      (a) =>
        a.enabled &&
        (!a.modelConfigId ||
          models.value.some((m) => m.id === a.modelConfigId && m.enabled)),
    ),
  );
  const recentSessions = computed(() =>
    sessions.value
      .filter((s) => !s.archived && !s.deletionStatus)
      .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))
      .slice(0, 6),
  );
  const streaming = computed(() => !!busySessionId.value || preparing.value);
  function record(kind: ActivityItem["kind"], title: string, detail: string) {
    activities.value.unshift({
      id: newId(),
      kind,
      title,
      detail,
      createdAt: now(),
    });
    activities.value = activities.value.slice(0, 30);
  }
  async function initialize(force = false) {
    if (initialized.value && !force) return;
    loading.value = true;
    loadError.value = "";
    const current = ++generation;
    try {
      if (auth.mode === "demo") {
        let data = demoData();
        try {
          const saved = localStorage.getItem(STORAGE_KEY);
          if (saved) {
            const parsed = JSON.parse(saved);
            if (
              parsed.version === 1 &&
              Array.isArray(parsed.agents) &&
              Array.isArray(parsed.models) &&
              Array.isArray(parsed.sessions) &&
              Array.isArray(parsed.activities)
            ) {
              data = parsed;
              saveLocally.value = true;
            }
          }
        } catch {
          /* Corrupt optional demo data should not block entry. */
        }
        agents.value = data.agents;
        models.value = data.models;
        sessions.value = data.sessions;
        activities.value = data.activities;
        for (const session of sessions.value)
          for (const message of session.messages) {
            if (message.status === "streaming") {
              message.status = "cancelled";
              message.error = "上次连接已结束，可重新发送消息。";
              for (const tool of message.tools)
                if (tool.status === "running" || tool.status === "requested")
                  tool.status = "cancelled";
            }
          }
      } else {
        const [agentList, modelList, sessionList] = await Promise.all([
          agentApi.list(),
          modelApi.list(),
          sessionApi.list(),
        ]);
        if (current !== generation) return;
        agents.value = agentList;
        models.value = modelList;
        sessions.value = sessionList;
      }
      activeId.value =
        sessions.value.find((s) => !s.archived && !s.deletionStatus)?.id || "";
      if (auth.mode === "api" && activeId.value) {
        const messages = await sessionApi.messages(activeId.value);
        if (current !== generation) return;
        const active = activeSession.value;
        if (active) active.messages = messages;
      }
      initialized.value = true;
    } catch (error) {
      if (current === generation)
        loadError.value =
          error instanceof Error ? error.message : "加载失败，请重试。";
    } finally {
      if (current === generation) loading.value = false;
    }
  }
  watch(
    [agents, models, sessions, activities, saveLocally],
    () => {
      if (auth.mode !== "demo" || !initialized.value) return;
      try {
        if (saveLocally.value)
          localStorage.setItem(
            STORAGE_KEY,
            JSON.stringify({
              version: 1,
              agents: agents.value,
              models: models.value,
              sessions: sessions.value,
              activities: activities.value,
            }),
          );
        else localStorage.removeItem(STORAGE_KEY);
      } catch {
        /* Storage quota/private-mode failure must not break a running request. */
      }
    },
    { deep: true },
  );
  function reset() {
    ++generation;
    controller?.abort();
    controller = null;
    busySessionId.value = "";
    preparing.value = false;
    agents.value = [];
    models.value = [];
    sessions.value = [];
    activities.value = [];
    activeId.value = "";
    initialized.value = false;
    loadError.value = "";
    loading.value = false;
  }
  function clearDemo() {
    controller?.abort();
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch {
      /* Optional. */
    }
    saveLocally.value = false;
    reset();
    return initialize();
  }
  async function createSession(
    agentId = enabledAgents.value[0]?.id || DEFAULT_AGENT_ID,
  ) {
    const operationGeneration = generation;
    if (!enabledAgents.value.some((a) => a.id === agentId))
      throw new Error("请先启用一个可用的 Agent 和模型配置。");
    const session: ChatSession =
      auth.mode === "api"
        ? await sessionApi.create(agentId)
        : {
            id: newId(),
            title: "新会话",
            agentId,
            createdAt: now(),
            updatedAt: now(),
            archived: false,
            starred: false,
            messages: [],
          };
    ensureCurrent(operationGeneration);
    sessions.value.unshift(session);
    activeId.value = session.id;
    record(
      "session",
      "创建新会话",
      agents.value.find((a) => a.id === agentId)?.name || "Agent",
    );
    return session;
  }
  async function selectSession(id: string) {
    const operationGeneration = generation;
    const session = sessions.value.find((s) => s.id === id);
    if (!session) throw new Error("会话不存在。");
    if (session.deletionStatus) throw new Error("会话正在删除。");
    const messages =
      auth.mode === "api" && !session.messages.length
        ? await sessionApi.messages(id)
        : undefined;
    ensureCurrent(operationGeneration);
    if (session.deletionStatus) throw new Error("会话正在删除。");
    if (messages) session.messages = messages;
    activeId.value = id;
  }
  async function updateSession(
    id: string,
    changes: Partial<Pick<ChatSession, "title" | "archived" | "starred">>,
  ) {
    const operationGeneration = generation;
    const session = sessions.value.find((s) => s.id === id);
    if (!session) return;
    if (session.deletionStatus) throw new Error("会话正在删除。");
    if (busySessionId.value === id && changes.archived)
      throw new Error("请先停止当前任务，再归档会话。");
    if (changes.title !== undefined) {
      changes.title = changes.title.trim();
      if (!changes.title || changes.title.length > 80)
        throw new Error("会话名称需为 1–80 个字符。");
    }
    if (auth.mode === "api") await sessionApi.update(id, changes);
    ensureCurrent(operationGeneration);
    Object.assign(session, changes);
    if (session.archived && activeId.value === id)
      activeId.value = recentSessions.value[0]?.id || "";
  }
  async function removeSession(id: string) {
    const operationGeneration = generation;
    if (busySessionId.value === id)
      throw new Error("请先停止当前任务，再删除会话。");
    const status =
      auth.mode === "api" ? await sessionApi.remove(id) : "completed";
    ensureCurrent(operationGeneration);
    if (status === "completed") {
      sessions.value = sessions.value.filter((s) => s.id !== id);
    } else {
      const session = sessions.value.find((s) => s.id === id);
      if (session) {
        session.deletionStatus = status;
        session.messages = [];
      }
    }
    if (activeId.value === id)
      activeId.value = recentSessions.value[0]?.id || "";
    return status;
  }
  async function saveAgent(
    input: Omit<Agent, "id" | "updatedAt">,
    id?: string,
  ) {
    const operationGeneration = generation;
    input = { ...input, name: input.name.trim() };
    if (!input.name || input.name.length > 100)
      throw new Error("Agent 名称需为 1–100 个字符。");
    if (!auth.canConfigure) throw new Error("当前角色没有管理权限。");
    if (
      input.modelConfigId &&
      !models.value.some(
        (m) => m.id === input.modelConfigId && (!input.enabled || m.enabled),
      )
    )
      throw new Error("请先启用关联模型，或选择其他可用模型。");
    input = { ...input, modelConfigId: input.modelConfigId || null };
    if (
      agents.value.some(
        (a) =>
          a.id !== id &&
          a.name.trim().toLowerCase() === input.name.trim().toLowerCase(),
      )
    )
      throw new Error("Agent 名称已存在。");
    const agent =
      auth.mode === "api"
        ? await agentApi.save(input, id)
        : { ...input, id: id || newId(), updatedAt: now() };
    ensureCurrent(operationGeneration);
    const index = agents.value.findIndex((a) => a.id === agent.id);
    if (index < 0) agents.value.unshift(agent);
    else agents.value[index] = agent;
    record("agent", id ? "更新 Agent 配置" : "创建 Agent", agent.name);
  }
  async function removeAgent(id: string) {
    const operationGeneration = generation;
    if (!auth.canConfigure) throw new Error("当前角色没有管理权限。");
    if (sessions.value.some((s) => s.agentId === id))
      throw new Error("该 Agent 已有关联会话，可先禁用以保留历史。");
    if (auth.mode === "api") await agentApi.remove(id);
    ensureCurrent(operationGeneration);
    agents.value = agents.value.filter((a) => a.id !== id);
  }
  async function saveModel(input: ModelWrite, id?: string) {
    const operationGeneration = generation;
    input = { ...input, name: input.name.trim(), model: input.model.trim() };
    if (
      !input.name ||
      input.name.length > 100 ||
      !input.model ||
      input.model.length > 255 ||
      !input.provider.trim()
    )
      throw new Error("请填写有效的配置名称、服务商与模型标识。");
    if (
      !Number.isFinite(input.temperature) ||
      input.temperature < 0 ||
      input.temperature > 2 ||
      !Number.isInteger(input.maxTokens) ||
      input.maxTokens < 1 ||
      input.maxTokens > 1000000
    )
      throw new Error("模型参数超出有效范围。");
    if (!auth.canConfigure) throw new Error("当前角色没有管理权限。");
    if (
      models.value.some(
        (m) =>
          m.id !== id &&
          m.name.trim().toLowerCase() === input.name.trim().toLowerCase(),
      )
    )
      throw new Error("模型配置名称已存在。");
    if (
      input.credentialRef &&
      !/^(env|secret):[A-Za-z0-9_./:-]+$/.test(input.credentialRef)
    )
      throw new Error("请填写 env:变量名 或 secret:引用，不要填写密钥。");
    if (input.baseUrl) {
      const url = new URL(input.baseUrl);
      if (
        !["https:", "http:"].includes(url.protocol) ||
        url.username ||
        url.password ||
        url.search ||
        url.hash
      )
        throw new Error("服务地址仅支持不含凭据和查询参数的 HTTP(S) 地址。");
    }
    if (auth.mode === "demo" && input.apiKey?.trim())
      throw new Error("演示空间不接收真实 API Key，请登录后使用接口模式。");
    const { apiKey: _key, clearApiKey: _clear, ...publicInput } = input;
    const model =
      auth.mode === "api"
        ? await modelApi.save(input, id)
        : { ...publicInput, id: id || newId(), updatedAt: now() };
    ensureCurrent(operationGeneration);
    const index = models.value.findIndex((m) => m.id === model.id);
    if (index < 0) models.value.unshift(model);
    else models.value[index] = model;
    record("model", id ? "更新模型配置" : "添加模型配置", model.name);
  }
  async function removeModel(id: string) {
    const operationGeneration = generation;
    if (!auth.canConfigure) throw new Error("当前角色没有管理权限。");
    if (agents.value.some((a) => a.modelConfigId === id))
      throw new Error("该模型仍被 Agent 使用，请先调整关联配置。");
    if (auth.mode === "api") await modelApi.remove(id);
    ensureCurrent(operationGeneration);
    models.value = models.value.filter((m) => m.id !== id);
  }
  function stop() {
    controller?.abort();
  }
  async function send(
    message: string,
    attachments: string[] = [],
    displayText = message,
  ) {
    if (!message.trim()) return;
    if (message.length > 20000)
      throw new Error("消息与附件总长度不能超过 20000 字符。");
    if (streaming.value)
      throw new Error("已有任务进行中，请等待完成或先停止。");
    const preparationGeneration = generation;
    preparing.value = true;
    let session: ChatSession;
    try {
      if (!activeSession.value) await createSession();
      ensureCurrent(preparationGeneration);
      session = activeSession.value!;
      if (session.archived) throw new Error("请先恢复已归档会话。");
      if (!enabledAgents.value.some((a) => a.id === session.agentId))
        throw new Error(
          "当前 Agent 或关联模型已禁用，请选择其他 Agent 新建会话。",
        );
      if (!session.messages.length) {
        const title = displayText.trim().slice(0, 24);
        if (auth.mode === "api") await sessionApi.update(session.id, { title });
        ensureCurrent(preparationGeneration);
        session.title = title;
      }
    } finally {
      if (preparationGeneration === generation) preparing.value = false;
    }
    session.messages.push({
      id: newId(),
      role: "user",
      content: displayText,
      attachments,
      status: "completed",
      createdAt: now(),
      tools: [],
    });
    const answer: ChatMessage = {
      id: newId(),
      role: "assistant",
      content: "",
      status: "streaming",
      createdAt: now(),
      tools: [],
    };
    session.messages.push(answer);
    // Use the reactive object after insertion; callbacks never rely on the selected session.
    const target = session.messages[session.messages.length - 1]!;
    const runController = new AbortController();
    controller = runController;
    busySessionId.value = session.id;
    const currentGeneration = generation;
    const onEvent = (event: RunEvent) => {
      if (currentGeneration !== generation || runController.signal.aborted)
        return;
      target.runId = event.run_id;
      if (event.type === "text.delta") target.content += event.data.delta || "";
      if (event.type.startsWith("tool.")) {
        const id = event.data.tool_call_id;
        if (!id) return;
        let tool = target.tools.find((t) => t.id === id);
        if (!tool) {
          tool = {
            id,
            name: event.data.name || "工具",
            status: "requested",
            startedAt: now(),
          };
          target.tools.push(tool);
        }
        tool.status =
          event.type === "tool.started"
            ? "requested"
            : event.type === "tool.completed"
              ? "completed"
              : "failed";
        if (tool.status !== "requested") tool.finishedAt = now();
      }
      if (event.type === "harness.decision") {
        const d = event.data;
        if (!d.tool_call_id || !d.phase) return;
        let tool = target.tools.find((t) => t.id === d.tool_call_id);
        if (!tool) {
          if (target.tools.length >= 128) return;
          tool = {
            id: d.tool_call_id,
            name: d.name || "工具",
            status: "requested",
            startedAt: now(),
          };
          target.tools.push(tool);
        }
        tool.status = d.phase;
        tool.reason = d.reason;
        tool.scopeId = d.scope_id;
        tool.parentScopeId = d.parent_scope_id;
        if (!["running", "requested"].includes(tool.status))
          tool.finishedAt = now();
      }
      if (event.type === "budget.updated")
        target.budget = { ...event.data } as HarnessBudget;
      if (event.type === "harness.warning")
        target.warnings = ["重复调用未产生新进展，请调整查询或处理方式。"];
      if (event.type === "run.completed") {
        target.content = event.data.content || "";
        target.status = "completed";
        target.usage = event.data.usage;
        target.stopReason = event.data.stop_reason;
      }
      if (event.type === "run.failed") {
        target.status = "failed";
        target.error = failureMessage(event.data.code);
        target.stopReason = event.data.code;
      }
      session.updatedAt = now();
    };
    try {
      await runChat({
        message,
        sessionId: session.id,
        mode: auth.mode,
        signal: runController.signal,
        onEvent,
      });
      if (target.status === "streaming")
        throw new Error("Missing terminal event");
      if (currentGeneration === generation && target.status === "completed")
        record(
          "session",
          "完成一次对话",
          `${agents.value.find((a) => a.id === session.agentId)?.name || "Agent"} · ${session.title}`,
        );
    } catch (error) {
      if (currentGeneration !== generation) return;
      const aborted =
        runController.signal.aborted ||
        (error instanceof Error && error.name === "AbortError");
      target.status = aborted ? "cancelled" : "failed";
      target.error = aborted
        ? "生成已停止，以上内容可能不完整。"
        : target.error || "连接或执行失败，以上内容可能不完整。请稍后重试。";
    } finally {
      for (const tool of target.tools)
        if (tool.status === "running" || tool.status === "requested") {
          tool.status = "cancelled";
          tool.reason = "state";
        }
      if (currentGeneration === generation && controller === runController) {
        controller = null;
        busySessionId.value = "";
        session.updatedAt = now();
      }
    }
  }
  return {
    agents,
    models,
    sessions,
    activities,
    activeId,
    busySessionId,
    loading,
    loadError,
    initialized,
    saveLocally,
    activeSession,
    enabledAgents,
    recentSessions,
    streaming,
    preparing,
    initialize,
    reset,
    clearDemo,
    createSession,
    selectSession,
    updateSession,
    removeSession,
    saveAgent,
    removeAgent,
    saveModel,
    removeModel,
    stop,
    send,
  };
});
