# Phase 2 Agent Harness 技术设计与实施计划

> Task 2.1 审查交付，2026-11-19。用户已指示继续 Task 2.2 和 Task 2.3；基础上下文/状态实现见 [Task 2.2 实施记录](phase2-task2.2.md)，生命周期适配见 [Task 2.3 实施记录](phase2-task2.3.md)。工具治理与原生 U0/最小 U1 已按用户授权实施，见 [Task 2.4 实施记录](phase2-task2.4.md)；根预算与期限见已实施的 [Task 2.5 记录](phase2-task2.5.md)；无效工具循环检测见 [Task 2.6 记录](phase2-task2.6.md)；新事件和其余扩展仍为提案。

2026-11-20 已按用户授权完成 [收敛](phase2-convergence.md)：业务库迁移与真实启动验收、实际工具执行 Span 及拦截计数修正，并明确 G-MEM/G-TOOLS/G-CHILD 三个后续验收门。随后已单独授权并实现 [Task 2.7](phase2-task2.7.md) 的私有命名空间、配置/可信上下文与当前范围 G-MEM 自动化验收；随后按授权实现 [Task 2.8](phase2-task2.8.md)：受管 MCP 登记/选择、原生连接生命周期与根运行只读知识示例；G-TOOLS 的此只读子集已具备自动化证据，待用户审查。[Task 2.9](phase2-task2.9.md) 随后实现可信技能发布/选择和 business-research；[Task 2.10](phase2-task2.10.md) 的能力管理 UI、版本化事实流、预算/停止原因及真实浏览器验收已完成；[Task 2.11](phase2-task2.11.md) 随后完成根汇总、调用关联和实际 OTLP 基线；[Task 2.12](phase2-acceptance.md) 已按用户授权完成当前开放范围的对照/故障/全回归自动验收，待用户人工审查；真实子 Agent 仍关闭，未宣称完整多 Agent 或生产业务验收。

## 1. 审查范围与结论

本次以 AgentCore 基线提交 `2f76f768ce47fb4b0e7b8a33f69b165408b1d164` 的运行代码及本地三个参考快照为依据，审查平台入口、原生 SDK、Loop/Runner、工具装配和执行、子 Agent、上下文/记忆、MCP、Skills、异步清理、前端 SSE 和 Phase 1.5 Langfuse。逐项源码位置见 [源码证据与风险清单](phase2-source-audit.md)。未把参考项目中的教学接口或 LangGraph Middleware 当作 nanobot API。

主要结论：

1. 保留 nanobot 作为唯一 Agent Runtime，不另写 Agent Loop、Hook 总线、工具注册表、MCP 客户端或压缩器。平台增加执行控制与管理适配层。
2. 主链是 `prepare_chat → ChatRun → ConfiguredNanobotRuntime → NanobotRuntimeAdapter → Nanobot → AgentLoop → AgentRunner`。现有边界适合接入 Harness，数据库业务消息和原生模型历史继续各司其职。
3. `CompositeHook` 默认隔离异常，虽然支持 `AgentHook(reraise=True)`，Hook 工厂构造失败仍会被忽略。普通 Hook 不能成为唯一强制治理机制。
4. 正常工具执行会由 `prepare_call()` 获取实例后直接 `tool.execute()`。只覆写 `ToolRegistry.execute()` 会被绕过。补查进一步证明通用 Tool 代理会破坏原生 MCP 类型检查/重连，因此主方案改为保留原生实例，在统一执行处增加最小原生扩展，详见第 6 节；撤回首版的通用注册包装推荐。
5. 子 Agent 独立创建 Registry 和 Hook 链，不继承父级扩展工厂。启用受治理的子 Agent 前，需要一个最小原生装配扩展，不能靠给父 Agent 传 `hooks` 宣称覆盖完整。
6. `max_tool_iterations=20` 是原生循环参数，Goal 续跑、收尾、重试、上下文摘要都使它不等于实际 LLM 请求总数。预算要独立于原生轮次。
7. 当前原生工具实际仍有 7 个，且实例目录按 tenant/agent 共享。跨会话读取和 Agent 级记忆尚未绑定平台 user 访问范围，不能把 API 层归属校验等同于模型工具层隔离。
8. 继续复用 Phase 1.5 的 Run Trace、原生 Generation、工具 Observation 和导出脱敏。执行预算账本与 Langfuse 展示应使用统一事实来源，但观测故障不能决定准入。
9. 核心 slash commands 在 Runner 之前分流；`/trigger` 可直接写入 workspace，Dream 可创建不受主工具开关约束的文件工具，并使用未加入 Loop 追踪集合的后台任务。必须在 SDK 输入边界增加命令级准入；不能只治理模型生成的 tool_calls。

### 1.1 本次实际修改范围

以下记录 Task 2.1 两次提交（`0078727`、`b7bd695`）的历史交付范围，Task 2.2 的实际变更另见实施记录：

| 文件 | 作用 |
| --- | --- |
| `docs/phase2-harness-design.md` | 本设计、逐任务计划、验收标准和真实验证记录 |
| `docs/phase2-source-audit.md` | 固定版本、源码符号定位、调用链、风险和扩展边界 |
| `backend/tests/test_phase2_source_audit.py` | 审查材料链接/源码锚点校验，以及当前 SDK 行为的隔离进程验证 |

Task 2.1 未修改功能代码、依赖或三个参考快照，未进行数据库迁移，未提前实现 Task 2.2。未包含工作区已有的 `.gitignore`、`AGENT.md`、`AGENTS.md`、实验目录和 `docs/test.txt` 改动。测试产生的临时库、临时目录和构建产物不作为功能交付。

### 1.2 版本与可重现性

nanobot 版本为 `0.4.1`，实际 editable 路径为 `references/nanobot`。同版本 PyPI 包不能替代这个快照。三个目录没有独立 Git 元数据，不能对其执行 `git rev-parse HEAD` 后把父仓库提交误记为参考项目的上游提交。

以 [upstream-versions.json](upstream-versions.json) 的 tracked-files SHA-256 固定源码，以 [requirements-local.lock](../backend/requirements-local.lock) 固定本地验证环境。`scripts/verify_upstreams.py` 已验证三份源码一致。现有工具只校验 Git 跟踪文件，不包含未跟踪插件、用户工作区文件或外部 MCP 服务；执行装配探针用于补充这一边界。

Learn Claude Code 同时存在旧 `agents/` 系列和新 `s01…s16` 系列。本次主要参考实际的 `s03_permission`、`s04_hooks`、`s06_subagent`、`s07_skill_loading`、`s08_context_compact`、`s14_mcp_plugin`、`s15_integrated_harness`、`s16_workflow_runtime`，不混用旧目录编号。

## 2. 当前系统调用链和能力边界

### 2.1 请求、鉴权与会话

```mermaid
flowchart TD
  UI[Vue Workbench / Fetch SSE] --> API[POST /api/v1/chat 或 chat/stream]
  API --> Prepare[prepare_chat: 身份、归属、配置、会话互斥]
  Prepare --> DB[(MySQL: 用户可见消息与业务归属)]
  Prepare --> Chat[ChatRun: 幂等结束与消息落库]
  Chat --> Runtime[ConfiguredNanobotRuntime: 单 worker 全局锁]
  Runtime --> Assembly[build_bot: Config / Provider / Registry / Goal]
  Assembly --> Adapter[NanobotRuntimeAdapter]
  Adapter --> SDK[Nanobot.run / run_streamed]
  SDK --> Loop[AgentLoop.process_direct]
  Loop --> Runner[AgentRunner.run]
  Runner --> Context[ContextGovernor / Consolidator]
  Runner --> Provider[Provider 重试与模型服务]
  Runner --> Tools[execute_tool_calls]
  Tools --> Tool[Tool.execute]
  Tool --> Child[SubagentManager: 独立 Registry 与 Hook]
  Child --> Runner
  Loop --> Native[(nanobot Session 与原生文件存储)]
```

`prepare_chat()` 在提交用户消息和 assistant 占位记录后释放数据库锁，不跨外部模型等待持有数据库事务。`ChatRun.finish()` 以锁和 `terminal` 标记幂等完成；启动恢复将残留 streaming 记录标记失败，不恢复模型任务。后续不得把 MySQL 中展示用历史再次回灌 nanobot。

这张图是普通模型请求主链。命令会在 `AgentLoop._dispatch_command` 提前返回或改写输入；`/dream` 另行创建 ephemeral run 与独立工具。完整分流表见附文第 3.7 节，不能把所有输入都视为必经 AgentRunner。

`ConfiguredNanobotRuntime._lock` 当前串行化所有会话，而不只是同 session。这是本地单 worker 的明确限制。Task 2 不应顺带改造成多 worker 调度器。确有并发需求时，需另行设计租户/Agent 目录写入、Session 存储和应用关闭协调，不能只删除锁。

### 2.2 SDK 与生命周期

`Nanobot.run()` 在当前任务执行；`run_streamed()` 创建后台任务并返回 `RunStream`。平台 SSE 为每次 `anext()` 再创建任务。因此异步生成器前后可能不在同一个 Task 中执行，不能把 ContextVar token 或 OpenTelemetry 上下文管理器跨 `yield` 保存。

