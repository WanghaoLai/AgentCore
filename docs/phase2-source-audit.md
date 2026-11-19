# Task 2.1 源码审查：证据、调用链与风险

> 2026-11-19，本地固定快照审查。配套 [Phase 2 技术设计与实施计划](phase2-harness-design.md)。本文件描述现有实现和已知缺口；新增治理接口均在主设计中标记为提案。

## 1. 固定依据与审查方法

AgentCore 基线提交：`2f76f768ce47fb4b0e7b8a33f69b165408b1d164`。本次未修改业务代码或参考源码。参考目录不是独立 Git 仓库，没有可靠上游 commit/tag，不以外部 HEAD 替换本地快照。

| 快照 | tracked files | SHA-256 | License |
| --- | --- | --- | --- |
| nanobot | 2468 | `c3becd34f2a58157c98c57f716f34ecceff5f8d9f1e8a871d6bc60c8edc7be09` | MIT |
| learn-claude-code | 417 | `187c31f9e2361097d54415d5b711842c6914e7b187b44d6f5afadceabda224ba` | MIT |
| deer-flow | 4878 | `69cfa4a28fa065a42f888ed8c33a135d1092a4e2980d911cc1823eb60be234cb` | MIT |

固定指纹算法：按 Git 跟踪路径排序，对 `path + NUL + bytes + NUL` 求 SHA-256；验证器见 [verify_upstreams.py](../scripts/verify_upstreams.py)。nanobot-ai 0.4.1 实际 editable 到本项目 references/nanobot；版本字符串不能单独证明 API 相同。

审查采用按执行面的源码阅读、全目录调用点搜索、Python AST 符号/行号索引、真实 SDK 临时装配与行为探针，以及平台回归测试。并未运行两个参考架构的完整部署，也未声称逐行审读约 7700 份参考文件。重点覆盖与本阶段边界有关的执行路径；业务无关渠道与各第三方插件未逐一功能验收。

## 2. 源码证据索引

下表的链接相对于本文件，`#L` 为当前快照的一基行号。自动测试验证路径、符号和行号，避免把设计中的候选接口写成已存在 API。A 为平台，N 为 nanobot，L 为 Learn Claude Code，D 为 DeerFlow。

