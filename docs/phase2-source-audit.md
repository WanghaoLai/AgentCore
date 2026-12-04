# Task 2.1 源码审查：证据、调用链与风险

> 2026-11-19，本地固定快照审查。配套 [Phase 2 技术设计与实施计划](phase2-harness-design.md)。本文件描述现有实现和已知缺口；新增治理接口均在主设计中标记为提案。

## 1. 固定依据与审查方法

AgentCore 运行代码基线提交：`2f76f768ce47fb4b0e7b8a33f69b165408b1d164`。首轮 Task 2.1 材料提交为 `0078727`，本轮继续复核同一运行代码并补充证据；两个批次均未修改业务代码或参考源码。参考目录不是独立 Git 仓库，没有可靠上游 commit/tag，不以外部 HEAD 替换本地快照。

后续状态：用户已授权 Task 2.2，平台 A 类符号的行号随后续任务更新到当前源码，N 类行号同步到 Task 2.8 的显式补丁后源码，L/D 快照不变。本文风险描述保留审查时语义；Task 2.2 仅补入上下文、执行状态和已构造资源的清理所有权，治理缺口未因此自动修复，详见 [Task 2.2 实施记录](phase2-task2.2.md)。Task 2.3 随后接入原生生命周期观测与上下文检查，见 [实施记录](phase2-task2.3.md)；Task 2.4 随后实现统一工具准入与命令/子任务关闭边界，见 [实施记录](phase2-task2.4.md) 和 [原生补丁记录](upstream-patches.md)；Task 2.5 随后接入根预算和期限，见 [实施记录](phase2-task2.5.md)；Task 2.6 随后实现有界循环检测，见 [实施记录](phase2-task2.6.md)，未修改参考项目；以下 F 风险表保留 Task 2.1 历史判断。

| Task 2.1 原始快照 | tracked files | SHA-256 | License |
| --- | --- | --- | --- |
| nanobot | 2468 | `c3becd34f2a58157c98c57f716f34ecceff5f8d9f1e8a871d6bc60c8edc7be09` | MIT |
| learn-claude-code | 417 | `187c31f9e2361097d54415d5b711842c6914e7b187b44d6f5afadceabda224ba` | MIT |
| deer-flow | 4878 | `69cfa4a28fa065a42f888ed8c33a135d1092a4e2980d911cc1823eb60be234cb` | MIT |

Task 2.8 后 nanobot 当前指纹见 [版本清单](upstream-versions.json)，原始指纹保留在上表；U0/最小 U1/U2、Task 2.7 文本块写盘失败回退及 Task 2.8 注册过滤/公开 MCP 原身份的具体修改见补丁记录。平台私有存储/可见历史衔接、配置和可信上下文见 [Task 2.7 实施记录](phase2-task2.7.md)，风险表保留历史判断。Task 2.8 的受管只读 MCP 装配、授权与原生生命周期证据见 [实施记录](phase2-task2.8.md)。

固定指纹算法：按 Git 跟踪路径排序，对 `path + NUL + bytes + NUL` 求 SHA-256；验证器见 [verify_upstreams.py](../scripts/verify_upstreams.py)。nanobot-ai 0.4.1 实际 editable 到本项目 references/nanobot；版本字符串不能单独证明 API 相同。

审查采用按执行面的源码阅读、全目录调用点搜索、Python AST 符号/行号索引、真实 SDK 临时装配与行为探针，以及平台回归测试。并未运行两个参考架构的完整部署，也未声称逐行审读约 7700 份参考文件。重点覆盖与本阶段边界有关的执行路径；业务无关渠道与各第三方插件未逐一功能验收。

## 2. 源码证据索引

下表的链接相对于本文件，`#L` 为当前快照的一基行号。自动测试验证路径、符号和行号，避免把设计中的候选接口写成已存在 API。A 为平台，N 为 nanobot，L 为 Learn Claude Code，D 为 DeerFlow。