现有清理顺序是流生成器关闭、handle 关闭/等待、bot 关闭，再完成 Trace；取消清理由 AnyIO shield 保护。但 shield 不代表有界：`RunStream.aclose` 等待 SDK Task，`AgentLoop._aclose_unlocked` 等待追踪后台工作均没有内部总期限；`cmd_dream` 直接 create_task 还可能逃出追踪集合。Harness 必须沿所有权顺序扩展，为执行和清理分别设置期限，并在允许后台能力前解决遗漏追踪。Task 2.1 基线的 `build_bot()` 位于回收块之前；Task 2.2 已为成功构造的 Provider/Loop 增加临时所有权及异常关闭，Task 2.5 已在平台 owner 层增加执行/清理总期限与清理隔离，native close 本身仍保留原语义。

原生生命周期包括：`before_run`、`after_run`、`on_error`、`on_finally`、`before_model_request`、`before_iteration`、流与推理回调、工具批次/单次回调、`after_iteration`、`finalize_content`。Run 级 context 是快照；不能假定改写它会改变真实执行状态。`before_model_request()` 没有请求参数，观察的是准备后的逻辑请求，不包含 Provider 内部每次物理尝试。

### 2.3 当前工具装配实测

本次使用临时 workspace、无网络调用的 `build_bot()` 真实装配结果：

| 范围 | 工具/状态 | 结论 |
| --- | --- | --- |
| 主 Agent | `create_goal`, `message`, `read_session`, `search_sessions`, `send_session_message`, `subagent`, `update_goal` | 关闭 exec/file/web 不等于无工具 |
| 子 Agent | 空 Registry | 当前配置仍可创建纯 LLM 子任务，不等于关闭子 Agent |
| MCP | `NoneType`，未装配 `MCPProvider` | 只把配置中的 `mcp_servers` 改为非空不能使当前 `build_bot()` 自动接通 MCP |
| 迭代 | `20` | 不构成物理请求或共享 Token 上限 |

`ToolLoader` 自动发现内置类，也加载 `nanobot.tools` entry points。未知插件默认不得进入受治理生产配置；仅隐藏工具 schema 不是执行授权。工具可声明 `read_only`、`exclusive`、`concurrency_safe`，执行适配必须保持这些属性，不能把全部工具强行并行化。

这里的 7 个工具仅指普通主 Agent。`MemoryStore.build_dream_tools()` 不经过 ToolLoader，另外创建 `read_file/edit_file/write_file/apply_patch`，不读取平台的 file enable 开关。构造探针已验证这一差异，未执行 Dream 或文件写入工具。`message` 工具当前只向 native bus 投递，平台未启动 native channel consumer；工具返回发送成功不能被当作用户已收到消息。

### 2.4 原生上下文、MCP、Skills

上下文已有 `ContextBuilder`、`TranscriptBuilder`、`ContextGovernor`、`AutoCompact`、`Consolidator`、工具结果预算和大结果文件引用。应复用原生输入窗口、输出预留、配对修复、摘要和 Provider 原生 compaction。这里的“上下文预算”解决单次输入大小，执行 Budget 解决整次 run 消耗，两者不可混淆。

MCP 已有 `MCPProvider.from_config/connect/reload/runtime_status/aclose`，拥有连接和动态工具注册；`connect_mcp_servers()` 支持 stdio、SSE、Streamable HTTP，并包装 tools/resources/prompts。`enabled_tools=["*"]` 会开放所有能力；受限工具列表会排除资源和 prompt。平台管理层采用显式列表，不能让发现失败退化成 `*`。Task 2.8 已在 `build_bot()` 为选中能力补齐原生 MCPProvider 装配；发现使用内部全量列表，再经注册过滤器精确准入三类能力，不向模型开放通配符。

Skills 已有 workspace/plugin/builtin 来源优先级、元数据、依赖检查、disabled list、摘要渐进加载、always skill 与 `$skill-name` 显式加载，以及 ContextVar 快照。Skill 是指令内容而非独立授权能力；启用 Skill 不得自动授予其请求的 Shell、MCP 或跨会话权限。目前 file 工具关闭时，摘要提及的渐进读取不一定可执行，应优先使用原生显式加载并清楚显示不可用依赖。

## 3. 风险分级与先决条件

详细证据、发生条件和验证见附文 F01–F17。这里的 P0 表示在宣称“受治理执行”前必须解决，**不等于已确认发生线上安全事故**。

| 编号 | 风险 | 优先级 | 计划处理 |
| --- | --- | --- | --- |
| F01 | 默认 Hook 异常被隔离；工厂失败被跳过 | P0 | Task 2.3 观测容错；Task 2.4 执行入口拒绝缺失策略 |
| F02 | Runner 直接 Tool.execute 绕过 Registry.execute 覆写 | P0 | Task 2.4 最小统一执行扩展 U0，覆盖普通和动态工具 |
| F03 | 跨会话工具缺少平台 user 校验；Agent 目录共享 | P0 | Task 2.4 默认拒绝跨会话工具；Task 2.7 复核记忆共享 |
| F04 | 子 Agent 自建 Registry/Hook，不继承治理 | P0 | Task 2.4 最小装配扩展，未完成时不允许创建子任务 |
| F05 | Goal 续跑、收尾和重试突破普通轮次认知 | P0 | Task 2.5 独立准入与共享账本；Goal 默认不开放 |
| F06 | 摘要、重试、fallback、Provider 内部请求计量缺口 | P0 | Task 2.5 模型调用准入；明确物理请求计量边界 |
| F07 | MCP 动态工具/资源/prompt、重连及命名碰撞 | P0 | Task 2.8 同一执行准入；显式 allowlist 与唯一标识 |
| F08 | ContextVar 跨 Task reset、子任务存活与清理 | P0 | Task 2.2/2.4/2.5 清理与取消集成测试 |
| F09 | 扩大埋点会重复 Generation/usage，导出器过滤新字段 | P1 | Task 2.11 复用并扩展白名单 |
| F10 | 原生已有局部重复调用防护，新增检测可能误杀 | P1 | Task 2.6 补充通用签名、轮询豁免和有界窗口 |
| F11 | Skills 来源和可用性不等于可信、可执行或授权 | P1 | Task 2.9 受控发布与能力独立校验 |
| F12 | 新事件不能仅新增后端 Literal，前端会忽略未知类型 | P1 | Task 2.10 同步更新解析器/状态/展示/测试 |
| F13 | 默认上下文窗口、模型内部存储与共享记忆需治理 | P1 | Task 2.7 保留原生历史且明确数据作用域 |
| F14 | 固定快照缺可靠上游 commit；私有装配点易漂移 | P1 | 快照契约测试、补丁记录、升级前重审 |
| F15 | 命令提前分流，可写配置/重置/摘要/创建独立 Dream 任务 | P0 | Task 2.2 定义输入种类与命令能力；Task 2.4 SDK 调用前拒绝未开放命令 |
| F16 | 通用代理破坏 MCP 类型/身份；临时 Registry 可丢治理配置 | P0 | 放弃默认通用代理；U0 保留原生 Tool，限制视图继承准入对象 |
| F17 | shield 与 native close 不保证总期限，Dream 任务不受追踪 | P0 | Task 2.2 定义收尾所有权；Task 2.4 禁止裸后台；Task 2.5 加清理期限 |

Task 2.2 可以先建立上下文和状态；在 Task 2.4/2.5 验收之前，只能称“基础设施已接入”，不能宣称准入和预算已生效。MCP、插件和业务 Skill 的能力开放依赖治理验收，禁止提前启用。

## 4. 目标架构与开发边界

### 4.1 三层分工

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| 平台业务层 | 身份、会话归属、配置管理、消息落库、前端 DTO | 编写模型循环或保存第二份模型历史 |
| AgentCore Harness | 运行状态、政策快照、强制准入、预算、循环判定、管理适配、治理事件 | 替换 native Registry/Hook/MCP/Skill/压缩机制 |
| nanobot Runtime | Loop/Runner、Provider 重试、原生工具装配执行、子任务、上下文与存储 | 推断 AgentCore 的用户权限和业务预算 |

提案代码目录控制在 `backend/app/harness/` 下，按功能落地再创建文件，不预建空框架：

```text
backend/app/harness/
  context.py       # HarnessConfig / RunContext / RunState / BudgetState
  controller.py    # 单次 run 所有权、停止决定、期限和终态
  hooks.py         # 原生 AgentHook 适配；普通观察和必要检查点
  governance.py    # 输入/工具准入策略；对接 native 执行扩展
  budget.py        # 预留、结算、LLM 调用适配
  loops.py         # 有界重复/振荡检测
  managers.py      # 初期 MCP/Skill 配置与 native 委托；过大时再拆分
```

上述为候选文件，不要求一次创建。事件 DTO 复用/扩展 `runtime/types.py`；脱敏复用 `runtime/privacy.py` 和 `observability/privacy.py`。不引入通用 DI 容器、插件市场、消息队列或 LangChain/LangGraph 依赖。

### 4.2 单次运行上下文与隔离

拟定 `RunContext` 仅包含服务器生成且已校验的信息：`run_id/session_id/tenant_id/user_id/agent_id`、`parent_run_id`、`scope_id`、不可变策略快照/版本、单调时钟起点与 deadline、共享 BudgetState、停止决定。禁止保存 API Key、ORM Session 或完整对话供所有 Hook 任意读取。必要密钥只存在原生 Provider/MCP 的私有运行配置中，不能进入 attributes、事件或 Trace。