| ID | 源码 | 真实符号 | 证据说明 |
| --- | --- | --- | --- |
| A01 | [backend/app/services/chat.py](../backend/app/services/chat.py#L110) | `prepare_chat` | 鉴权、归属、凭据解析、先提交占位消息，再开始 Runtime。 |
| A02 | [backend/app/services/chat.py](../backend/app/services/chat.py#L28) | `ChatRun.finish` | 消息终态幂等；已有状态只涵盖 completed/failed/cancelled。 |
| A03 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L31) | `_sdk_config_data` | 限制原生高风险工具；迭代上限 20；MCP 配置为空。 |
| A04 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L73) | `build_bot` | 显式 Provider/Registry/Goal 装配，没有传 MCPProvider。 |
| A05 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L112) | `ConfiguredNanobotRuntime.adapter` | 全局锁、tenant/agent 存储、SOUL 写入、bot 关闭。 |
| A06 | [backend/app/runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py#L61) | `NanobotRuntimeAdapter.stream` | SDK 句柄转换、秘密过滤、事件白名单与 shield 清理。 |
| A07 | [backend/app/api/streaming.py](../backend/app/api/streaming.py#L19) | `event_stream` | 每次 anext 都新建 Task，终态即停。 |
| A08 | [backend/app/api/streaming.py](../backend/app/api/streaming.py#L67) | `ChatStreamingResponse.__call__` | 主动监听断连；关闭悬停生成器及业务终态。 |
| A09 | [backend/app/observability/hooks.py](../backend/app/observability/hooks.py#L6) | `ToolObservationHook` | 只观察工具生命周期，无治理准入。 |
| A10 | [backend/app/observability/service.py](../backend/app/observability/service.py#L165) | `RunTrace.activate` | 上下文同 Task 进入退出，SDK create_task 继承。 |
| A11 | [backend/app/observability/service.py](../backend/app/observability/service.py#L276) | `RunTrace.finish` | 结束残余 Span 和已有工具 Span，防重复 generation。 |
| A12 | [backend/app/observability/privacy.py](../backend/app/observability/privacy.py#L46) | `sanitize_span` | 导出白名单、UUID/别名、移除 payload 与异常。 |
| A13 | [backend/app/services/resources.py](../backend/app/services/resources.py#L64) | `resource` | ChatSession 按 user_id 过滤；Agent/Model 按租户及共享/所有者过滤。 |
| N01 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L145) | `Nanobot.run` | 公开 hooks/attributes；capture 后调用 process_direct。 |
| N02 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L206) | `Nanobot.run_streamed` | 创建流式后台 Task 与 RunStream。 |
| N03 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L91) | `Nanobot.from_config` | 原生完整装配含 MCPProvider，与平台 build_bot 不同。 |
| N04 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L453) | `AgentLoop.from_config` | 调用方 Registry、Provider 和额外装配参数。 |
| N05 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L664) | `AgentLoop.register_runtime_context_provider` | 公开上下文 provider 注册与取消注册。 |
| N06 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L1091) | `AgentLoop._run_agent_loop` | 原生 turn Hook 构造、执行策略、Runner spec 与会话。 |
| N07 | [references/nanobot/nanobot/agent/hook.py](../references/nanobot/nanobot/agent/hook.py#L67) | `AgentHook` | 生命周期全集，reraise 参数。 |
| N08 | [references/nanobot/nanobot/agent/hook.py](../references/nanobot/nanobot/agent/hook.py#L201) | `CompositeHook._for_each_hook_safe` | 默认吞普通异常；reraise=True 时传播。 |
| N09 | [references/nanobot/nanobot/agent/turn_hooks.py](../references/nanobot/nanobot/agent/turn_hooks.py#L41) | `build_agent_turn_hook` | 工厂构造异常被忽略；ephemeral 可跳额外 Hook。 |
| N10 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L400) | `AgentRunner._run_core` | 循环条件含 continuation；工具和恢复/收尾等调用。 |
| N11 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L970) | `AgentRunner._invoke_model` | before_model_request 位于逻辑请求边界，内部 retry 不再触发它。 |
| N12 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L1333) | `AgentRunner._try_finalize_after_max_iterations` | 迭代耗尽之后仍可能追加模型收尾，部分异常被捕获。 |
| N13 | [references/nanobot/nanobot/agent/tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py#L54) | `execute_tool_calls` | 并发分批、任务取消与结算，不能另写无约束 gather。 |
| N14 | [references/nanobot/nanobot/agent/tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py#L135) | `_execute_tool_call_inner` | prepare_call 后直接 tool.execute；错误转换和 Hook 回调。 |
| N15 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L120) | `ToolRegistry.prepare_call` | 工具查找、legacy context、参数解包与原生 schema 校验。 |
| N16 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L197) | `ToolRegistry.execute` | 独立便捷入口，但不是 Runner 的统一入口。 |
| N17 | [references/nanobot/nanobot/agent/tools/loader.py](../references/nanobot/nanobot/agent/tools/loader.py#L89) | `ToolLoader.load` | 默认工具和 entry-point 插件注册，可保留 caller-supplied 工具。 |
| N18 | [references/nanobot/nanobot/agent/tools/base.py](../references/nanobot/nanobot/agent/tools/base.py#L75) | `Tool` | Tool 扩展元数据与执行协议，基类方法需要显式委托。 |
| N19 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L558) | `SubagentManager._build_tools` | 自行创建 ToolRegistry，加载 subagent scope。 |
| N20 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L794) | `SubagentManager._run_admitted_subagent` | 独立 Hook 链，捕获 LLMRuntime，单独 Runner 调用。 |
| N21 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L1021) | `SubagentManager.close` | 子任务/进程资源的有界清理，仍需平台检查 pending work。 |
| N22 | [references/nanobot/nanobot/agent/tools/subagent.py](../references/nanobot/nanobot/agent/tools/subagent.py#L86) | `SubagentTool.execute` | create/send/cancel/check，create 不随 exec/file 开关关闭。 |
| N23 | [references/nanobot/nanobot/goal/assembly.py](../references/nanobot/nanobot/goal/assembly.py#L18) | `install_goal` | 安装 create_goal/update_goal 和 GoalExecutionPolicy。 |
| N24 | [references/nanobot/nanobot/goal/runtime.py](../references/nanobot/nanobot/goal/runtime.py#L29) | `GoalExecutionScope.continuation_prompt` | 持久 Goal 可能继续循环，隐藏工具不清除历史 Goal。 |
| N25 | [references/nanobot/nanobot/agent/tools/sessions.py](../references/nanobot/nanobot/agent/tools/sessions.py#L98) | `SearchSessionsTool.execute` | 调用原生 SessionHistoryReader，无平台 user_id 条件。 |
| N26 | [references/nanobot/nanobot/agent/tools/sessions.py](../references/nanobot/nanobot/agent/tools/sessions.py#L167) | `ReadSessionTool.execute` | 按原生 key/handle 读取，不使用平台 ChatSession 查询。 |
| N27 | [references/nanobot/nanobot/agent/tools/session_messages.py](../references/nanobot/nanobot/agent/tools/session_messages.py#L162) | `SendSessionMessageTool.enqueue` | 跨原生 session 投递，需要独立平台授权。 |
| N28 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L1361) | `MCPProvider` | 原生 connect/reload/status/aclose 及连接所有权。 |
| N29 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L964) | `connect_mcp_servers` | 传输、分页发现、enabled_tools、动态注册工具/资源/prompt。 |
| N30 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L748) | `MCPToolWrapper.execute` | 调用 session.call_tool，经原生恢复和超时。 |
| N31 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L574) | `_MCPWrapperBase._request_with_recovery` | 未知执行结果和恢复/重放约束，平台不得无条件再重试。 |
| N32 | [references/nanobot/nanobot/agent/skills.py](../references/nanobot/nanobot/agent/skills.py#L39) | `SkillsLoader` | 多来源发现、快照、描述、元数据、可用性、显式调用。 |
| N33 | [references/nanobot/nanobot/agent/context.py](../references/nanobot/nanobot/agent/context.py#L81) | `ContextBuilder.build_system_prompt` | 系统提示含 bootstrap、memory 和 native skills。 |
| N34 | [references/nanobot/nanobot/agent/context_governance.py](../references/nanobot/nanobot/agent/context_governance.py#L724) | `ContextGovernor.prepare_request` | 模型请求投影、窗口和摘要治理。 |
| N35 | [references/nanobot/nanobot/agent/context_governance.py](../references/nanobot/nanobot/agent/context_governance.py#L839) | `ContextGovernor.normalize_tool_result` | 大结果外置、结构化文本处理、异常退路。 |
| N36 | [references/nanobot/nanobot/agent/autocompact.py](../references/nanobot/nanobot/agent/autocompact.py#L25) | `AutoCompact` | 基于 TTL 的空闲归档，session 锁和后台任务。 |
| N37 | [references/nanobot/nanobot/agent/memory.py](../references/nanobot/nanobot/agent/memory.py#L1034) | `Consolidator` | 独立摘要调用 chat_stream_with_retry，不经过 Runner 的全部 Hook。 |
| N38 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L474) | `LLMProvider.set_llm_call_observer` | 观察器是事后回调，不是 before-call 强制授权。 |
| N39 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1048) | `LLMProvider._safe_chat` | 普通异常转 LLMResponse，调用后观察 usage。 |
| N40 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1147) | `LLMProvider._safe_chat_stream` | 流式 safe-call、取消和 usage 观察。 |
| N41 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1585) | `LLMProvider._run_with_retry` | 多次尝试与退避；persistent 不能当固定请求预算。 |
| N42 | [references/nanobot/nanobot/providers/fallback_provider.py](../references/nanobot/nanobot/providers/fallback_provider.py#L111) | `FallbackProvider` | Provider fallback 具有独立错误捕获，控制异常需显式透传。 |
| N43 | [references/nanobot/nanobot/providers/openai_compat_provider.py](../references/nanobot/nanobot/providers/openai_compat_provider.py#L495) | `OpenAICompatProvider._build_client` | 原生 OpenAI 客户端 max_retries=0，保留 Langfuse 集成。 |
| N44 | [references/nanobot/nanobot/providers/anthropic_provider.py](../references/nanobot/nanobot/providers/anthropic_provider.py#L732) | `AnthropicProvider.chat` | 非流式可能降级流式，safe-call 次数未必等于 wire 次数。 |
| N45 | [references/nanobot/nanobot/providers/openai_responses/backend.py](../references/nanobot/nanobot/providers/openai_responses/backend.py#L155) | `ResponsesBackend.compact_before_request` | Provider 内部 compaction 会额外 send。 |
| N46 | [references/nanobot/nanobot/utils/runtime.py](../references/nanobot/nanobot/utils/runtime.py#L108) | `repeated_external_lookup_error` | 已有相同 web_search/web_fetch 目标节流。 |
| N47 | [references/nanobot/nanobot/utils/runtime.py](../references/nanobot/nanobot/utils/runtime.py#L171) | `repeated_workspace_violation_error` | 已有相同目标越界重试提示。 |
| N48 | [references/nanobot/nanobot/config/schema.py](../references/nanobot/nanobot/config/schema.py#L401) | `MCPServerConfig` | 真实 transport/header/env/timeout/enabled_tools 配置。 |
| L01 | [references/learn-claude-code/s03_permission/code.py](../references/learn-claude-code/s03_permission/code.py#L203) | `check_permission` | 实际工具执行之前的 deny/rules/ask 教学管线。 |
| L02 | [references/learn-claude-code/s04_hooks/code.py](../references/learn-claude-code/s04_hooks/code.py#L142) | `trigger_hooks` | 教学 Hook 返回值可阻断，与 nanobot 返回 None 的协议不同。 |
| L03 | [references/learn-claude-code/s06_subagent/code.py](../references/learn-claude-code/s06_subagent/code.py#L276) | `run_subagent` | 独立上下文和受限工具的教学子 Agent。 |
| L04 | [references/learn-claude-code/s07_skill_loading/code.py](../references/learn-claude-code/s07_skill_loading/code.py#L123) | `SkillLoader.load` | 渐进加载教学方式；不是 nanobot 的 SkillsLoader API。 |
| L05 | [references/learn-claude-code/s08_context_compact/code.py](../references/learn-claude-code/s08_context_compact/code.py#L254) | `ContextCompactor` | 工具结果外置、snip/micro、摘要分层。 |
| L06 | [references/learn-claude-code/s14_mcp_plugin/code.py](../references/learn-claude-code/s14_mcp_plugin/code.py#L170) | `MCPClient` | 教学 MCP 客户端及 mock server，不能替代 native MCP SDK。 |
| L07 | [references/learn-claude-code/s15_integrated_harness/code.py](../references/learn-claude-code/s15_integrated_harness/code.py#L1944) | `spawn_subagent` | 子 Agent 同样调用 PreToolUse，值得借鉴覆盖思路。 |
| L08 | [references/learn-claude-code/s15_integrated_harness/code.py](../references/learn-claude-code/s15_integrated_harness/code.py#L3155) | `agent_loop` | 集中调度、上下文和工具执行，但不能复制成平台第二循环。 |
| L09 | [references/learn-claude-code/s16_workflow_runtime/code.py](../references/learn-claude-code/s16_workflow_runtime/code.py#L379) | `Budget` | 共享预算对象的教学实现，并非并发安全生产组件。 |
| L10 | [references/learn-claude-code/s16_workflow_runtime/code.py](../references/learn-claude-code/s16_workflow_runtime/code.py#L437) | `ExecutionState` | 父子执行状态共享预算/日志，持久恢复不在本阶段实现。 |
| D01 | [references/deer-flow/backend/packages/harness/deerflow/agents/lead_agent/agent.py](../references/deer-flow/backend/packages/harness/deerflow/agents/lead_agent/agent.py#L486) | `build_middlewares` | 真实 lead-agent Middleware 装配顺序。 |
| D02 | [references/deer-flow/backend/packages/harness/deerflow/agents/lead_agent/agent.py](../references/deer-flow/backend/packages/harness/deerflow/agents/lead_agent/agent.py#L991) | `_assemble_lead_agent` | create_agent 与工具/能力装配，基于 LangGraph。 |
| D03 | [references/deer-flow/backend/packages/harness/deerflow/guardrails/middleware.py](../references/deer-flow/backend/packages/harness/deerflow/guardrails/middleware.py#L232) | `GuardrailMiddleware.awrap_tool_call` | 先决策再 handler，provider 故障可配置 fail closed。 |
| D04 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/token_budget_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/token_budget_middleware.py#L94) | `TokenBudgetMiddleware` | 按 run 的 accepted-response Token 预算，不是所有计费尝试账单。 |
| D05 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/loop_detection_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/loop_detection_middleware.py#L469) | `LoopDetectionMiddleware` | 有界 run scope、拒绝超限调用并维护协议表面一致。 |
| D06 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/harness_guard_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/harness_guard_middleware.py#L210) | `HarnessGuardMiddleware` | 错误分类、重复失败/ABAB 和写入语法校验，部分为提示。 |
| D07 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/subagent_limit_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/subagent_limit_middleware.py#L104) | `SubagentLimitMiddleware` | 并发/总子任务限制。 |
| D08 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/tool_output_budget_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/tool_output_budget_middleware.py#L1158) | `ToolOutputBudgetMiddleware` | 大结果和模型请求视图治理，不篡改持久事实。 |
| D09 | [references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/skill_activation_middleware.py](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/skill_activation_middleware.py#L118) | `SkillActivationMiddleware` | 激活和工具权限保持独立的工程参考。 |
| D10 | [references/deer-flow/backend/packages/harness/deerflow/mcp/interceptors.py](../references/deer-flow/backend/packages/harness/deerflow/mcp/interceptors.py#L83) | `compose_tool_interceptors` | 明确 onion 顺序和凭据覆盖顺序，不能直接移植到 nanobot。 |

## 3. 关键执行链逐层审查

### 3.1 平台请求与原生主运行

`main.chat/chat_stream → prepare_chat [A01] → ChatRun.run/stream [A02] → ConfiguredNanobotRuntime.adapter [A05] → build_bot [A04] → NanobotRuntimeAdapter [A06] → Nanobot.run/run_streamed [N01/N02] → AgentLoop.process_direct → _run_agent_loop [N06] → AgentRunner.run/_run_core [N10]`。

API 通过平台 user/tenant/Agent 归属检查；native session key 为 `agentcore:<session UUID>`。配置和工作目录为 `data_dir/runtimes/<tenant>/<agent>/`，不含 user ID。两名用户使用同一共享 Agent 时 native session key 不同，但 SessionManager 根目录和 Agent memory 可共享。API 用户归属检查不会自动进入 native 工具 [A13/N25/N26]。

`build_bot()` 使用 `AgentLoop.from_config()` 的 caller-owned Registry 和 Provider 参数，并传入 `install_goal`。这是本项目的适配装配；不能误认成 `Nanobot.from_config()` 的完整装配。原生后者另创建 image 工具和 MCPProvider [N03]，本平台没有做这一步。

### 3.2 工具路径及失败边界

`Runner._run_core → execute_tool_calls [N13] → _execute_tool_call_inner [N14] → repeated_external_lookup_error → registry.prepare_call [N15] → before_execute_tool → tool.execute → after_execute_tool / on_execute_tool_error → normalize_tool_result [N35] → tool-message/checkpoint`。

当 prepare_call 返回 tool 实例时，实际执行不进入 Registry.execute [N16]。原生参数错误发生于单工具 before Hook 之前，因此只靠该 Hook 计数会漏掉无效调用。执行过程中普通异常/ToolResult.error 转换为模型可见错误，不自动结束整次 run。`before_execute_tool` 位于执行 try 外，reraise Hook 在该位置可以阻断，但工厂存在性、其他直接入口及子 Agent 覆盖仍需独立保证。

并发批次按 native `concurrency_safe` 划分；批次异常会取消并等待兄弟 Task，结算已完成调用。平台包装必须尊重这一协议，不能对 native batch 外再嵌套一套无限并行。

### 3.3 子 Agent 与异步所有权

`SubagentTool.execute(create) [N22] → _create_task → SubagentManager.spawn → _run_subagent → _run_admitted_subagent [N20] → _build_tools [N19] → new ToolRegistry + ToolLoader(scope="subagent") → build_agent_turn_hook(固定 file-edit factory + activity/_SubagentHook) → runner.run`。

主 Agent 的 Registry、registered hook factories 和 per-run hooks 不会自动传入该链。捕获的 LLMRuntime 会带父 Provider，但没有平台根 run/子 scope 预算契约。`wait=False` 的后台任务和回注还引入根 run 结束后的存活问题；当前每 run 关闭 bot，不应宣传已有跨请求后台任务服务。SubagentManager.close 已有有界清理 [N21]，扩展必须检查取消完成、pending work 和外部进程退出，不能只在前端标记取消。

### 3.4 模型请求、重试、摘要及隐藏消耗

普通链：`Runner._prepare_model_request → ContextGovernor.prepare_request [N34] → _invoke_model [N11] → before_model_request → provider.chat_stream_with_retry → _run_chat_with_retry → _run_with_retry [N41] → _safe_chat_stream [N40] → provider.chat_stream(_with_context)`。

旁支包括：

- length/空结果/非法工具恢复和迭代后 finalization [N10/N12]，不是一次用户请求只对应一次 Provider 调用。
- `Consolidator` 直接调用 `runtime.provider.chat_stream_with_retry` [N37]，且可能按 `dream` usage source 归因；此调用可以服务于当前 run 的上下文整理，不能据 source 名称排除执行预算。
- Goal continuation 使 `_run_core` 的 while 条件不只看 max_iterations [N23/N24]；删除 Goal schema 不等于清除会话已持久化的 Goal 状态。
- Provider native retry 不会重新触发 Runner.before_model_request；fallback 内含错误转换边界 [N42]。
- OpenAI/Anthropic SDK 内置 retry 已设为 0，但 Provider 自己仍可能有内部 compaction、协议转换和降级 [N43/N44/N45]。safe-call attempt 与实际 wire request 不保证一一对应。

`set_llm_call_observer()` [N38] 发生在调用后，且 observer 异常被隔离，不是硬预算入口。Observer 接受的记录可能包含估算 usage，不能把任意 observer 数字当供应商计费事实；预算应保留 reported/estimated/unknown 来源。

### 3.5 MCP、Skill 和上下文

`MCPProvider.connect [N28] → connect_mcp_servers [N29] → list tools/resources/prompts → registry.register(wrapper) → MCPToolWrapper.execute [N30] → _request_with_recovery [N31] → ClientSession.call_tool`。连接有 owner Task、锁和关闭协议；Manager 应委托这些机制，统一动态注册治理。默认 `enabled_tools=["*"]` 范围超过普通 tools；命名经过清洗/限长，与原始 capability ID 不等价。

`ContextBuilder.build_system_prompt [N33] → bootstrap/memory + SkillsLoader [N32]`，当前用户显式 Skill 还可通过 runtime context block 注入。来源覆盖顺序为 workspace → enabled agent plugins → builtin；disabled/requirements 是可用性控制，不构成业务权限。Skill 文件能影响模型计划，但不能改变强制工具策略。原生 Skill 的 read_file 渐进读取需要实际允许工具，不能仅凭 prompt 中的工具描述宣称可用。

`ContextGovernor` 已有工具结果预算、输入窗口估算、消息配对处理与摘要 [N34/N35]；`AutoCompact` 负责基于空闲 TTL 的归档 [N36]。两者不同于整个 run 的消耗预算。不另外新建 context manager 去重复所有历史/摘要。

### 3.6 SSE 与 Langfuse

`event_stream` 每次 create_task(anext) [A07]，`Nanobot.run_streamed` 又创建模型后台任务 [N02]；Trace.activate 仅包围同 Task 的执行/任务创建 [A10]。现有 Adapter 不跨 generator yield 持有 telemetry context。原生 RunStream、SDK queue 和 shield close 保持现状。

`ToolObservationHook [A09] → RunTrace.tool_start/end` 已观察主 Agent 工具；OpenAI-compatible 原生集成生成 Generation；Anthropic Provider 事后 observer 建 Generation。默认主 Hook 不会自动出现在子 Agent，未来子工具观测应补齐而非重复主工具 Span。现有 exporter 只放行固定状态/数值及身份字段 [A12]，新增 Harness metadata 不修改白名单会被丢弃。

## 4. 参考实现对照与可借鉴边界

| 主题 | Learn Claude Code 实际实现 | DeerFlow 实际实现 | AgentCore 采用方式 |
| --- | --- | --- | --- |
| 执行前约束 | permission 三门管线 [L01]；PreToolUse 返回值阻断 [L02] | Guardrail awrap_tool_call 决定是否 handler [D03] | Tool.execute 前强制决策，不能照搬 Hook 返回值语义 |
| 组织与装配 | s15 将多种教学模块放入单文件 host/loop [L08] | build_middlewares / create_agent 装配 [D01/D02] | 复用 native 公开装配点，仅加薄模块，不复制第二循环 |
| 子任务 | 独立上下文与受限工具；s15 子工具也过 PreToolUse [L03/L07] | SubagentLimitMiddleware 和 executor 单独装配 [D07] | 父子都覆盖准入；新 factory 小扩展，默认不开放裸子任务 |
| Budget | s16 Budget/ExecutionState 共享预算 [L09/L10] | TokenBudget 统计被接受的响应，按 run 去重 [D04] | 共享账本思想；不同计量口径显式区分，不照搬 accepted-only 为总账单 |
| Loop | 集中 dispatch 便于统一策略 | LoopDetection 受限历史/警告/硬停止 [D05]；HarnessGuard 错误模式提示 [D06] | 只补 native 缺少的通用检测；告警不是强制终止 |
| 上下文 | ContextCompactor 的大结果外置、snip/micro/summary [L05] | ToolOutputBudget 请求视图和持久事实分离 [D08] | 原生已具备，映射参数、观察事实、验证配对即可 |
| MCP | 教学 client 与 mock servers [L06] | 独立 session tools 与 interceptor onion [D10] | 使用 native MCPProvider，借鉴明确身份/凭据顺序和生命周期 |
| Skills | SkillLoader 渐进加载 [L04] | SkillActivation 与工具权限分开 [D09] | native SkillsLoader 上做受控管理和发布 |
| 持久恢复 | s16 journal/replay/workflow [L10] | checkpoint、durable context、managed subagents 等 | 当前不迁移、不提前实现复杂任务恢复 |

DeerFlow TokenBudget 文件明确声明：外层 retry 丢弃的尝试不计费，这不是覆盖所有真实账单的预算。LoopDetection 的硬停止会移除尚未执行的 tool_calls，并同步多个 provider 表面；HarnessGuard 的部分 repetition/oscillation 逻辑只是提示。不能把这几个概念混为“任何 middleware 都能强制停止所有执行”。

Learn 的全局 HOOKS、控制台权限询问、教学 mock MCP 和同步预算对象适用于学习，不直接适用于 FastAPI 多 Task。DeerFlow 的 AgentMiddleware、ToolMessage、Command、jump_to 和 LangGraph Runtime/recursion limit 也不是 nanobot 的类型或扩展协议。借鉴职责和不变量，不移植框架依赖。

## 5. 具体风险与验证要求

| ID | 证据与触发条件 | 影响与建议 | 后续证明方式 |
| --- | --- | --- | --- |
| F01 | N07–N09；普通 Hook 抛 Exception、factory 构造异常 | 只靠 Hook 拒绝可能被忽略；预构造强制策略，执行前独立判定 | 本次探针覆盖默认隔离与 reraise；2.3/2.4 补工厂缺失 fail closed |
| F02 | N14–N16；只覆写 Registry.execute | 正常 Runner 绕过；注册时 Tool 装饰 | 本次真实 execute_tool_calls 证明 Registry.execute 未调用；2.4 验证副作用为零 |
| F03 | A05/A13/N25–N27/N33；两用户共用 shared Agent | native session/Agent memory 作用域与 API user 范围不同；默认不开放跨会话操作并复核共享 memory | 本次为源码推导，未对真实用户做越权读取；2.4/2.7 使用双测试身份验证真实模型输入 |
| F04 | N19/N20；父级注入 Registry/Hook | 子任务不继承，可能绕过工具和预算 | 本次装配探针确认独立 Registry；2.4 接入 U1 后跑子任务真实调用 |
| F05 | N10/N12/N23/N24；Goal/续跑/迭代耗尽 | max_iterations 不能等于硬预算；独立模型准入 | 2.5 模拟持久 Goal 和收尾请求，看 Provider 计数 |
| F06 | N37–N45；摘要/retry/fallback/内部发送 | Token/尝试少计或控制异常被转换；区分 logical/attempt/wire | 2.5 对各入口受控 HTTP 计数；Provider 覆盖清单不能遗漏 |
| F07 | A04/N28–N31/N48；MCP 启用及重新发现 | 当前缺装配；后续动态资源/prompt/碰撞可能脱管 | 2.8 真实本机 MCP，显式名单和重连晚注册测试 |
| F08 | A05–A08/A10/N02/N21；生成器跨 Task、取消/半初始化 | token reset 错误、共享可变状态、资源残留 | 2.2/2.5 多 Task 交错、构造中途失败和有界清理 |
| F09 | A09–A12/N38；增加 Hook 或覆盖 observer | 重复 Generation/Token、丢新字段、敏感数据出口 | 2.11 Span/usage 精确断言和 OTLP canary |
| F10 | N46/N47/D05/D06；同工具多次调用 | 重建已有防护或误判合法 polling | 2.6 正反例、局部窗口、成功重置、参数差异 |
| F11 | N32/N33/L04/D09；Skill enabled/覆盖/prompt 注入 | 指令被误当权限；不可用 Skill 仍提示工具可用 | 2.9 受控发布、显式调用、disabled、未授权工具拒绝 |
| F12 | A06 及 frontend/src/chat-stream.js；新增 SDK/平台事件 | unknown 事件被丢弃；终态与 UI 可能不一致 | 2.10 同步改 DTO/解析/store，SSE及浏览器测试 |
| F13 | A03/A05/N33–N37；模型窗口默认值/共享记忆/大结果失败 | 输入过大、跨用户模型信息泄露或上下文损坏 | 2.7 窗口、配对、存储失败和数据作用域测试 |
| F14 | 快照 manifest/N04/N19/N20；替换同版本 SDK | 接口漂移且缺上游追溯；不能以版本号替代指纹 | 本次 81 个 AST 锚点；后续补丁独立记录并重建 hash |

F03 是源码推导出的隔离缺口，尚未进行业务数据渗透测试；F07 的动态 MCP 旁路是启用后需要预防的风险，当前平台 MCP 没有运行。风险标识不能写成已经修复或已经发生的事故。

## 6. 本次行为探针与限制

[审查测试](../backend/tests/test_phase2_source_audit.py) 使用独立 Python 进程导入本地真实 SDK，避免现有测试中的模块 stub/monkeypatch 影响结论：

1. 工具调度：普通 Registry 子类记录 execute 调用；真实 execute_tool_calls 执行一个无外部副作用的测试工具，证明 Runner 路径直达 Tool，Registry.execute 计数为零。
2. Hook 语义：同一工具前置 Hook 默认异常隔离后仍执行，reraise=True 时异常传播且工具执行计数为零。
3. 平台实际装配：临时 workspace + 无效本机模型地址（不发送请求），确认 7 个主工具、空子 Registry、MCPProvider 未装配及迭代参数 20；finally 关闭 bot。
4. 81 个源码符号和行号、两个审查文档本地链接由测试自动解析验证，缺失引用会失败。

这些探针记录当前快照的事实；将来实施 U1 等补丁后应同步更新本审查的“当前/已实施”状态及断言，不能为了让旧探针通过而保留已修复旁路。测试不证明任意外部插件/Provider/MCP 的行为，也不替代阶段业务验收。全部结果及环境限制见主设计第 16 节。

## 7. 许可证、补丁与回滚边界

三份 [nanobot 许可证](../references/nanobot/LICENSE)、[Learn Claude Code 许可证](../references/learn-claude-code/LICENSE)、[DeerFlow 许可证](../references/deer-flow/LICENSE) 均保留原文与版权。本次没有复制原实现进入平台功能代码，也没有更改参考快照。

后续优先 public SDK/adapter。U1/U2/U3 候选只在主设计中记录，不是本次已经增加的原生接口；实施时逐项记录具体补丁、默认兼容性、测试和回滚提交。AgentCore 文档与测试独立 commit，保留工作区既有改动，不使用 git add 全仓库或重置用户暂存区。Task 2.1 人工审查通过前，不启动 Task 2.2。