| ID | 源码 | 真实符号 | 证据说明 |
| --- | --- | --- | --- |
| A01 | [backend/app/services/chat.py](../backend/app/services/chat.py#L232) | `prepare_chat` | 鉴权、归属、凭据解析、先提交占位消息，再开始 Runtime。 |
| A02 | [backend/app/services/chat.py](../backend/app/services/chat.py#L69) | `ChatRun.finish` | 消息终态幂等；已有状态只涵盖 completed/failed/cancelled。 |
| A03 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L48) | `_sdk_config_data` | 限制原生高风险工具；迭代上限 20；此基础配置不继承全局 MCP，build_bot 仅装配所选快照。 |
| A04 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L110) | `build_bot` | 显式 Provider/受管 Registry 装配；Task 2.8 为选中能力传入原生 MCPProvider。 |
| A05 | [backend/app/runtime/configured.py](../backend/app/runtime/configured.py#L354) | `ConfiguredNanobotRuntime.adapter` | 全局锁、tenant/agent 存储、SOUL 写入、bot 关闭。 |
| A06 | [backend/app/runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py#L169) | `NanobotRuntimeAdapter.stream` | SDK 句柄转换、秘密过滤、事件白名单与 shield 清理。 |
| A07 | [backend/app/api/streaming.py](../backend/app/api/streaming.py#L27) | `event_stream` | 每次 anext 都新建 Task，终态即停。 |
| A08 | [backend/app/api/streaming.py](../backend/app/api/streaming.py#L78) | `EventStreamingResponse.__call__` | 主动监听断连；关闭悬停生成器及业务终态。 |
| A09 | [backend/app/observability/hooks.py](../backend/app/observability/hooks.py#L14) | `ToolObservationHook` | 只观察工具生命周期，无治理准入。 |
| A10 | [backend/app/observability/service.py](../backend/app/observability/service.py#L185) | `RunTrace.activate` | 上下文同 Task 进入退出，SDK create_task 继承。 |
| A11 | [backend/app/observability/service.py](../backend/app/observability/service.py#L390) | `RunTrace.finish` | 结束残余 Span 和已有工具 Span，防重复 generation。 |
| A12 | [backend/app/observability/privacy.py](../backend/app/observability/privacy.py#L106) | `sanitize_span` | 导出白名单、UUID/别名、移除 payload 与异常。 |
| A13 | [backend/app/services/resources.py](../backend/app/services/resources.py#L64) | `resource` | ChatSession 按 user_id 过滤；Agent/Model 按租户及共享/所有者过滤。 |
| A14 | [backend/app/harness/governance.py](../backend/app/harness/governance.py#L50) | `ToolGovernance` | Task 2.4：受管执行入口的每 run 策略。 |
| A15 | [backend/app/runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py#L84) | `NanobotRuntimeAdapter._check_input` | Task 2.4：SDK 前命令准入及必要对象校验。 |
| A16 | [backend/app/harness/budget.py](../backend/app/harness/budget.py#L30) | `BudgetLedger` | Task 2.5：根共享预留和幂等结算。 |
| A17 | [backend/app/harness/resources.py](../backend/app/harness/resources.py#L30) | `RunResources` | Task 2.5：等待期限与资源所有权。 |
| A18 | [backend/app/harness/loops.py](../backend/app/harness/loops.py#L137) | `LoopDetector` | Task 2.6：scope 证据、分级控制及有界私密指纹。 |
| A19 | [backend/app/harness/governance.py](../backend/app/harness/governance.py#L178) | `ToolGovernance.loop_context` | Task 2.6：固定策略经原生 context provider 投递，动态告警走 ToolResult。 |
| N01 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L145) | `Nanobot.run` | 公开 hooks/attributes；capture 后调用 process_direct。 |
| N02 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L206) | `Nanobot.run_streamed` | 创建流式后台 Task 与 RunStream。 |
| N03 | [references/nanobot/nanobot/nanobot.py](../references/nanobot/nanobot/nanobot.py#L91) | `Nanobot.from_config` | 原生完整装配含 MCPProvider，与平台 build_bot 不同。 |
| N04 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L457) | `AgentLoop.from_config` | 调用方 Registry、Provider 和额外装配参数。 |
| N05 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L668) | `AgentLoop.register_runtime_context_provider` | 公开上下文 provider 注册与取消注册。 |
| N06 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L1095) | `AgentLoop._run_agent_loop` | 原生 turn Hook 构造、执行策略、Runner spec 与会话。 |
| N07 | [references/nanobot/nanobot/agent/hook.py](../references/nanobot/nanobot/agent/hook.py#L67) | `AgentHook` | 生命周期全集，reraise 参数。 |
| N08 | [references/nanobot/nanobot/agent/hook.py](../references/nanobot/nanobot/agent/hook.py#L201) | `CompositeHook._for_each_hook_safe` | 默认吞普通异常；reraise=True 时传播。 |
| N09 | [references/nanobot/nanobot/agent/turn_hooks.py](../references/nanobot/nanobot/agent/turn_hooks.py#L41) | `build_agent_turn_hook` | 工厂构造异常被忽略；ephemeral 可跳额外 Hook。 |
| N10 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L400) | `AgentRunner._run_core` | 循环条件含 continuation；工具和恢复/收尾等调用。 |
| N11 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L970) | `AgentRunner._invoke_model` | before_model_request 位于逻辑请求边界，内部 retry 不再触发它。 |
| N12 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L1333) | `AgentRunner._try_finalize_after_max_iterations` | 迭代耗尽之后仍可能追加模型收尾，部分异常被捕获。 |
| N13 | [references/nanobot/nanobot/agent/tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py#L59) | `execute_tool_calls` | 并发分批、任务取消与结算，不能另写无约束 gather。 |
| N14 | [references/nanobot/nanobot/agent/tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py#L140) | `_execute_tool_call_inner` | Task 2.4 后通过 execute_prepared 执行；保留错误转换和 Hook 回调。 |
| N15 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L135) | `ToolRegistry.prepare_call` | 工具查找、legacy context、参数解包与原生 schema 校验。 |
| N16 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L233) | `ToolRegistry.execute` | 便捷入口；Task 2.4 后与 Runner 共用 execute_prepared。 |
| N17 | [references/nanobot/nanobot/agent/tools/loader.py](../references/nanobot/nanobot/agent/tools/loader.py#L89) | `ToolLoader.load` | 默认工具和 entry-point 插件注册，可保留 caller-supplied 工具。 |
| N18 | [references/nanobot/nanobot/agent/tools/base.py](../references/nanobot/nanobot/agent/tools/base.py#L75) | `Tool` | Tool 扩展元数据与执行协议，基类方法需要显式委托。 |
| N19 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L562) | `SubagentManager._build_tools` | Task 2.4 后可注入 factory；默认仍创建 Registry，加载 subagent scope。 |
| N20 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L805) | `SubagentManager._run_admitted_subagent` | 独立 Hook 链，捕获 LLMRuntime，单独 Runner 调用。 |
| N21 | [references/nanobot/nanobot/agent/subagent.py](../references/nanobot/nanobot/agent/subagent.py#L1032) | `SubagentManager.close` | 子任务/进程资源的有界清理，仍需平台检查 pending work。 |
| N22 | [references/nanobot/nanobot/agent/tools/subagent.py](../references/nanobot/nanobot/agent/tools/subagent.py#L86) | `SubagentTool.execute` | create/send/cancel/check，create 不随 exec/file 开关关闭。 |
| N23 | [references/nanobot/nanobot/goal/assembly.py](../references/nanobot/nanobot/goal/assembly.py#L18) | `install_goal` | 安装 create_goal/update_goal 和 GoalExecutionPolicy。 |
| N24 | [references/nanobot/nanobot/goal/runtime.py](../references/nanobot/nanobot/goal/runtime.py#L29) | `GoalExecutionScope.continuation_prompt` | 持久 Goal 可能继续循环，隐藏工具不清除历史 Goal。 |
| N25 | [references/nanobot/nanobot/agent/tools/sessions.py](../references/nanobot/nanobot/agent/tools/sessions.py#L98) | `SearchSessionsTool.execute` | 调用原生 SessionHistoryReader，无平台 user_id 条件。 |
| N26 | [references/nanobot/nanobot/agent/tools/sessions.py](../references/nanobot/nanobot/agent/tools/sessions.py#L167) | `ReadSessionTool.execute` | 按原生 key/handle 读取，不使用平台 ChatSession 查询。 |
| N27 | [references/nanobot/nanobot/agent/tools/session_messages.py](../references/nanobot/nanobot/agent/tools/session_messages.py#L162) | `SendSessionMessageTool.enqueue` | 跨原生 session 投递，需要独立平台授权。 |
| N28 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L1375) | `MCPProvider` | 原生 connect/reload/status/aclose 及连接所有权。 |
| N29 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L978) | `connect_mcp_servers` | 传输、分页发现、enabled_tools、动态注册工具/资源/prompt。 |
| N30 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L754) | `MCPToolWrapper.execute` | 调用 session.call_tool，经原生恢复和超时。 |
| N31 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L574) | `_MCPWrapperBase._request_with_recovery` | 未知执行结果和恢复/重放约束，平台不得无条件再重试。 |
| N32 | [references/nanobot/nanobot/agent/skills.py](../references/nanobot/nanobot/agent/skills.py#L39) | `SkillsLoader` | 多来源发现、快照、描述、元数据、可用性、显式调用。 |
| N33 | [references/nanobot/nanobot/agent/context.py](../references/nanobot/nanobot/agent/context.py#L81) | `ContextBuilder.build_system_prompt` | 系统提示含 bootstrap、memory 和 native skills。 |
| N34 | [references/nanobot/nanobot/agent/context_governance.py](../references/nanobot/nanobot/agent/context_governance.py#L724) | `ContextGovernor.prepare_request` | 模型请求投影、窗口和摘要治理。 |
| N35 | [references/nanobot/nanobot/agent/context_governance.py](../references/nanobot/nanobot/agent/context_governance.py#L839) | `ContextGovernor.normalize_tool_result` | 大结果外置、结构化文本处理、异常退路。 |
| N36 | [references/nanobot/nanobot/agent/autocompact.py](../references/nanobot/nanobot/agent/autocompact.py#L25) | `AutoCompact` | 基于 TTL 的空闲归档，session 锁和后台任务。 |
| N37 | [references/nanobot/nanobot/agent/memory.py](../references/nanobot/nanobot/agent/memory.py#L1034) | `Consolidator` | 独立摘要调用 chat_stream_with_retry，不经过 Runner 的全部 Hook。 |
| N38 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L486) | `LLMProvider.set_llm_call_observer` | 观察器是事后回调，不是 before-call 强制授权。 |
| N39 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1060) | `LLMProvider._safe_chat` | 普通异常转 LLMResponse，调用后观察 usage。 |
| N40 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1166) | `LLMProvider._safe_chat_stream` | 流式 safe-call、取消和 usage 观察。 |
| N41 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L1611) | `LLMProvider._run_with_retry` | 多次尝试与退避；persistent 不能当固定请求预算。 |
| N42 | [references/nanobot/nanobot/providers/fallback_provider.py](../references/nanobot/nanobot/providers/fallback_provider.py#L113) | `FallbackProvider` | Provider fallback 具有独立错误捕获，控制异常需显式透传。 |
| N43 | [references/nanobot/nanobot/providers/openai_compat_provider.py](../references/nanobot/nanobot/providers/openai_compat_provider.py#L495) | `OpenAICompatProvider._build_client` | 原生 OpenAI 客户端 max_retries=0，保留 Langfuse 集成。 |
| N44 | [references/nanobot/nanobot/providers/anthropic_provider.py](../references/nanobot/nanobot/providers/anthropic_provider.py#L732) | `AnthropicProvider.chat` | 非流式可能降级流式，safe-call 次数未必等于 wire 次数。 |
| N45 | [references/nanobot/nanobot/providers/openai_responses/backend.py](../references/nanobot/nanobot/providers/openai_responses/backend.py#L155) | `ResponsesBackend.compact_before_request` | Provider 内部 compaction 会额外 send。 |
| N46 | [references/nanobot/nanobot/utils/runtime.py](../references/nanobot/nanobot/utils/runtime.py#L108) | `repeated_external_lookup_error` | 已有相同 web_search/web_fetch 目标节流。 |
| N47 | [references/nanobot/nanobot/utils/runtime.py](../references/nanobot/nanobot/utils/runtime.py#L171) | `repeated_workspace_violation_error` | 已有相同目标越界重试提示。 |
| N48 | [references/nanobot/nanobot/config/schema.py](../references/nanobot/nanobot/config/schema.py#L401) | `MCPServerConfig` | 真实 transport/header/env/timeout/enabled_tools 配置。 |
| N49 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L2015) | `AgentLoop._dispatch_command` | 命令阶段先于 BUILD/RUN；不会经过 AgentRunner Hooks。 |
| N50 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L1947) | `AgentLoop._restore_turn` | disabled_tools 创建新的普通 Registry，但保留原 Tool 引用。 |
| N51 | [references/nanobot/nanobot/command/router.py](../references/nanobot/nanobot/command/router.py#L167) | `CommandRouter.dispatch` | 直接 SDK 只走 exact/prefix，与 priority dispatch 区分。 |
| N52 | [references/nanobot/nanobot/command/router.py](../references/nanobot/nanobot/command/router.py#L42) | `normalize_command_text` | 大小写、空白和 /cmd@bot 的规范化需复用 native。 |
| N53 | [references/nanobot/nanobot/command/builtin.py](../references/nanobot/nanobot/command/builtin.py#L850) | `register_core_commands` | 即使工具关闭，核心 slash commands 仍会被注册。 |
| N54 | [references/nanobot/nanobot/command/builtin.py](../references/nanobot/nanobot/command/builtin.py#L268) | `cmd_compact` | 命令直接调用 Consolidator，可跳过 Runner 模型 Hook。 |
| N55 | [references/nanobot/nanobot/command/builtin.py](../references/nanobot/nanobot/command/builtin.py#L232) | `cmd_new` | 重置 native session，并可能调度摘要归档。 |
| N56 | [references/nanobot/nanobot/command/builtin.py](../references/nanobot/nanobot/command/builtin.py#L369) | `cmd_dream` | 直接 asyncio.create_task，不经 loop.schedule_background。 |
| N57 | [references/nanobot/nanobot/command/builtin.py](../references/nanobot/nanobot/command/builtin.py#L788) | `cmd_trigger` | 直接在 workspace 写入本地触发器，绕过 Tool.execute。 |
| N58 | [references/nanobot/nanobot/command/user_shell.py](../references/nanobot/nanobot/command/user_shell.py#L10) | `cmd_user_shell` | 要求可信 websocket 元数据及 ExecTool 类型；默认平台无法执行 Shell。 |
| N59 | [references/nanobot/nanobot/agent/memory.py](../references/nanobot/nanobot/agent/memory.py#L538) | `MemoryStore.build_dream_tools` | 独立 Registry，显式创建读写文件与 apply_patch 工具，不依赖主工具开关。 |
| N60 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L1630) | `MCPProvider._attach_reconnect_handlers` | 通过 _MCPWrapperBase 实例类型检查设置重连。 |
| N61 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L1730) | `_tool_belongs_to_server` | 原生类型识别服务器；普通代理会退到可能失效的名称前缀判断。 |
| N62 | [references/nanobot/nanobot/agent/tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py#L537) | `_MCPWrapperBase._refresh_session_after_termination` | 重连返回的 Tool 也必须保持 _MCPWrapperBase 类型。 |
| N63 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L1657) | `AgentLoop._aclose_unlocked` | 等待追踪的后台任务无内部总期限，随后逐项关闭资源。 |
| N64 | [references/nanobot/nanobot/agent/loop.py](../references/nanobot/nanobot/agent/loop.py#L1717) | `AgentLoop.schedule_background` | 仅通过此入口注册的任务纳入 _background_tasks 集合。 |
| N65 | [references/nanobot/nanobot/sdk/streaming.py](../references/nanobot/nanobot/sdk/streaming.py#L84) | `RunStream.aclose` | 取消并等待 SDK Task，本方法本身没有硬性超时。 |
| N66 | [references/nanobot/nanobot/session/types.py](../references/nanobot/nanobot/session/types.py#L42) | `SessionTypes.public_history` | public_history 是 native 类型可见性，不是平台 user 授权。 |
| N67 | [references/nanobot/nanobot/session/history.py](../references/nanobot/nanobot/session/history.py#L277) | `SessionHistoryReader.read` | 按 native public_history 与当前 session 排除过滤。 |
| N68 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L590) | `LLMProvider._record_llm_call` | observer 在调用后发生，抛普通异常被隔离。 |
| N69 | [references/nanobot/nanobot/providers/fallback_provider.py](../references/nanobot/nanobot/providers/fallback_provider.py#L728) | `FallbackProvider._call_provider` | 一般控制类 RuntimeError 被转成模型错误；需显式透传协议。 |
| N70 | [references/nanobot/nanobot/sdk/streaming.py](../references/nanobot/nanobot/sdk/streaming.py#L174) | `SDKStreamingHook.before_execute_tools` | 在整个批次实际准入前就为所有 tool calls 发 tool.started。 |
| N71 | [references/nanobot/nanobot/llm_usage/types.py](../references/nanobot/nanobot/llm_usage/types.py#L8) | `LLMUsage` | 已有 reported/estimated 分区、cache/request_count；应直接复用。 |
| N72 | [references/nanobot/nanobot/agent/runner.py](../references/nanobot/nanobot/agent/runner.py#L371) | `AgentRunner._initial_transcript_and_compaction` | 实际 Runner 必须提供 consolidate_history，初始消息两模式互斥。 |
| N73 | [references/nanobot/nanobot/agent/tools/message.py](../references/nanobot/nanobot/agent/tools/message.py#L141) | `MessageTool.execute` | 消息发送是 bus 投递，SDK 单独装配不代表接通平台 SSE。 |
| N74 | [references/nanobot/nanobot/session/location.py](../references/nanobot/nanobot/session/location.py#L26) | `SessionLocation.__init__` | sessions_root 下还按 workspace ID 划分原生存储命名空间。 |
| N75 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L223) | `ToolRegistry.execute_prepared` | U0 新增：保留原生 Tool 的执行边界。 |
| N76 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L212) | `ToolRegistry.restricted` | U0 新增：受限视图继承执行约束。 |
| N77 | [references/nanobot/nanobot/agent/tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py#L30) | `ToolExecutionAborted` | U0 新增：明确透传的执行控制异常。 |
| N78 | [references/nanobot/nanobot/providers/base.py](../references/nanobot/nanobot/providers/base.py#L482) | `LLMProvider.set_llm_call_interceptor` | U2 新增：每次 native safe-call 的必要准入。 |
| N79 | [references/nanobot/nanobot/providers/fallback_provider.py](../references/nanobot/nanobot/providers/fallback_provider.py#L179) | `FallbackProvider.set_llm_call_interceptor` | U2 新增：向 primary 和 lazy fallback 叶子转传。 |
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

并发批次按 native `concurrency_safe` 划分；批次异常会取消并等待兄弟 Task，结算已完成调用。平台执行适配必须尊重这一协议，不能对 native batch 外再嵌套一套无限并行。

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

### 3.7 命令分流：可达性与实际副作用

普通 SDK 请求依次执行 `_restore_turn → _compact_session → _dispatch_command → BUILD → RUN` [N49/N50]。命令在 Runner 前分流，因此即使提供 `reraise=True` 的 before_run Hook 也不能阻止命令处理。平台没有关闭核心 command 注册 [N53]；调用 SDK 时仍使用默认 cli channel，不代表这是一条运维管理员专用输入通道。

| 输入/路径 | 当前 SDK 直接调用的行为 | 审查结论 |
| --- | --- | --- |
| `/help`、`/skill` | native 直接生成文本，不进 Runner | Hook 缺席不等于异常，模型运行与命令运行必须分别准入 |
| `/trigger <name>`，含空白和 `@bot` 变体 | `cmd_trigger` 创建 workspace/triggers 下的持久记录 [N52/N57] | 实测真实 SDK 可达，exec/file/web 关闭也会写入；不表示平台启动了 trigger 消费服务 |
| `/compact` | 直接 `compact_idle_session` [N54] | 需要独立输入授权和模型预算，不依赖 Runner Hook |
| `/new` | 重置 native 会话并可能调度 archive [N55] | 与平台新建 ChatSession 不同，不能直接当作前端“新对话” |
| `/model` | native 会话 preset 查询/切换 | 当前平台只配置 default；不是任意模型切换能力，也不是平台模型配置 CRUD |
| `/goal ...`、`/cancel_goal` | 注册于 Goal assembly，可能扩展输入/变更持久 Goal | 禁用 Goal Tool 不会移除这些命令，需一起准入 |
| `/dream` | 返回 Dreaming，同时直接 create_task [N56] | 可创建另一个 ephemeral run，使用独立的文件工具 [N59]；有历史输入时可能调用模型和写 memory/Skills |
| `/dream-restore ...` 等 | handler 可能读取/修改 Agent 共享记忆 | 不是当前 ChatSession 私有操作，需要明确管理权限；本次不触发真实恢复 |
| `/__shell ...` | 当前 cli 请求缺可信 websocket 元数据，返回拒绝 [N58] | 已测试不可执行 Shell；不能将 command 已注册写成“file/exec关闭仍能执行shell” |
| `/restart`、`/stop` | 只 priority 注册，SDK 当前 `_dispatch_command` 调用非 priority `dispatch` [N51/N53] | 不能由注册表推导 SDK 可重启进程；本次未调用重启 handler。`/status` 同时 exact 注册，与它们不同 |
| 未注册的 `/absolute/path` | native command_name 为 None，继续作为模型文本 | 准入不能简单拒绝所有 slash 前缀，必须复用 native 命令识别 |

核心命令 `cmd_dream` 的内部 task 不经过 `schedule_background`，而 native close 只等待追踪集合；命令阶段还不在普通 run Hook 的覆盖范围。`ephemeral=True` 默认跳过 registered/turn extra hooks [N09]，所以“运行临时，不落库”不等于“依然执行强制 Hook”。现有 SDK 使用 persistent SessionPolicy 时还有独立 disabled_tools 限制视图 [N50]，这一步会重新创建 Registry，需要传递强制执行策略。

本次命令行为验证只在临时 workspace 中执行帮助、创建一个无害 trigger、验证 shell 拒绝。Dream 调度探针仅捕获并立即关闭待调度协程，不启动真实 Dream。其模型/文件副作用是依据 handler 和 build_dream_tools 源码确认的条件路径，不能描述成已经执行的业务攻击。

### 3.8 通用 Tool 代理的原生兼容性反例

首轮提出的通用注册包装存在以下可复现问题：

1. `MCPProvider._attach_reconnect_handlers` 只对 `_MCPWrapperBase` 实例设置回调 [N60]。普通 `Tool` 代理即使有 `__getattr__` 也无法通过该类型判断。
2. `_refresh_session_after_termination` 要求刷新后返回对象仍为 `_MCPWrapperBase` [N62]，因此“仅手动转发 set_reconnect_handler”不足以解决。
3. `_tool_belongs_to_server` 对原生 MCP Tool 使用 `_server_name`，对未知对象退到名称前缀 [N61]。真实 wrapper 将长名称限制到 64 字符并加哈希；代理后的名称可能不再包含完整 server 前缀，因此服务归属和 close/unregister 都会失效。本次用 80 字符 server 名、假 session（不发任何 RPC）复现：原生对象可正确识别/设置回调，代理对象不可，aclose 后留下注册项。
4. trusted shell 命令要求具体 ExecTool 并调用另一个方法 [N58]；Tool 基类自己的 read_only 等实现也不会经 `__getattr__` 转发。不能宣称一个通用代理可兼容全部原生 API。

据此撤回通用包装为主方案的建议，采用主设计 U0：保留 native Tool，最小扩展统一执行 seam，并让 SessionPolicy 的过滤 Registry 保留同一准入。当前代码没有 U0 的新方法；本次没有实施任何 native 补丁。双 Registry 镜像、动态伪造类型和全局 monkeypatch 不作为退路。

### 3.9 清理总期限、计量与展示语义

`AgentLoop._aclose_unlocked` 会等待 `_background_tasks` 完成后再关闭子 Agent/exec/provider/session [N63/N64]。该等待没有内部总超时；`RunStream.aclose` 同样取消后直接等待任务 [N65]。当前平台又在 shield 内 await bot.aclose，所以“已有 shield”和“已有有界关闭”不能互换。本次真实 bot 探针创建仅等待 Event 的受追踪任务，证明 close 在 Event 释放前保持等待，释放后正常完成；未人为制造无法回收的任务。

native Provider observer [N68] 是已执行调用后的 fail-open 通知。本次假 Provider 走真实 base safe/retry 后，observer 抛 RuntimeError 仍返回成功，且外部调用计数已增加；另外普通控制类 RuntimeError 在 base/fallback [N69] 中被转换成模型错误。真实 Runner + fake Provider 的 retry 探针证明：一次 before_model_request 对应两次 Provider 尝试。这些结论均不需要真实模型额度。

`SDKStreamingHook.before_execute_tools` 在执行/校验之前给整批请求发送 `tool.started` [N70]。这表示模型已请求，不是准入完成或副作用开始；治理事件/UI/工具 Span 必须区分 requested、admitted/executing 和 blocked。将模型计划、执行事实和计量来源混为一体会导致拦截动作仍显示“已执行”。

### 3.10 数据范围实证与原生已有防线

原生不是完全没有历史可见性规则：SessionTypes.public_history [N66] 排除不公开的 native 类型，HistoryReader 排除当前 session、隐藏和 command 消息 [N67]；这些规则不是 AgentCore 的 tenant/user RBAC。临时 SessionManager 探针存储 synthetic 用户 B 的公开会话和一个未知私有 native 类型，会话 A 的 RequestContext.attributes 带 synthetic 用户 A 后，read/search 仍能看到 B 的 canary，私有 native 类型则被拒。证明 user attributes 不会自动授权过滤，同时确认 native 原有过滤仍有效。没有读取真实用户会话，也没有进行数据库/API 渗透。

绑定 config 的 parent 决定 runtime_data_dir，SessionLocation 还在 sessions_root 下按 workspace ID 划分存储 [N74]。因此精确边界是 tenant/agent 实例内的同一个 workspace 命名空间，不能将文件位置扁平化理解为只有一个 sessions.json；这一附加 namespace 同样不含平台 user ID。Agent 的 MEMORY/SOUL/Skills 文件位于共享 workspace；关闭 nanobot logger 不会对原生 SQLite/工具结果文件自动脱敏，原生数据仍应视为内部敏感数据，不纳入公开历史/Trace。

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
| F02 | N14–N16；只覆写 Registry.execute | 正常 Runner 绕过；U0 统一执行准入 | 本次真实 execute_tool_calls 证明 Registry.execute 未调用；2.4 验证副作用为零 |
| F03 | A05/A13/N25–N27/N33/N66/N67；两用户共用 shared Agent | native public_history 与 API user 范围不同；默认不开放跨会话操作并复核共享 memory | 本次 synthetic native 会话探针已复现；未读取真实用户数据；2.4/2.7 再验证双身份 API/模型输入 |
| F04 | N19/N20；父级注入 Registry/Hook | 子任务不继承，可能绕过工具和预算 | 本次装配探针确认独立 Registry；2.4 接入 U1 后跑子任务真实调用 |
| F05 | N10/N12/N23/N24；Goal/续跑/迭代耗尽 | max_iterations 不能等于硬预算；独立模型准入 | 2.5 模拟持久 Goal 和收尾请求，看 Provider 计数 |
| F06 | N37–N45；摘要/retry/fallback/内部发送 | Token/尝试少计或控制异常被转换；区分 logical/attempt/wire | 2.5 对各入口受控 HTTP 计数；Provider 覆盖清单不能遗漏 |
| F07 | A04/N28–N31/N48；MCP 启用及重新发现 | 当前缺装配；后续动态资源/prompt/碰撞可能脱管 | 2.8 真实本机 MCP，显式名单和重连晚注册测试 |
| F08 | A05–A08/A10/N02/N21；生成器跨 Task、取消/半初始化 | token reset 错误、共享可变状态、资源残留 | 2.2/2.5 多 Task 交错、构造中途失败和有界清理 |
| F09 | A09–A12/N38；增加 Hook 或覆盖 observer | 重复 Generation/Token、丢新字段、敏感数据出口 | 2.11 Span/usage 精确断言和 OTLP canary |
| F10 | N46/N47/D05/D06；同工具多次调用 | 重建已有防护或误判合法 polling | 2.6 正反例、局部窗口、成功重置、参数差异 |
| F11 | N32/N33/L04/D09；Skill enabled/覆盖/prompt 注入 | 指令被误当权限；不可用 Skill 仍提示工具可用 | 2.9 受控发布、显式调用、disabled、未授权工具拒绝 |
| F12 | A06/N70 及 frontend/src/chat-stream.js；新增平台事件 | unknown 被丢；native started 不等于实际执行 | 2.10 同步 DTO/解析/store，验证 requested/blocked/执行事实 |
| F13 | A03/A05/N33–N37；模型窗口默认值/共享记忆/大结果失败 | 输入过大、跨用户模型信息泄露或上下文损坏 | 2.7 窗口、配对、存储失败和数据作用域测试 |
| F14 | 快照 manifest/N04/N19/N20；替换同版本 SDK | 接口漂移且缺上游追溯；不能以版本号替代指纹 | 本次 107 个 AST 锚点；后续补丁独立记录并重建 hash |
| F15 | N49/N51–N59；命令在 Runner 前分流 | trigger/重置/摘要/独立 Dream 越过工具级约束 | 无害命令探针已复现；2.4 SDK 输入前统一命令准入 |
| F16 | N50/N60–N62；通用代理和受限视图 | MCP重连/归属/关闭失效，或过滤时丢 interceptor | 通用代理反例已复现；U0 保留原生实例并传递准入 |
| F17 | A05/N56/N63–N65；裸task/无限等待 | close 无总期限或遗漏后台任务；不能仅靠 shield 保证释放 | 追踪/等待行为探针已验证；2.2/2.5 定义所有权、清理期限和不可复用状态 |

F03 已有 synthetic native 复现，仍未进行业务数据渗透；F07 的动态 MCP 旁路是启用后需要预防的风险，当前平台 MCP 没有运行；F16 是本次拒绝的设计方案兼容性问题，当前没有部署该代理。风险标识不能写成已经修复或已经发生的事故。

## 6. 本次行为探针与限制

[审查测试](../backend/tests/test_phase2_source_audit.py) 使用独立 Python 进程导入本地真实 SDK，避免现有测试中的模块 stub/monkeypatch 影响结论：

1. 工具调度：普通 Registry 子类记录 execute 调用；真实 execute_tool_calls 执行一个无外部副作用的测试工具，证明 Runner 路径直达 Tool，Registry.execute 计数为零。
2. Hook 语义：同一工具前置 Hook 默认异常隔离后仍执行，reraise=True 时异常传播且工具执行计数为零。
3. 平台实际装配：临时 workspace + 无效本机模型地址（不发送请求），确认 7 个主工具、空子 Registry、MCPProvider 未装配及迭代参数 20；finally 关闭 bot。
4. 107 个源码符号和行号、两个审查文档本地链接由测试自动解析验证，缺失引用会失败。
5. 真实 SDK 的命令分流、独立 Dream 文件工具构建、factory 失败/ephemeral 跳过行为，以及无网络的 MCP 代理身份反例。
6. 临时 SessionManager 中原生可见性与平台 user attributes 不等价的 synthetic canary 验证。
7. 真实 Provider 基类/Runner 的 observer 容错、逻辑请求与 retry 次数差异、base/fallback 错误转换。
8. Dream handler 的任务创建入口与真实 bot 的追踪后台关闭等待语义。调度探针截获/关闭协程，等待探针在 finally 释放 Event 并等待 close 完成。
9. SDK 批次流 Hook 在工具查找/准入前已发 started：未注册工具也会出现此请求事件，执行计数仍为零。所有探针先验证实际 import 来自本项目固定 editable 目录，避免误测同版本的其他 SDK 安装。

这些探针记录当前快照的事实；将来实施 U1 等补丁后应同步更新本审查的“当前/已实施”状态及断言，不能为了让旧探针通过而保留已修复旁路。测试不证明任意外部插件/Provider/MCP 的行为，也不替代阶段业务验收。全部结果及环境限制见主设计第 16 节。

## 7. 许可证、补丁与回滚边界

三份 [nanobot 许可证](../references/nanobot/LICENSE)、[Learn Claude Code 许可证](../references/learn-claude-code/LICENSE)、[DeerFlow 许可证](../references/deer-flow/LICENSE) 均保留原文与版权。本次没有复制原实现进入平台功能代码，也没有更改参考快照。

后续优先 public SDK/adapter。U0/U1/U2/U3 候选只在主设计中记录，不是本次已经增加的原生接口；实施时逐项记录具体补丁、默认兼容性、测试和回滚提交。AgentCore 每个任务独立 commit，保留工作区既有改动，不使用 git add 全仓库或重置用户暂存区。Task 2.4 已按用户授权实施 U0 和最小 U1，详见补丁记录；Task 2.5 随后实施 U2；U3 未实施。