主子 Agent 用不同 `scope_id` 和局部检测历史，共享根运行预算和取消树。ContextVar 只作为查找通道，真实所有权由 controller 持有。`asyncio.create_task()` 复制上下文但共享可变对象引用，复制 token 不等于隔离预算：共享账本必须有锁，局部计数必须另建。

同步入口在同一 Task 内 bind/reset；流式入口优先在 SDK 任务创建的词法作用域中 bind，再由该任务继承；或者传受信 attributes 里的不含秘密的句柄，由原生 turn factory 在执行任务中取得上下文。不能在异步生成器首次 `yield` 前 bind，然后在另一个 `anext` Task 中 reset。对象字段显式传入负责清理，取消时不依赖 ContextVar 尚在当前 Task 可见。

暂时保留单 worker 全局互斥。并发测试可直接运行 controller/子 Agent 测试场景，证明逻辑隔离；不把这些测试误写成平台已支持同时执行多个 run。

### 4.3 状态机与终态

拟定状态：`created → queued → running → stopping → completed | failed | cancelled`。`stop_reason` 独立记录 `completed`、`budget_exceeded`、`deadline_exceeded`、`loop_detected`、`policy_denied`、`provider_error`、`client_disconnected` 等固定枚举。Task 2.2 定义，Task 2.4 起才产生治理终止。

使用 `RunOutcome` 作为内部最终事实；单次工具被拒可向模型返回结构化错误并继续，整次预算/期限耗尽必须置根 stop flag，取消未执行工作，不额外请求模型总结。不能以一般工具错误字符串代表 run 已停止。SDK 捕获异常后返回错误或收尾被吞并时，平台仍根据根停止决定生成真实终态，不能伪报成功。

保留现有 `run.completed/run.failed` 终态事件和 DB `completed/failed/cancelled`；Task 2.5 已将治理提前停止映射为 `run.failed + 固定 code/stop_reason`，保留已产生文本，DB 仍是 failed，并通过 `ChatRun.finish()` 的安全 error_code 白名单及 0004 CHECK 迁移持久化。Harness 开启时原生 `max_iterations` 视为 budget_exceeded；关闭时兼容原行为。客户端主动断连通常无法再接收终态，但 DB 与 Trace 必须完成 cancelled。

终态只由 controller 生成一次；Hook 只能提交事实和建议，不直接结束 DB/Trace。取消与超时竞态采用锁内 first-writer-wins 的停止决定，原始运行结果单独保留供内部诊断；清理故障可以使未结束的成功运行失败，不能覆盖已确定的用户取消原因。强制停止后不再准入新工具或模型请求。

### 4.4 配置策略

拟定 `HarnessConfig` 为 Pydantic 模型，严格校验未知字段、范围与相互依赖。服务端默认配置加已授权 Agent 配置产生每 run 不可变快照；请求 body 不接受任意工具列表、Python import 路径、Hook 类名或高于服务端上限的预算。能力权限由服务端 policy 限定，Agent 自定义值只能收紧。

最小配置组：执行治理启用、工具允许列表/超时、最大模型尝试/工具调用/子任务数、执行期限、可选 Token 阈值、循环窗口/阈值、原生上下文参数、MCP server 和 Skill 受控选择。每个字段要有实际消费者和测试；没有实现的字段不暴露。观测开关仍使用 Phase 1.5 启动配置，不复制一套。

Task 2.2 初期使用服务端设置，不引入新表。Task 2.8/2.9 的非秘密 MCP/Skill 选择与版本配置采用服务端受管 JSON 文件，置于现有 data_dir 的独立配置区，通过现有 Agent `resource()`/`require_resource_manager()` 鉴权，临时文件原子替换、锁内更新、下一 run 生效，禁止运行中热改。外部 MCP 凭据只接受管理员预置的环境引用，按单次连接解析，不写回配置和 API 响应。暂不复制模型凭据表为通用 secret vault；确需数据库化配置时再单独提交迁移方案。

### 4.5 兼容与发布

每项功能默认值、配置说明、异常语义与回滚点随对应任务提交。初期 Harness 关闭保留 Phase 1 行为；开启强制模式后缺上下文、未知工具、未知来源都拒绝。治理安全修正（例如默认不提供跨会话工具/Goal）应作为明确行为变化验收，不能声称完全无行为变化。

保留原生路径和 session key，避免 Task 2.2 静默迁移历史。后续隔离调整不得猜测共享原生历史属于哪个用户。已有共享记忆只在显式标记为共享知识的 Agent 使用；私有执行应迁入新命名空间、旧数据只读保留，归属无法确定的数据不自动复制。

## 5. Lifecycle Hooks 设计

复用原生 `AgentHook`、`AgentTurnHookFactory`、`CompositeHook`。平台普通 Hook 用于安全指标、治理事件投影、耗时与状态观察；默认失败隔离，不能阻塞强制准入。保持现有 `ToolObservationHook` 的职责，不在新的 Harness Hook 再创建相同工具 Span。

原生 `reraise=True` 可用于必要检查点，例如 `before_model_request` 发现根 stop flag 时尽快中止，以及 `before_execute_tools` 的批次状态检查；它是辅助防线，不是执行准入和模型准入的替代。所有强制对象在 run 创建时完成构造/验证，不能把安全策略创建放进会吞错的普通 hook factory。ephemeral 默认跳过额外 Hook，不能在临时运行中默认依赖这些检查；本阶段不开放未经验证的 Dream ephemeral 路径。

Hook 顺序固定：原生进度/SDK捕获 → 平台普通观测 → 必要检查点（具体落点在执行适配层验证）。终态 Hook 不能再准入工作，收尾必须幂等且有界。工厂异常、正常异常、`CancelledError`、`on_finally` 二次异常分别测试，不能为“强制执行”滥用 `BaseException` 来穿透所有错误处理。

## 6. Tool Governance 与所有执行入口

### 6.1 保留原生 Tool 的统一执行扩展（修订方案）

补查证明首版通用 `GovernedTool(Tool)` 代理不是透明适配：`MCPProvider._attach_reconnect_handlers` 和 `_refresh_session_after_termination` 使用 `_MCPWrapperBase` 实例检查；长 server 名称被截断加哈希后，代理还会使服务归属与清理的名称前缀退路失效。`cmd_user_shell` 也检查具体 `ExecTool` 类型并调用 `execute_to_completion`，不经普通 execute。因此不以 `__getattr__`、伪造 `__class__` 或双 Registry 镜像掩盖类型问题。

主方案是 U0：在 native ToolRegistry 中增加可选异步执行 interceptor、一个执行已准备调用的方法，以及保留 interceptor 的受限视图。**上述 API 在 Task 2.1 时为提案，现已在 Task 2.4 以显式 U0 补丁实现**；修改边界及原始/当前指纹见 [补丁记录](upstream-patches.md)。平台只实现 interceptor 的策略，不重写 Registry、schema 校验或调度器。

拟定调用关系：`Runner → native prepare_call → native before_execute_tool → registry.execute_prepared(native_tool, params, call_id) → platform interceptor → native_tool.execute`；`registry.execute(name, params)` 复用相同 prepare/execute_prepared。原生参数错误仍使用原生校验返回，单独记录无效调用尝试。一次准备只校验一次，原生 Tool 对象、并发标记、MCP 身份与 schema 不变。动态 MCP 注册仍加入同一个 native Registry，自然进入同一 interceptor。

`_restore_turn` 已在 Task 2.4 改为调用保留同一 interceptor 的 `restricted(disabled_names)`；过滤后可见工具减少、执行策略不会丢失。子 Agent factory 同样构造带 interceptor 的 native Registry。两入口对无 run context 都拒绝，控制类停止异常在 native dispatch/registry 的一般错误转换之前显式透传；单工具 policy deny 则返回原生 `ToolResult.error(..., error_code="policy_denied")`。参数检查后不能改写原始入参扩大权限。

准入顺序：有效 RunContext → 根停止/期限 → 受信工具来源和策略允许 → 参数/目标范围 → 循环检测 → 锁内预算预留 → 超时内原生 execute → finally 结算和释放。Tool 内部实现继续受信；任意代码自行调用裸 `tool.execute()` 不在这个 interceptor 内。平台代码必须禁止新建这样的执行入口，现有命令及 Dream 的额外入口按第 6.4 节关闭，不能在报告中宣称裸对象可直接受控。

U0 未实施或验证不通过时不启用强制模式；若人工审查不接受此小补丁，则维持当前关闭扩展能力的状态，不能回退为已证实不透明的通用代理。只有通过原生类型、身份、重连、缓存和清理契约的专用适配器，才可作为替代方案重新评估。

### 6.2 覆盖矩阵

