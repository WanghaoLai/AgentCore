import type { Agent, ModelConfig, ChatSession, ActivityItem } from "@/types";
const timestamp = (minutes: number) =>
  new Date(Date.now() - minutes * 60000).toISOString();
export const DEFAULT_AGENT_ID = "11111111-1111-4111-8111-111111111111";
export function demoData(): {
  agents: Agent[];
  models: ModelConfig[];
  sessions: ChatSession[];
  activities: ActivityItem[];
} {
  const models: ModelConfig[] = [
    {
      id: "22222222-2222-4222-8222-222222222221",
      name: "通用对话模型",
      provider: "OpenAI",
      model: "gpt-4.1",
      baseUrl: "https://api.openai.com/v1",
      credentialRef: "env:OPENAI_API_KEY",
      temperature: 0.7,
      maxTokens: 8192,
      enabled: true,
      updatedAt: timestamp(30),
    },
    {
      id: "22222222-2222-4222-8222-222222222222",
      name: "深度分析模型",
      provider: "DeepSeek",
      model: "deepseek-chat",
      baseUrl: "https://api.deepseek.com/v1",
      credentialRef: "env:DEEPSEEK_API_KEY",
      temperature: 0.5,
      maxTokens: 8192,
      enabled: true,
      updatedAt: timestamp(75),
    },
  ];
  const agents: Agent[] = [
    {
      id: DEFAULT_AGENT_ID,
      name: "通用智能助手",
      description: "从日常问答到复杂任务，与你一起探索更好的解法。",
      category: "通用助手",
      icon: "general",
      modelConfigId: models[0]!.id,
      systemPrompt:
        "你是一位严谨、友善的智能助手。请提供清晰、准确、可执行的回答。",
      enabled: true,
      updatedAt: timestamp(10),
    },
    {
      id: "11111111-1111-4111-8111-111111111112",
      name: "代码协作助手",
      description: "理解代码、梳理架构，让开发中的每一个问题都有思路。",
      category: "研发效率",
      icon: "code",
      modelConfigId: models[0]!.id,
      systemPrompt:
        "你是一位经验丰富的软件工程师，帮助用户理解代码和解决工程问题。",
      enabled: true,
      updatedAt: timestamp(45),
    },
    {
      id: "11111111-1111-4111-8111-111111111113",
      name: "数据分析助手",
      description: "发现数据背后的线索，将复杂信息变成清晰的洞察。",
      category: "数据洞察",
      icon: "data",
      modelConfigId: models[1]!.id,
      systemPrompt: "你是一位数据分析助手。请区分已知事实与假设，不编造数据。",
      enabled: true,
      updatedAt: timestamp(120),
    },
    {
      id: "11111111-1111-4111-8111-111111111114",
      name: "灵感写作助手",
      description: "打磨文字、整理想法，帮助每一个灵感找到表达。",
      category: "内容创作",
      icon: "write",
      modelConfigId: models[0]!.id,
      systemPrompt: "你是一位写作助手，根据用户需求提供清晰、自然的文字。",
      enabled: false,
      updatedAt: timestamp(180),
    },
  ];
  const sessions: ChatSession[] = [
    {
      id: "33333333-3333-4333-8333-333333333331",
      title: "项目架构分析",
      agentId: DEFAULT_AGENT_ID,
      createdAt: timestamp(20),
      updatedAt: timestamp(12),
      archived: false,
      starred: true,
      messages: [
        {
          id: "demo-user",
          role: "user",
          content: "帮我梳理 AgentCore 的系统架构，并给出下一阶段的开发建议。",
          status: "completed",
          createdAt: timestamp(13),
          tools: [],
        },
        {
          id: "demo-answer",
          role: "assistant",
          content:
            "## 让复杂的事，有条理地发生\n\nAgentCore 可以分为三个协作层：\n\n| 层次 | 负责什么 |\n| --- | --- |\n| 交互层 | 工作台、会话管理和运行进度展示 |\n| 平台层 | 身份权限、Agent 配置和用户可见消息 |\n| 执行层 | nanobot 运行、工具执行和原生上下文 |\n\n### 建议从一个完整流程开始\n\n先打通 **登录 → 选择 Agent → 新建会话 → 流式对话**，再完善模型配置与团队协作。平台消息用于展示，模型上下文继续交给 nanobot 维护。\n\n你可以继续让我细化其中一个模块的实施步骤。",
          status: "completed",
          createdAt: timestamp(12),
          tools: [
            {
              id: "demo-tool-1",
              name: "list_dir",
              status: "completed",
              startedAt: timestamp(13),
              finishedAt: timestamp(12),
            },
            {
              id: "demo-tool-2",
              name: "read_file",
              status: "completed",
              startedAt: timestamp(13),
              finishedAt: timestamp(12),
            },
          ],
          usage: { input_tokens: 1280, output_tokens: 486, total_tokens: 1766 },
        },
      ],
    },
    {
      id: "33333333-3333-4333-8333-333333333332",
      title: "Python 代码优化思路",
      agentId: agents[1]!.id,
      createdAt: timestamp(85),
      updatedAt: timestamp(80),
      archived: false,
      starred: false,
      messages: [
        {
          id: "demo-u2",
          role: "user",
          content: "如何让 Python 项目的结构更清晰？",
          status: "completed",
          createdAt: timestamp(85),
          tools: [],
        },
        {
          id: "demo-a2",
          role: "assistant",
          content:
            "可以从三个方面开始：\n\n1. **明确模块边界**：接口、业务逻辑、数据访问分别组织。\n2. **管理依赖方向**：业务层面向接口，避免循环依赖。\n3. **用测试保护行为**：优先覆盖关键流程与错误处理。\n\n如果你提供具体目录，我可以进一步帮你分析。",
          status: "completed",
          createdAt: timestamp(80),
          tools: [],
        },
      ],
    },
    {
      id: "33333333-3333-4333-8333-333333333333",
      title: "周报内容整理",
      agentId: DEFAULT_AGENT_ID,
      createdAt: timestamp(1500),
      updatedAt: timestamp(1490),
      archived: false,
      starred: false,
      messages: [
        {
          id: "demo-u3",
          role: "user",
          content: "给我一个简洁的项目周报结构。",
          status: "completed",
          createdAt: timestamp(1500),
          tools: [],
        },
        {
          id: "demo-a3",
          role: "assistant",
          content:
            "### 本周进展\n按已交付的成果描述，补充验证结果。\n\n### 当前问题\n说明影响范围，以及需要的支持。\n\n### 下周计划\n列出 3–5 个可验证的目标。",
          status: "completed",
          createdAt: timestamp(1490),
          tools: [],
        },
      ],
    },
  ];
  return {
    agents,
    models,
    sessions,
    activities: [
      {
        id: "activity1",
        title: "完成一次对话",
        detail: "通用智能助手 · 项目架构分析",
        kind: "session",
        createdAt: timestamp(12),
      },
      {
        id: "activity2",
        title: "更新 Agent 配置",
        detail: "代码协作助手",
        kind: "agent",
        createdAt: timestamp(45),
      },
      {
        id: "activity3",
        title: "添加模型配置",
        detail: "深度分析模型",
        kind: "model",
        createdAt: timestamp(75),
      },
    ],
  };
}