| 入口 | 执行边界 | 治理方案 | 未完成时行为 |
| --- | --- | --- | --- |
| 主 Runner 工具调用 | `prepare_call → execute_prepared → tool.execute` | U0 统一 execute_prepared；native Tool 不变 | 强制模式不启动 |
| Registry 直接 execute | Registry 原有便捷入口 | U0 复用同一 interceptor，不重复扣减 | 缺 context 拒绝 |
| 内置/entry-point 插件 | ToolLoader.register → native Tool | schema/注册原生复用，执行按来源 allowlist | 未知插件拒绝 |
| MCP tools/resources/prompts | 原生 MCP wrapper.execute | U0 同一 interceptor，保留 server 与原始 capability 身份 | 显式列表外不装配 |
| SessionPolicy 受限视图 | `_restore_turn` 重新建 Registry | U0 restricted 继承同一 interceptor | 缺失策略拒绝 |
| 子 Agent | `_build_tools`、独立 runner.run | 注入 registry factory 与 turn hook factories | 关闭 create，不能降级裸执行 |
| 子任务后台与 send/check | 原生 SubagentManager/Tool | 创建扣总数，执行占并发；owner 和根预算绑定 | 不允许脱离根 run 生命周期 |
| session 读/搜/发送 | 原生 sessions/session_messages Tool | 默认不注册/拒绝；开放需校验每个目标归属 | 不凭参数 session key 授权 |
| Goal、命令、续跑 | GoalExecutionPolicy/命令入口 | SDK 输入前命令准入；不开放 Goal，历史 Goal 受模型准入 | 不能只隐藏 Goal 工具 |
| Dream、显式 tools=、ephemeral | 自建 Registry / 跳过额外 Hook | 当前不开放；将来接入须继承同一策略和取消所有权 | 拒绝入口，不降级执行 |
| 可信本地 Shell 命令 | ExecTool.execute_to_completion | 平台不提供可信 websocket shell；不得伪造 metadata 或解包绕过治理 | 保持关闭 |
| Provider 托管工具 | 远端模型内部执行 | 在模型请求前禁止未受支持的 hosted 配置 | 无法本地逐次准入则不开放 |
| MCP/工具内部网络、Shell 子命令 | 外部服务/受信工具实现 | 服务自身鉴权、目标校验及资源限制 | 不宣称 Python 包装器能约束任意恶意代码 |

统一调用边界无法约束任意插件持有原始对象后自行执行或直接联网。Phase 2 信任受控进程内代码，插件安装/任意 Python 执行不向普通用户开放；这是二次开发边界，不能将其包装为多租户安全沙箱。

### 6.3 最小上游扩展候选

原生 `AgentLoop.from_config()` 已接受 caller-owned Registry、hooks、hook_factories、Provider，不需要重写主 Loop。下表保留 Task 2.1 的候选方案；Task 2.4 已实现 U0 和以 registry factory/创建前 guard 为范围的最小 U1，完整 child 生命周期尚未开放。Task 2.5 已实现 U2，U3 未实施：

| 候选 | 拟修改位置 | 最小目的 | 验收/替代方案 |
| --- | --- | --- | --- |
| U0 | nanobot `agent/tools/{registry,execution}.py`、`agent/loop.py` 的受限视图构建 | 可选执行 interceptor、execute_prepared 和保留策略的 restricted 视图；默认无 interceptor 时原行为不变；控制异常显式透传 | 主 Runner/Registry直调/动态MCP/受限视图同一准入；原生对象身份与重连不变；未验收不启用强制模式 |
| U1 | nanobot `agent/subagent.py`、`agent/loop.py` | 给 SubagentManager 增加可选 registry factory 和额外 turn hook factories，由 AgentLoop 传入；默认行为不变 | 主/子同一准入、缺 context 拒绝、取消清理；若拒绝补丁，则 Phase 2 保持子 Agent create 禁用 |
| U2 | nanobot `providers/base.py`，必要时 `providers/fallback_provider.py` | 增加执行准入/结算公开接口，包围真实 provider attempt；与只读 observer 分离；控制异常不可被重试或 fallback 当成模型错误 | 每次 retry、摘要、子 Agent 都过准入；明确异常透传；若公开 Provider 适配器能完整保留能力并经实测覆盖，则优先适配器 |
| U3（条件） | 各 Provider 实际发送点/Responses backend | 仅在产品要求精确限制每个物理 wire request 时增加发送准入；内部 compaction/协议降级都计入 | 未证明覆盖前只承诺 native attempt 上限，不声称物理 HTTP 上限 |

不使用全局 monkeypatch 修改 `ToolRegistry`/`SubagentManager`，不通过 `bot._loop` 修改生产对象内部结构；本次探针读取私有字段仅用于审查。若 U0/U1/U2 实施，需要在对应任务添加 `docs/upstream-patches.md`，记录原因、原文件与符号、变更、默认兼容性、测试、回退方法和更新后的快照哈希。保留原许可证及版权，不能仅更新指纹掩盖改动。

### 6.4 SDK 输入前的命令级准入

Adapter 在调用 `bot.run/run_streamed` 前检查服务器构造的 RunContext 和输入种类。由 build_bot 在装配时保留 `loop.commands.command_name` 等公开路由方法的引用并传给 Adapter，复用同一 native Router 的规范化与注册事实，不通过生产代码访问 `bot._loop`，不另造 slash-command 解释器。未知 `/path` 仍是普通文本；已注册命令的大小写、空白、`@bot` 变体必须同样识别。

Phase 2 首期默认不透传任何 native 运维命令，返回固定 `command_not_available` 与可理解的说明；已有内容不会误作模型 prompt。后续确需帮助信息可提供平台自己的只读页面；`/new` 的 native 历史重置、`/model` 选择、`/trigger` 创建、`/dream*` 修改共享记忆、`/compact` 摘要和 Goal 都需逐项产品/API 语义及权限验收后才开放。AbortSignal 仍是平台停止方式，不把 native `/stop` 当作平台取消接口。此项行为收紧作为显式安全变更记录。

不能先按字符串粗略过滤再允许 native 路由二次解释。准入还须覆盖 malformed 已知命令并保持 native 校验或固定拒绝；被拒命令不能追加 native 会话历史、改写已有会话/trigger 文件、创建后台任务或调用模型。bot 装配本身的原生存储初始化不应误计为命令执行；API 可继续记录一次固定失败的业务消息，区别于原生状态变更。`/__shell` 在当前平台缺少可信 websocket metadata 且 exec 关闭，已验证无法执行；`/restart` 仅 priority 注册，SDK 当前非 priority dispatch 不会调用其重启 handler，不能误报成已可远程重启。

## 7. Budget Controller

### 7.1 必须区分的计量口径

| 指标 | 定义 | 上限语义 |
| --- | --- | --- |
| iteration | 主/子 Runner 的逻辑轮次 | 辅助限制；原生会有续跑，不作为唯一硬约束 |
| logical_model_requests | Runner 准备后进入模型请求的次数（含恢复/收尾） | `before_model_request` 可检查；不含所有内部调用 |
| model_attempts | native Provider safe-call 的一次尝试，包含 native retry；摘要调用也计 | Task 2.5 首要硬限制，原子预留 |
| wire_requests | Provider 内部实际发送，如 Responses compaction/协议降级 | 只有覆盖各发送点后才能宣称精确限制 |
| tool_calls | 获得执行授权的单次受管 Tool 调用 | 工具错误也消耗尝试，参数无效/未获准单独统计 |
| child_tasks | subagent create 的总数和实际运行并发 | 分别限制总量与同时执行数量 |
| tokens | 同一次模型尝试返回的原生 input/output/total usage | 账本只累加一次；unknown 不能按零处理 |
| elapsed | 单调时钟的排队等待与执行时间 | 独立 queue timeout 与 execution deadline；运行中可取消 |

OpenAI-compatible 与 Anthropic 客户端已经设置 SDK `max_retries=0`，但仍有原生 retry 和 Provider 内部路径。Anthropic 非流式降级到流式、Responses 预请求 compaction 都说明 native attempt 不必等于一个 wire request。MCP 内部恢复也不算新的模型 tool_call；其重连尝试由原生机制限制，业务副作用重放遵循原生 unknown-outcome 语义。

### 7.2 预留与结算

预算对象由根 run 持有，在锁内检查 `used + reserved + next` 再预留；锁内不得等待模型、MCP 或数据库。模型/工具执行结束在 finally 以唯一 reservation ID 结算，重复回调不重扣，取消/超时释放 in-flight 槽位但保留已经发生的尝试计数。两个并发子 Agent 抢最后一个名额只能一个成功。

原生 `set_llm_call_observer()` 是事后观察，异常隔离，不能做准入。若使用它计量，必须与 Anthropic Generation 消费者显式组合，不能 setter 覆盖现有观察；OpenAI 原生 Langfuse Generation 继续由原集成生成。预算结算不依赖 Span 是否成功导出。

Token 采用“返回 usage 后结算、达到阈值禁止下一次调用”；并发调用需预留输入估算与最大输出，动态收紧本次 max_tokens。未知 tokenizer、缓存/推理 Token 或服务端隐藏消耗会造成偏差。首期不承诺供应商账单绝对不超额；无法估算时严格模式拒绝请求或使用管理员配置的保守上界，不可默认为 0。中途流被取消时 usage 可未知，应标记 incomplete 并保留尝试计数。费用预算暂缓：Phase 1.5 模型名称已别名化且无价格表，不凭 Token 乘一个通用价格。

deadline 在实际 run 准入后开始，以 `asyncio.timeout`/取消作用域在无输出时也生效；清理有独立限时，不能因 shield 无限等待。队列超时不占模型尝试。run 在等待锁期间客户端已断开时，不创建 bot/子任务或调用 Provider。根 stop flag 先置位再取消子任务，阻止清理期间新工作进入。

独立清理期限必须覆盖 SDK Task、native Loop 后台任务、子 Agent、MCP owner 和传输，不仅包最外层 bot.aclose。普通可信协程应响应取消；对于忽略取消或无限 shield 的协程，单进程 asyncio 无法保证强杀。超出清理期限时将 worker 标为不可继续准入，保留诊断与资源所有权并交由进程生命周期处置，不能释放互斥后立刻执行下一 run，也不能声明资源已释放。Dream 入口在纳入追踪前始终关闭；不得为了等待一个未追踪任务而让 Trace 无限不结束。此边界不引入本阶段排除的多租户沙箱。

### 7.3 中止如何穿过 native 错误边界

不能只依赖抛 `RuntimeError`：工具执行会把异常转成 ToolResult，Provider safe-call 也会把异常转成 LLMResponse，fallback 可能接着尝试，收尾/摘要存在 catch。强制模型准入需位于 native safe-call 的错误转换区外，或采用经过验证的公开适配边界；专用控制异常必须在 fallback 中直接透传。内部摘要允许退回原生 raw archive，但根 stop flag 已置位，下一模型/工具准入仍拒绝。

最终由 controller 的 stop reason 覆盖普通 SDK 错误映射。允许单个工具被 policy 拒绝后模型换策略；达到 run budget 后必须停止下一次外部调用，不能由模型自行决定。验收必须用真实 native retry/收尾/摘要/子 Agent 路径证明这一点。

## 8. Loop Detector

复用 nanobot 现有 web_search/web_fetch 相同目标节流与 workspace 违规提示。新增只补通用重复与错误振荡，不能替换原生防线。

每 scope 保留有界 ring buffer：工具稳定身份、规范化 JSON 参数的进程内 HMAC 指纹、结果类别/错误码、结果摘要指纹、是否产生有效进展。无序 dict 键排序，保留字符串大小写和数值类型；不要随意删除路径/query 中的差异。参数/结果原文不写入日志、SSE 或 Trace。输入体积先限长，避免签名计算无界开销。

策略分两步：执行后记录“同参数、同结果/同错误、无进展”，达到告警阈值仅产生一次 warning；后续调用执行前在统一 interceptor 判定 deny，达到硬阈值则设置根 stop flag。ABAB 只在确定无进展时触发，正常分页、合法轮询、编辑后验证应允许。轮询工具需声明有限次数、间隔/状态变化规则，不提供无限豁免。成功状态变化应重置对应连续失败序列。

不能把 `after_execute_tool` 修改 result 的返回值当作原生会接受的新结果；该回调返回 None。提示可通过 runtime context provider 在下一完整 tool-result 配对之后注入，或由执行 interceptor 返回明确 ToolResult；不删除已经执行工具的历史配对、不伪造模型 assistant 文本。每个任务结束释放历史，主子历史隔离，根工具总预算共享。

## 9. Context Engineering

平台只做受控参数映射、业务上下文注入和能力访问约束：

- 用 `AgentLoop.register_runtime_context_provider()` 和 `RuntimeContextBlock` 注入有长度上限、来源标记的业务信息；attributes 只用于受信应用数据，不放客户端任意内部 metadata。
- 配置原生 `context_window_tokens/max_tokens/max_tool_result_chars/disabled_skills`，模型窗口不能永远沿用默认 200000；以已验证能力或管理员设置为准，未知时采用保守配置。
- 保留原生 `ContextGovernor` 的消息配对、模型请求投影、摘要和大结果外置文件；不在平台新增第二套摘要器。测试磁盘满/写失败时结果仍有界，结构化/多模态结果不得被误转为无限字符串。
- 摘要与 compaction 的模型调用要进入预算；预算耗尽时采用原生不新增模型请求的退路，不能“为了节省 Token”再无限摘要。
- 用户可见 MySQL 历史、原生完整上下文、Langfuse 脱敏数据要保持边界；前端不可浏览内部完整 prompt/工具结果文件。
- 明确 shared Agent 的共享知识与用户会话隔离。默认禁用跨会话搜索/发送；原生 memory 文件会进入系统提示，启用私有业务 Agent 前须定义独立命名空间或禁止将私人对话汇入共享记忆。

未来开放文件工具时，仅允许已授权的业务数据范围；Agent 共享目录中的 raw history、其他 session 的工具结果 spill、配置、SOUL 和受管 Skill 不能因为位于 workspace 内就自动可读写。`restrict_to_workspace` 是目录边界，不是用户归属边界。跨用户 spill/记忆验证应随 Task 2.7 一起完成，不能先开放文件读取再等待后续补鉴权。

本阶段不迁移为向量库、不建设 RAG 平台、不重写 MemoryStore；若需要私人运行存储命名空间，新增安全路径且保留旧会话，不改写不明归属的数据。重放测试应比较共享 Agent 两个用户的 API 可见历史、模型真实输入、Skill 与 memory 来源，而不仅是比较 session UUID。

## 10. MCP Manager 与业务 MCP Server

管理层负责受控配置、版本快照、状态投影和业务能力授权；连接、协议、分页发现、重连、MCP 工具包装、关闭都委托原生 MCPProvider。通过 `MCPProvider.from_config(settings, registry, server_loader=...)` 和 `Nanobot(loop, config=settings, mcp_provider=provider)` 补齐当前装配；其中 registry 是带 U0 interceptor 的 native Registry，MCP Tool 保持原始类型，禁止启动第二套 MCP 连接池。

首期按当前每 run 一 bot 生命周期连接/关闭，接受冷启动成本；不提前全局缓存带用户凭据的连接。连接发现有总超时，取消时关闭 owner task；构造失败由装配 ExitStack 回滚，连接失败不放宽策略。Task 2.8 API 只返回配置状态；本 run readiness 的连接数留在控制器与既有根 Trace。UI 运行态属于 Task 2.10，不把已配置冒充已连接，响应不泄漏 headers/env/url query。

server ID 使用平台受控稳定标识，policy identity 保留 server ID + 原始 capability name，不仅依赖经过清洗截断的 `mcp_...` 名称。测试清洗/截断名称碰撞、重连注册、反注册和缓存 schema 刷新。MCP 不自动进入子 Agent；若业务要求子 Agent 使用同一 MCP，需明确其凭据作用域和受管注册方法，并另加验收。

业务示例实际原始工具名为只读 `search` / `get_document`（最初提案名 knowledge_search/knowledge_get 未采用），使用现有 `mcp` SDK 的 FastMCP 暴露有限本地业务知识目录；不访问真实业务库、不支持任意路径、不把 tenant/user 参数视作可信身份。首期管理员绑定一个已授权数据集，服务端持有映射；未来接真实数据源再接独立服务鉴权。输出结构包括条目 ID、内容摘要与来源，长度有界，异常固定码。业务输入作为不可信内容，不作为系统指令。

MCP stdio 是启动本机进程，HTTP 是访问外部服务。普通 Agent 配置管理者只能选择已由管理员登记的 server，不能填写任意 command、cwd、env、URL。沿用原生网络安全校验；首期不提供内网地址例外；后续内网集成须独立审查准确目标，不能全局关闭 SSRF。MCP 超时的副作用可能未知，不由前端或平台自动重放。

## 11. Skill Manager 与业务 Skills

管理层复用 `SkillsLoader` 列表、描述、availability、requirements、disabled 选择和显式上下文加载；不另写 frontmatter 解析器、不新增同名原生 `load_skill` 工具。

首期仅管理员从仓库中的受控业务 Skill 发布到 Agent workspace，校验名称、路径、符号链接、文件总量和大小，记录内容 hash/版本及来源；更新原子替换，执行中不热改。Agent 管理者可选择已登记 Skill，不通过 UI 上传任意压缩包或安装依赖。workspace 技能可覆盖同名 builtin/plugin，发布前必须检测冲突并明确优先级；受管部署不允许模型自行改写治理 Skill 或配置文件。

业务示例 `business-research`（提案名称）指导“明确问题 → 使用知识 MCP → 引用证据 → 标注无法确认信息”。只包含必要 SKILL.md 和小型示例，不复制参考项目的整套教学文件。依赖 MCP 不可用时显示不可用原因；不因 Skill 启用而打开其他工具。自动测试显式 `$business-research`、disabled、来源覆盖、依赖缺失和提示注入文本不会扩大准入。

## 12. 前端功能与执行可视化

沿用当前 Workbench、ToolTimeline、workspace store 与 POST SSE。当前 7 种事件保留，拟新增 `harness.warning`、`harness.decision`、`budget.updated`，并在终态的 `stop_reason/code` 展示具体停止原因。新事件名字在 Task 2.10 冻结；它们是平台事件，不强行塞进 nanobot SDK StreamEvent Literal。

最小事件字段：`schema_version`、run/session ID、controller 内单调 sequence、scope/parent ID、固定 reason code、必要的计数与阈值。禁止参数、工具输出、原始异常、文件路径、MCP headers 和 Skill 原文。工具名称继续安全化；所有参数在后端投影，不依赖前端隐藏保密。事件内存队列有界，文本事件遵守现有背压，低优先级重复进度可合并，终态不得丢失。

后端 Adapter 合并 SDK 事件与 controller 的安全事件，保持只有一个 started 和一个 terminal。SDK 后台生产与 SSE consumer 共享有限队列，取消时两者都要结束；不能新增无限队列使长工具调用撑爆内存。子任务显示为父工具下的 scope，不伪造成新用户会话。

原生 `SDKStreamingHook.before_execute_tools` 会为整批调用提前发 `tool.started`，发生在参数校验/执行准入前。因此既有 started 只能证明模型请求了工具，不能作为已授权/已执行/已产生副作用的证据。Task 2.10 将请求态与运行态分开，由 interceptor 的安全 admission/blocked 事实推进实际状态；未准入的工具显示“已拦截”，即使此前收到 native started，也不显示执行成功。取消时为未执行请求补齐终态，不伪造工具结果。

同步更新 `runtime/types.py`、`runtime/privacy.py`、`ChatRun.finish()`、`frontend/src/chat-stream.js`、`chat-stream.d.ts`、`types/index.ts`、`stores/workspace.ts`、`ToolTimeline.vue`、`WorkbenchView.vue` 及必要新组件。未知事件保持向前兼容忽略；已知事件验证 schema/序列和 run/session。重连不自动重发 POST，避免执行两次。MCP/Skill 页面只管理已授权选择和状态，不暴露部署内部实现参数。

Phase 2 只提供本次运行的过程与已落库的终态；不承诺刷新后重放全部治理事件，不建设持久化任务恢复或暂停审批。现有“停止”沿 AbortSignal 取消，不能把它显示为可恢复暂停。

## 13. Langfuse 链路增强

继续使用现有 `Observability/RunTrace.activate/finish`；保留 OpenAI-compatible 原生 Generation，Anthropic 使用已存在的 payload-free observer。新增 Harness 决策以现有 Run Span 安全 metadata 或少量固定名子 Span 表示，不为每次警告制造 Generation。

计量来源约定：预算账本按 attempt/reservation 去重；原生 Generation 表达实际观测的模型调用；根 run summary 是汇总，不能再当一次 Generation 加总。子 Agent usage 已进入共享账本时，父结果携带的 child summary 不再累加。每 tool call 只保留一个工具 Span：Task 2.4 将现有工具 Span 的开始关联到 interceptor 实际准入，而 native before_execute_tool 仅登记请求事实；原生成功/失败回调复用同一 Span 结束，不创建第二个 Span。执行前拒绝只记录 decision/blocked，不把请求阶段 Span 误当实际工具执行。

当前 exporter 白名单会丢弃未知 metadata、新 stop_reason 与新状态。Task 2.11 必须在 `observability/privacy.py` 增加有限固定枚举/数值白名单，并保留全文丢弃、UUID 校验和模型别名。新字段例如 attempts/tool_calls/decision_code 可以加入，任意 dict、名称或异常不能透传。对应 OTLP wire 测试应证明字段可见且敏感 canary 不可见。

Trace 生命周期覆盖排队与执行应明确：当前 Trace 在 runtime 进入时创建，包含锁等待；保留总耗时并新增 queue/execution 的数值分解。绑定必须同 Task enter/exit，子任务从创建点继承关联。观测服务关闭/不可达时执行准入照常生效，观测不抛异常影响工具策略。

## 14. 分任务实施计划

所有任务统一流程：执行前复读涉及的真实源码与版本 → 提交本任务范围说明 → 小步实现和相关测试 → 代码审查、功能/回归测试 → 更新结果与未解决问题 → 独立 Git commit。前置任务未验收，不开放依赖它的能力。下列文件均为**计划路径**，不代表当前存在；无删除计划，若发现确有替代旧代码再列出删除理由。

### Task 2.1：源码审查（本次）

- 现状/问题：Phase 1/1.5 有稳定适配层，但尚无共享执行治理；参考上游提交号未知。
- 目标/范围：固定源码证据，梳理普通与命令/临时/后台运行路径、原生接口、旁路和最小开发边界；继续补查通用代理的原生身份兼容性。
- 文件：新增本设计、源码审查附文及 `backend/tests/test_phase2_source_audit.py`；功能代码无改动。
- 方案/风险：静态符号索引 + 真实 SDK 无外部 LLM 探针；私有字段读取仅作审查。快照审查不能证明未来安装的任意插件安全。
- 验收：三份快照 hash 一致；证据路径与行号有效；Hook/ephemeral、Runner/命令直达、MCP身份、原生会话可见性、native retry、observer/fallback 和清理行为探针通过；平台原有测试回归结果如实记录。
- 出口：人工审查本设计通过后，才开始 Task 2.2。

### Task 2.2：基础架构、运行上下文和状态

- 实现状态：已接入可选上下文/状态记录，默认关闭；实际接口、测试和阶段边界见 [实施记录](phase2-task2.2.md)。没有提前实现后续治理模块。
- 现状/问题：只有 RunRequest/Result/Event，取消靠传输及 SDK 句柄；SSE 存在多 Task 边界。
- 目标/范围：建立不可变配置、每次运行 controller、明确状态机与根/子 scope 关联；暂不开放新能力。
- 文件：新增 `harness/context.py`、`controller.py`、`__init__.py` 和 `backend/tests/test_harness_context.py`；修改 `runtime/{types,configured}.py`、`runtime/adapters/nanobot.py`；更新本设计中的实现状态。
- 方案/风险：显式对象所有权 + Task 内 ContextVar 绑定；保留全局锁；定义输入类别与命令能力，但不提前开放命令。重点避免跨 yield reset、根子对象误共享、重复终态和错误认为 bot.aclose 已有总超时。
- 验收：同步/流式同一上下文；交错调用/子任务无身份串扰；排队取消不创建 bot；异常与取消后状态完成且无资源残留；Harness 关闭时原测试全部通过。

### Task 2.3：Lifecycle Hooks

- 实现状态：已接入有界生命周期事实及上下文强制检查，默认关闭；见 [实施记录](phase2-task2.3.md)。不代表工具准入或预算已实现。
- 现状/问题：原生已经有 Hook 和工厂；默认异常隔离，工厂失败忽略。
- 目标/范围：适配生命周期事实，普通观察与强制检查分开，不新建 Hook 框架。
- 文件：新增 `harness/hooks.py`、`backend/tests/test_harness_hooks.py`；修改 runtime 装配/Adapter；现有 `observability/hooks.py` 只在需要去重时调整。
- 方案/风险：每次 SDK 调用前预构造原生 Hook，经公开 hooks 参数传入；不依赖失败会跳过的 native factory。必要检查才使用 reraise。避免工厂失败导致裸执行，避免更改 snapshot 被误认为控制执行。
- 验收：完整事件顺序；普通 Hook 报错不影响业务；强制检查可中止；工厂异常不能放行；原有工具 Span 仍只有一个；on_finally 幂等且取消安全。

### Task 2.4：工具治理

- 实现状态：统一工具入口与命令/子任务创建前拒绝已接入；详见 [实施记录](phase2-task2.4.md)。Task 2.4 当时保持 MCP 关闭；随后仅按 [Task 2.8](phase2-task2.8.md) 的显式只读契约开放根运行 MCP，真实子 Agent 仍关闭。
- 现状/问题：Registry.execute 覆写可绕过，子 Agent 自建对象，跨会话工具缺平台归属约束。
- 目标/范围：SDK 输入前命令准入与原生统一工具执行准入，覆盖 builtins/插件/主子路径；先保持 MCP 禁用，但测试原生 MCP 对象身份和动态注册边界。
- 文件：新增 `harness/governance.py`、`backend/tests/test_tool_governance.py`；修改 runtime 装配/Adapter；U0 修改 references 中 `agent/tools/{registry,execution}.py` 和 `agent/loop.py`；U1 再涉及 `agent/subagent.py`；新增补丁记录及更新指纹。
- 方案/风险：保留 native Tool 类型的执行 interceptor，受限 Registry 继承同一策略；复用 Router 分类输入；默认拒绝运维命令、跨会话/Goal/未知插件和 message 跨目标投递，未接入的子任务/Dream 不创建。治理自身异常 fail closed，超时不意味着外部副作用回滚。
- 验收：Runner、Registry直接调用、限制视图、晚注册、批次并发、子任务均无法执行被拒工具；已知命令的大小写/空白/@bot 变体同样被拒，且无文件/后台/LLM副作用；native Tool 类型/身份/schema/并发属性不变；MCP 原生重连回调正常；未经执行入口的 raw Tool 不向业务 API 暴露；目标归属和清理验证通过。明确默认能力变化并更新兼容文档。

### Task 2.5：预算控制

- 实现状态：根尝试/工具预算、Token 预留、独立期限与清理隔离已接入，见 [实施记录](phase2-task2.5.md)。真实子任务固定关闭，未承诺 wire 或账单硬上限。
- 现状/问题：轮次不是模型尝试数，原生 observer 不能强制准入，摘要和 retry 在其他路径发生。
- 目标/范围：根共享的模型尝试/工具/子任务上限、execution deadline、Token 阈值及完整停止语义；先覆盖现有平台 Provider。
- 文件：新增 `harness/budget.py`、`backend/tests/test_budget_controller.py`；修改 controller/runtime/安全 stop_reason 投影；必要 U2 补丁与原生测试，U3 仅有精确 wire 要求时实施。
- 方案/风险：原子 reserve/settle、调用前拒绝，Provider adapter 或公开准入接口；复用 observer 结算且保留 Langfuse；native catches 与 fallback 必须审查。未知 Token 不填 0。
- 验收：最后名额并发只放行一个；重试、历史Goal/恢复/收尾、摘要、子 Agent 合并全部命中；命令直达摘要默认被拒，未来开放必须同样计量；预算耗尽后 Provider 假服务计数不增加；取消/超时结算一次；执行及清理期限均有效，不能完成清理的 worker 拒绝新准入；不承诺未验证的账单硬上限。

### Task 2.6：无效循环检测

- 实现状态：有界 scope 证据、分级告警/拒绝/中止与进展/采样规则已接入，见 [实施记录](phase2-task2.6.md)。新增 0005 保存 loop_detected，无新工具开放或上游补丁。
- 现状/问题：原生已有局部 external lookup/越界节流，没有平台通用的有限窗口策略。
- 目标/范围：重复无进展、同错误和 ABAB 检测，渐进告警/拒绝/中止。
- 文件：新增 `harness/loops.py`、`backend/tests/test_loop_detector.py`；修改 governance 和 context provider 注册。
- 方案/风险：局部历史、HMAC 指纹、有界窗口；保留原生防线。重点验证轮询、分页、参数细微差异和成功后重置，避免“重复即无效”的误判。
- 验收：已知循环在确定调用上限内停止；合法轮询/分页不被误拦；主子运行不串历史；内存上限固定；敏感签名不外传；工具消息配对不损坏。

### Task 2.7：上下文治理

- 实施状态：当前根运行范围已实现并通过自动化验收，待用户审查，见 [实施记录](phase2-task2.7.md)。私有命名空间/可见历史续聊、原生配置、显式共享知识、文本块写盘失败回退及固定压缩计数已接入；不代表未来工具的读写范围自动通过。
- 现状/问题：原生上下文治理丰富，平台尚未映射窗口/Skills 参数；Agent 共享记忆与用户私密数据存在作用域风险。
- 目标/范围：映射 native 配置、可信业务上下文来源、长结果与压缩可观测、明确 shared/private memory 策略。
- 文件：修改 `runtime/configured.py`、`harness/context.py` 和必要 managers；新增 `backend/tests/test_context_governance.py`；更新上下文/数据作用域文档，通常无需改原生压缩源码。
- 方案/风险：原生 provider/context block 注入，不重写摘要；采用显式数据作用域和保守模型窗口。命名空间变更单列迁移方案，避免历史丢失或跨用户拷贝。
- 验收：长上下文、大结果、磁盘写失败、配对恢复、压缩取消、摘要预算、显式 Skill 全链路；两个用户使用同一共享 Agent 时私有信息不进入对方模型输入；原会话仍可续聊。

### Task 2.8：MCP 管理与业务服务

- 实现状态：受控登记/选择 API、原生生命周期、精确只读准入与知识示例已实施及自动验证，待用户审查；见 [实施记录](phase2-task2.8.md)。前端及业务 Skills 不包含在本任务。
- 现状/问题：native MCP 完整但平台未装配；动态 capability、重连和 user scope 都需纳入治理。
- 目标/范围：受控管理 API/配置、原生生命周期适配、一个只读知识业务 MCP 示例。
- 文件：新增/扩展 `harness/managers.py`、`api/harness.py`、`backend/business_mcp/knowledge_server.py`、最小知识样例、`backend/tests/test_mcp_governance.py`；修改 runtime 装配和 API router；API DTO 放现有 contracts 或小型独立模块。
- 方案/风险：复用 native MCPProvider + 同一受管 Registry；管理员登记 server，Agent 管理者选择；下一 run 生效，无连接池重复实现。防止路径/名称碰撞、动态注册脱管、凭据泄露、断连重放。
- 验收：真实本机 stdio FastMCP 的发现/调用/关闭；HTTP transport 使用受控假服务；allowlist 限制 tools/resources/prompts；取消与失败无孤儿进程；两身份配置不混用；无新 client 依赖（mcp 已存在）。

### Task 2.9：Skill 管理与业务 Skill

- 实现状态：可信发布、版本快照、Agent 选择和业务研究技能已实施，见 [实施记录](phase2-task2.9.md)；通过公开上下文 provider 复用原生 Loader，保持 canonical skills 目录和原生来源优先级。
- 现状/问题：native SkillsLoader 已实现多来源/显式加载；管理/可信发布和授权分离缺失。
- 目标/范围：受控列表、选择、版本/可用性与一份业务 research Skill，不做市场安装器。
- 文件：扩展 managers/API；新增 `backend/business_skills/business-research/SKILL.md`、必要小型示例及 `backend/tests/test_skill_manager.py`；更新 Skill 使用文档。
- 方案/风险：调用 native loader/metadata/requirements，受管发布路径与原子替换；Skill 不授予工具权限。防止覆盖、symlink、执行中版本变化和不可用却被显示可执行。
- 验收：disabled 不注入，显式调用生效，缺依赖可见，名称冲突与目录越界拒绝；业务 Skill 能经 MCP 获取引用；恶意文本请求额外工具仍被治理拒绝。

### Task 2.10：前端扩展

- 实现状态：能力页面、原子选择 API、三个版本化事实事件、实际执行状态、预算和终态历史已实施，见 [记录](phase2-task2.10.md)；真实子任务仍关闭，过程不持久化。
- 现状/问题：已有工具时间线、流取消和安全事件解析；不识别 Harness 新事件。
- 目标/范围：决策/预算/停止原因和父子 scope 可视化，受控 MCP/Skill 选择，不暴露内部 prompt/凭据。
- 文件：修改第 12 节列出的后端 DTO/Adapter 和前端解析器/store/视图；按实际 UI 新增小组件/管理视图；更新 `frontend/tests/*.test.js`、`tests/unit` 与 `platform-browser.mjs`，后端新增事件契约测试。
- 方案/风险：版本化事件、安全投影、有界队列；后前端同一提交或兼容顺序发布。防止 started/terminal 重复、未知事件导致停流、停止被误显示为成功。
- 验收：拆分 UTF-8/SSE、多行/未知事件、预算/loop拒绝、断连、子任务失败、无 trace 情况；真实浏览器覆盖开始/停止/失败与配置权限；npm test/build/format 全通过。

### Task 2.11：Langfuse 增强

- 实现状态：复用原 Span/Generation，完成最终预算/分段耗时/停止枚举、公开工具关联及本机实际 OTLP 验证；见 [实施记录](phase2-task2.11.md)。未重新验收真实远端项目或开放真实子 Agent。
- 现状/问题：Phase 1.5 已有原生 Generation 和脱敏；新枚举/计数会被现有白名单丢弃。
- 目标/范围：复用 Trace，增加必要决策/预算/压缩/子运行关联，并维护计量口径。
- 文件：修改 `observability/{service,privacy,hooks}.py`、`scripts/observability_baseline.py`、`backend/tests/test_observability.py`；更新 observability 文档和新的阶段基线。
- 方案/风险：同一 generation/tool 只一个 Span，扩展固定字段白名单；Trace 故障不影响准入；child usage 不重计。禁止导出 raw reason/参数/异常，启动配置保持不热切换。
- 验收：内存 exporter 与真实 OTLP 受控 wire 测试验证层级、Span 数、Token 去重和敏感 canary；取消后无未结束 Span；Langfuse 开/关结果及治理相同。远端 Langfuse 项目实测另列结果，未测不宣称通过。

### Task 2.12：测试、对照实验和阶段验收

- 实现状态：当前开放范围的 420 样本对照/消融、组合故障、真实 HTTP 重连与全回归已完成，见 [阶段验收](phase2-acceptance.md)；原设计矩阵中真实子运行以关闭负例验收，真实企业新工具/远端/模型质量单列未测，不扩展授权。
- 现状/问题：平台集成测试基础已存在；没有覆盖全部治理旁路与实验数据集。
- 目标/范围：可重复实验、全回归、故障注入与阶段验收报告；不引入常驻评测平台。
- 文件：新增 `scripts/harness_experiments.py`、最小确定性 fixtures、`docs/phase2-acceptance.md`、`docs/baselines/phase2.json`；补齐 backend/frontend 测试；更新启动/配置/运维文档。
- 方案/风险：受控 Provider/MCP 固定响应、相同初始会话/工具/配置作 baseline、治理开、分模块消融；真实 LLM 回答另做非确定性评估。禁止把测试假服务结果当真实模型质量。
- 验收：第 15 节矩阵全部有证据；无旁路、无消息/Span 重复、无泄密与资源残留；已有 Phase 1/1.5 功能全回归；阻塞问题清零并明确范围限制，独立 commit。

### 14.1 依赖顺序与审查门

推荐依次执行 `2.1 → 2.2 → 2.3 → 2.4 → 2.5 → 2.6 → 2.7 → 2.8 → 2.9 → 2.10 → 2.11 → 2.12`。预算/工具策略在后端上线前就带必要观测适配，不等 2.11 才发现异常；2.11 做完整增强和最终去重验收。每个任务可拆少量可回滚提交，但每次完成改动必须有测试与 commit。U0/U1/U2 与调用侧分别放在同一可测试提交中，避免“上游接口存在但平台未接入”的中间误宣称。

审查门 A：确认风险、治理入口、预算口径和数据作用域。原门 B 在本轮用户授权收敛后细分为 [三个明确验收门](phase2-convergence.md)：G-MEM（Task 2.7，私密共享 Agent 上线前隔离记忆/上下文）；G-TOOLS（Task 2.8/2.9，真实业务工具逐能力授权、治理及资源验收）；G-CHILD（Task 2.4/2.5/2.6 补充，真实子任务自动 scope/Hook/根预算/循环/取消验收）。根运行 MCP/Skills 可在真实子任务保持关闭时单独验收；涉及子 Agent 使用业务工具必须同时通过 G-TOOLS/G-CHILD，涉及私有共享记忆还须 G-MEM。G-MEM 当前根运行/受限工具范围已通过自动化验收，待用户审查；G-TOOLS 的 Task 2.8 根运行只读 MCP 子集已有专项证据，待用户审查；整体 G-TOOLS（含 Skills/新企业数据源）及 G-CHILD 尚未通过，不扩展授权。门 C（2.12）：功能/安全/资源/观测/文档完整验收。不提前实现任务恢复、多租户进程沙箱、持久化人工审批、远程插件市场或跨 worker 调度。

## 15. 自动化测试与对照实验

### 15.1 必需验收矩阵

| 维度 | 确定性用例 | 通过标准 |
| --- | --- | --- |
| 原生兼容 | run/stream、会话续聊、工具成功/失败 | 保持公开事件与业务历史，SDK 类型不越界 |
| 准入 | 主/子、Registry直调/受限视图、命令分流、Dream拒绝、晚注册、MCP extras | 被拒动作副作用计数为 0；原生 Tool 身份/重连保留，无 fallback 裸执行 |
| 预算 | 并发抢配额、retry、收尾、摘要、Goal、缺 usage | 新调用不越定义上限，未知状态可辨，计量不重复 |
| 循环 | AAAAA、ABAB失败、成功后重置、轮询、分页 | 无效循环在限定次数内停，合法固定用例零误拒 |
| 上下文 | 大结果/结构化结果、配对、压缩、磁盘失败 | 请求有界、结果可引用、完整历史可续聊 |
| 用户作用域 | 共享 Agent 两用户、跨 session、Skill/记忆 | 未授权数据不进入对方输出和模型输入 |
| 生命周期 | 锁等待取消、idle timeout、工具/MCP中取消、构造失败、拒绝取消的工作 | 正常协作任务有界收尾；异常未清理时明确失败并禁止复用，不误报已释放 |
| 观测 | 开/关、导出失败、取消、主子usage、敏感 canary | 功能相同、generation/tool不重、wire无敏感数据 |
| 前端 | 新事件、未知事件、乱序、提前 EOF、停止 | 状态清晰、终态唯一、不自动重放 POST |
| 平台回归 | 登录/RBAC/模型凭据/CRUD/迁移/一键启动 | 所有现有必需测试通过 |

### 15.2 实验协议

以固定假 Provider 脚本和临时 workspace/随机测试数据库为主，保存每次：快照指纹、平台 commit、配置 hash、场景/seed、attempt/tool数、reported/unknown Token、耗时、停止原因、成功判定与清理结果。输出仅安全指标，不存真实秘密或原始对话。

对照组：当前行为基线、仅工具准入、加预算、加循环、加上下文策略、完整 Harness。每组重建相同初始 native session，不能复用压缩后的历史造成不公平。正常任务验证结果等价；拒绝/循环任务用假工具副作用和 Provider 请求计数判定，不让 LLM 自评成功。时间指标本地重复至少 5 次报告中位数/范围，测试启动开销与真正执行耗时分开。性能增幅先测量再定目标，不编造 10% 提升或 Token 节省结论。

真实模型实验在已配置的受控模型上独立执行，固定模型标识/版本（可获取时）、温度、输入和工具返回；记录采样变异及外部依赖。Task 2.1 未调用外部模型、未触发远端 Langfuse 发布，不能把本次审查当作完整业务效果验收。

## 16. Task 2.1 验证结果与未解决事项（历史记录）

本节记录 Task 2.1 的实测结果。测试代码仅验证审查依据与现有行为，不实现未来 Harness，也不将已知缺口当作已经修复。

| 检查 | 结果 |
| --- | --- |
| 三参考源码指纹 | 已通过：`scripts/verify_upstreams.py` |
| 原始后端默认回归 | 沙箱内 109 passed / 34 skipped / 4 因禁止监听本机端口失败；允许本机端口后重跑 113 passed / 34 skipped |
| 前端 Node SSE 测试 | 23 passed |
| 前端 Vitest | 40 passed（4 files） |
| 前端 build/typecheck | 通过 |
| 前端 format:check | 通过 |
| Python Ruff | `ruff check backend scripts` 通过；新增测试 `ruff format --check` 通过 |
| 原有完整回归 | MySQL/浏览器开关开启：147 passed，0 skipped |
| 首轮 Task 2.1 回归（历史记录） | 提交 `0078727`：234 passed，0 skipped；审查文件 87 passed |
| 本轮含 MySQL/浏览器的完整回归 | **271 passed，0 skipped，15.35s** |
| 文档链接、源码锚点和真实 SDK 审查探针 | **124 项均在完整回归通过**；107 个源码定位、2 个文档链接检查、1 个范围/风险一致性检查、14 个行为探针；独立运行 124 passed |

最终后端完整回归命令（MySQL 测试只创建/清理随机 `agentcore_test_` 库；浏览器使用本地 Chromium）：

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q backend/tests/test_phase2_source_audit.py
.venv/bin/python scripts/verify_upstreams.py
.venv/bin/python -m ruff check backend scripts
.venv/bin/python -m ruff format --check backend/tests/test_phase2_source_audit.py
```

前端在 `frontend/` 中运行 `npm test`、`npm run build`、`npm run format:check`。本次未安装/升级依赖，未使用真实模型额度。初始本机端口限制已通过允许监听临时本机端口的测试环境解决，最终测试无失败或跳过。

交付前自审已核对：真实符号与调用点、现有/提案接口标注、默认工具与命令清单、主/子/受限/Dream Registry 路径、MCP 类型身份、Provider 旁支、异常转换边界、数据作用域、清理所有权、前后端事件语义和 Langfuse 去重。`backend/app`、`frontend/src`、`references`、运行脚本及依赖文件相对基线无本次功能改动；本轮提交只修改第 1.1 节的同三个文档/测试文件。人工技术审查仍待进行，不以自动测试替代。

待人工确认的建议已经收敛如下，不需要在 Task 2.1 先写未来功能代码：

| 设计决定 | 推荐验收口径 | 所属任务 |
| --- | --- | --- |
| 强制工具治理 | 采用经原生身份反例论证的 U0/U1；不部署通用代理 | 2.4 |
| 请求预算 | 首期硬限 native attempt，总数含主/子/retry/摘要；wire 精确上限不在默认承诺中 | 2.5 |
| native 运维命令 | 默认拒绝已注册命令并说明原因，使用平台已有会话/取消功能 | 2.4 |
| 私有数据与共享知识 | 原生用户会话和 spill 不共享；管理员发布的业务知识可共享；旧数据不猜测归属或自动迁移 | 2.7 |
| 未完成清理 | 标为不可继续准入，保留所有权与诊断，不谎报释放、不复用运行器 | 2.2/2.5 |

本段记录 Task 2.1 的历史验收边界；Task 2.2–2.6 的已实施范围和剩余缺口以各任务记录为准。真实外部模型、远端 Langfuse、真实企业 MCP 数据源本次未验收。执行治理/预算新接口也没有实现，当前测试证明的是现有源码事实与风险，而不是未来方案已达标。

Task 2.1 当时的评审出口为进入 Task 2.2；后续 Task 2.2–2.6 已分别获得用户授权实施，仍不表示 Phase 2 已完成。代码审查应重点检查：所有“现有接口”是否有附文证据、新接口是否明确标注提案、执行治理是否存在 fail-open 路径、预算口径是否诚实、每个计划文件是否有必要，以及测试是否证明真实执行而非仅验证配置存在。

### 16.1 Task 2.1 交付完成检查

| 要求 | 当前状态 |
| --- | --- |
| AgentCore 与三个实际参考源码、固定版本和许可依据 | 已核实并索引，指纹一致 |
| 普通/命令/临时/后台调用链、原生扩展点与潜在旁路 | 已记录，风险 F01–F17 与计划对应 |
| Phase 2 可落地架构与逐任务目标/文件/风险/测试验收 | 已编写；首轮通用代理方案经反例纠正 |
| 审查材料验证、平台功能/回归、文档与 Git 追踪 | 自动检查已通过；本轮独立提交 |
| Task 2.1 人工技术审查 | 用户已明确指示进入 Task 2.2 |
| Task 2.2–2.11 及后续实现 | 基础设施、治理、预算、循环、上下文与受管只读 MCP 已接入；Task 2.9 已完成可信发布与只读业务研究；Task 2.10 已完成前端与执行可视化；Task 2.11 已完成追踪增强；Task 2.12 已完成当前开放范围的自动化阶段验收，待人工审查；真实子 Agent/企业新工具仍关闭 |
