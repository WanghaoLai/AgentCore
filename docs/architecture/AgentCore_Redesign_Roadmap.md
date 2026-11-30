# AgentCore 架构审查与开发路线

2026-11-29 · Phase 4.1 · 源码审查、技术分析与方案设计

## Phase 4 状态更新

2026-11-30。实际实施顺序为 4.1 架构审查、4.2 统一治理、4.3 数据生命周期、4.4 人工核对、4.5 整体验收。下方原始风险清单和阶段设计保留为 4.1 时点的工程记录。当前接口、迁移、验收证据与 Phase 5 可复用边界已汇总到最终报告。 [当前项目状态](../project-status.md) · [Phase 4.3 验收](../phase4/Phase_4_3_Data_Lifecycle_Management.md) · [Phase 4.4 验收](../phase4/Phase_4_4_Task_Review_Management.md) · [Phase 4.5 契约与验收](../phase4/Phase_4_5_Final_Acceptance.md)

Phase 5 可复用已受治理的 Runtime、任务代次与租约、Tool Ledger、Checkpoint、追加式核对、存储归属及脱敏观测。步骤恢复、Artifact 和业务流程仍为下面的设计提案。现有安全重试必须继续按旧边界及完整事件序列校验，新增业务步骤不能将已有 Checkpoint 解释为任意工具续跑。

## 1. 审查基准与结论

优先阅读 [项目现状](../project-status.md)。它由 `6784043` 新增，记录 `8aa1c45` 的系统状态。两提交在应用、测试、脚本及三份参考源码上无差异。本次以审查开始时的 `6784043` 及实际工作树为依据，nanobot 补丁以仓库最初导入快照 `0341a21` 为比较基准。工作树已有的实验和其他改动独立保留。第 2–6 节是当前事实或带标记的静态判断，第 7–9 节是实施提案。

优先收敛聊天的安全准入、补齐核对关闭和本地数据生命周期。Phase 5 继续使用 Task Run、租约、Outbox 和事件流，只为固定业务流程增加步骤提交边界。Phase 6 在已有知识 MCP 上增加可验证证据链。Phase 7 通过真实任务对照与受控故障实验决定部署范围。现阶段的运行承诺是本地可信开发环境、有限只读持久工具、按证据约束的重新执行。

## 2. 当前架构与真实能力

```text
同步 / SSE 聊天：路由 → prepare_chat → ChatRun → ConfiguredNanobotRuntime → Adapter → nanobot
                  MySQL 可见消息 ← ChatRun.finish                         ↘ 私有原生上下文

持久任务：Task API → MySQL Task / Run / Outbox → Relay → Redis / ARQ → Worker
           GET 事件流 ← MySQL 事件 / 回执 / 检查点 ← Worker / TaskRepository
                                    Worker → 同一个 Runtime.stream → Adapter → nanobot
```

| 层 | 现有职责和可复用能力 |
| --- | --- |
| Vue / FastAPI / 服务层 | 登录、会话、工作台、模型和 Agent 配置、能力管理、任务列表与详情。JWT、Argon2id、活跃成员/资源归属、AES-GCM 模型凭据。同步和 POST SSE 共用 `prepare_chat`，锁定会话、校验模式、写入用户消息与占位回复。同步返回结果，SSE 负责心跳、终态、断开清理。任务另有独立会话和订阅。 [入口](../../backend/app/main.py) · [鉴权](../../backend/app/auth.py) · [聊天服务](../../backend/app/services/chat.py) · [前端路由](../../frontend/src/router/index.ts) |
| Runtime Adapter / nanobot | `AgentRuntime.run/stream` 是统一契约。配置层负责每次组装模型、工作目录、SDK 实例与资源所有权；`NanobotRuntimeAdapter` 驱动原生运行、映射事件和关闭流。nanobot 负责模型协议、工具发现/执行、Turn 和原生会话记忆。应用数据库和业务规则留在 AgentCore。平台解析单个启用模型；SDK 有 fallback/多渠道/Cron/子 Agent，平台无对应受支持的调度、路由和子 Agent 产品能力。 [Runtime 协议](../../backend/app/runtime/base.py) · [组装](../../backend/app/runtime/configured.py) · [Adapter](../../backend/app/runtime/adapters/nanobot.py) |
| Harness | `RunContext/RunController` 管理作用域、队列/执行/清理、预算、循环及进度。ToolGovernance 在原生边界检查命令、注册与执行，治理接入 Provider 尝试，复用原生截断、压缩和历史配对。清理超时可使受管 Runtime 隔离。 [配置](../../backend/app/harness/context.py) · [控制器](../../backend/app/harness/controller.py) · [治理](../../backend/app/harness/governance.py) |
| MCP / Skill | 租户能力目录支持版本校验、Agent 选择、Skill 草稿与发布。受管聊天装配审核过的工具、资源和提示，支持固定内置 stdio 知识服务和受管 HTTPS MCP；持久任务仅装配所选内置 `search/get_document`。Skill 是上下文指令，发布和安装均不给工具授权。任务路径当前没有装配聊天用的 Skill 快照和共享文本知识。 [能力 API](../../backend/app/api/harness.py) · [MCPManager/MCPSnapshot](../../backend/app/harness/managers.py) · [SkillManager](../../backend/app/harness/skills.py) · [TaskKnowledge](../../backend/app/tasks/knowledge.py) |
| Durable Task Runtime | MySQL 事务保存任务、Run、检查点、Outbox 及会话投影。Redis/ARQ 投递任务地址；MySQL 行锁/代次/租约决定执行权。Worker 心跳、截止时间、取消、回执及有限重试，SSE 使用 `Last-Event-ID` 读已提交事件，浏览器关闭只结束观察。检查点记录可核验的边界；已支持从输入创建后继执行代次。 [API](../../backend/app/api/tasks.py) · [Repository](../../backend/app/tasks/repository.py) · [Relay](../../backend/app/tasks/dispatch.py) · [Worker](../../backend/app/tasks/worker.py) · [事件](../../backend/app/tasks/events.py) |
| Observability | Langfuse 关联 Run/Session/Task 与代次。OpenAI 兼容路径使用 native Generation，Anthropic 使用 Provider 统计回调；平台记录治理、工具、时延和用量。导出按白名单，空输入输出、标识别名及导出故障隔离。审计和任务状态以 MySQL 为准。 [RunTrace](../../backend/app/observability/service.py) · [导出过滤](../../backend/app/observability/privacy.py) |

每个 Runtime 实例一把锁，ARQ Worker 当前 `max_jobs=1`；聊天启动扫描会把聊天会话中的 streaming 消息视为中断，现有设计依赖单 API Worker 假设。任务 SSE 按连接轮询数据库。文件和目录分域属于平台逻辑隔离，进程、文件系统、网络、密钥的生产级多租户边界尚无验收。 [聊天恢复](../../backend/app/services/chat.py) · [执行器组装](../../backend/app/tasks/worker.py) · [事件读取](../../backend/app/tasks/events.py)

源码默认关闭持久任务和观测，分别由 `DURABLE_TASKS_ENABLED` 与 `OBSERVABILITY_ENABLED` 配置。Phase 3 的 `8aa1c45` 已让开发启动器根据配置启动 API、前端、Relay 和 Worker，在满足条件时同时托管本地专用 Redis。持久任务仍要求 MySQL 已完成迁移。 [默认配置](../../backend/app/settings.py) · [启动器](../../scripts/dev.py)

## 3. nanobot 基线、安装与补丁

实际解释器 Python `3.13.12`。发行名 `nanobot-ai`，版本 `0.4.1`；实测 `import nanobot` 从 `references/nanobot/nanobot/__init__.py` 加载，安装元数据 `direct_url.json` 标记 editable 且指向本仓库快照。Git 中当前目录 tree 为 `97cf64a269786642ad7915b9a75f86fab6790e34`，与 `8aa1c45` 相同。原始快照为 `0341a21` 下的 `references/nanobot`，原始 tree 为 `83c8389194beb93a1b9ef13f7a03610bf2bef45f`。未取得可靠的外部上游提交号。

仓库文档支持用 `requirements-local.lock` 安装验证依赖后 `pip install --no-deps -e references/nanobot`，或以该 lock 为 constraints 并带 `-e`。`requirements.txt` 大多是兼容范围，ARQ/redis-py 精确固定，Langfuse 有重叠约束。本地 lock 记录精确包版本并包含开发工具，缺少包哈希与跨平台解析证明。SDK 源码靠 Git 快照和 `verify_upstreams.py` 校验，而非依赖清单中的分发包版本。清单记录当前 2,468 个跟踪文件，SHA-256 为 `fc4d31d4d36f89087f3dcb9a100fcd1d30bbd1d9712f0e6e35962d62a22f07aa`，使用相对路径及文件字节计算。校验范围为 Git 跟踪文件；启动器的导入预检尚未绑定实际导入路径和指纹。Learn Claude Code、DeerFlow 为完整参考快照，未接入产品运行链。 [SDK 版本](../../references/nanobot/pyproject.toml) · [安装](../phase1.md) · [依赖锁](../../backend/requirements-local.lock) · [清单](../upstream-versions.json) · [校验器](../../scripts/verify_upstreams.py) · [启动器](../../scripts/dev.py)

对 `0341a21` 的实际差异共 **10 个 Python 文件，+136/-26**。补丁分布在 `1fe2352`、`32d3444`、`050b8f1`、`0f99b6e`。下表覆盖差异中的全部文件。 [历史补丁说明](../upstream-patches.md)

| 补丁 | 修改文件与当前符号 | 实际用途、后续处置 |
| --- | --- | --- |
| U0 / MCP 过滤 | [registry.py](../../references/nanobot/nanobot/agent/tools/registry.py) · `ToolRegistry` | 注入执行拦截和注册过滤，`execute_prepared` 再查已准备工具身份，`restricted` 保留约束；保留原生 Tool 对象及 wrapper 身份。强制准入依赖，保留。 |
| U0 | [execution.py](../../references/nanobot/nanobot/agent/tools/execution.py) · `_execute_tool_call_inner` | Runner 的直接工具调用经 `execute_prepared`，附带调用 ID；控制异常和取消透传；普通工具异常保持 native 处理。保留。 |
| U0 / U1 | [loop.py](../../references/nanobot/nanobot/agent/loop.py) · `AgentLoop` | `__init__` 接入子 Agent factory/guard，`_restore_turn` 使用原生 Registry 的受限视图，避免裁剪丢失约束。保留。 |
| 最小 U1 | [subagent.py](../../references/nanobot/nanobot/agent/subagent.py) · `SubagentManager` | 可传 Registry factory，`_create_task` 在分配任何子任务及会话之前运行 guard，覆盖实际创建路径。保留拒绝 guard。若后续证明所有入口零分配且无其他消费者，可独立评估 factory 是否仍有必要。 |
| U2 | [base.py](../../references/nanobot/nanobot/providers/base.py) · `LLMProvider` | `set_llm_call_interceptor` 接入普通/流式 safe-call，控制发生于常规错误转换之外。模型 budget 和 Worker 调用围栏依赖该入口。裸 `chat/chat_stream` 属可信 SDK 直调范围。 |
| U2 | [fallback_provider.py](../../references/nanobot/nanobot/providers/fallback_provider.py) · `FallbackProvider` | 拦截器传至 primary/延迟 fallback 叶子，控制异常不被转换或降级。平台单模型路径仍依赖 U2 入口，fallback 传播保留为原生兼容契约。 |
| U2 | [runner.py](../../references/nanobot/nanobot/agent/runner.py) · `AgentRunner` | 迭代耗尽时的额外模型收尾透传 `ExecutionControlError`，避免绕过预算或误报完成。保留。 |
| U2 | [execution_policy.py](../../references/nanobot/nanobot/agent/execution_policy.py) · `ExecutionControlError` | 复用控制异常并调整注解导入至 `TYPE_CHECKING`，防止 Provider/bus 导入循环。随 U2 维护。 |
| 上下文 | [context_governance.py](../../references/nanobot/nanobot/agent/context_governance.py) · `ContextGovernor.normalize_tool_result` | 单个文本块的写盘失败就地回退到原生截断，保留多模态结构。按块生效，原生豁免与图像/总字节限制仍需具体契约。保留，待上游等价修复后移除。 |
| MCP 身份 | [mcp.py](../../references/nanobot/nanobot/agent/tools/mcp.py) · `MCPToolWrapper` / `MCPResourceWrapper` / `MCPPromptWrapper` | 暴露种类、服务器、原始名称/URI 和只读属性；工具要求明确的 readOnlyHint，幂等标志单独处理。供授权过滤、重连和别名冲突核对，保留。 |

升级时记录来源、快照指纹、对应平台消费者、正负测试及回滚耦合点；只在等价的 SDK 接口与受影响回归验证后退役补丁。升级回滚需同步恢复 SDK、平台调用和指纹。避免用指纹更新掩盖接口丢失。

## 4. 三条执行路径与安全开关

| 控制 | 同步与 SSE 聊天 | 持久任务 |
| --- | --- | --- |
| 始终生效的应用边界 | 同一请求依赖负责鉴权、写权限、会话所有者、Agent/模型检查、空闲校验、失败脱敏；私有运行目录与可见历史恢复不依赖 Harness。SDK 配置固定关闭 exec、CLI apps、my、file、web、图像生成并限制 workspace。 | 同样使用私有运行目录和固定 SDK 工具配置；提交与领取阶段核查活跃身份、能力清单和配置指纹；模型、工具及写入另受 Run 代次、Worker、租约和截止时间围栏约束。 |
| 依赖当前 Harness 装配的安全边界 | `HarnessConfig.enabled` 默认 false。关闭时 `_new_controller` 返回空，build_bot 选普通 Registry 并安装 native Goal，跳过 `check_input`、执行工具白名单与创建子 Agent 前的 guard。MCP、发布 Skill 与共享知识也不会按受管方式装配。静态路径已确认，未用真实模型驱动子 Agent 或危险操作。 | `task_id` 存在即强制启用 Controller。拒绝 native 命令和创建子 Agent；MCP 只允许 pinned 的内置只读工具，注册与执行均检查，调用前持久化回执。 |
| 执行约束与优化 | 开启时限制排队、执行、清理、模型次数、工具次数和上下文；总 Token 上限可空，循环检测有独立开关。已隔离实例的准入检查在关闭 Harness 路径也生效，但关闭路径自身没有对应的有界清理与隔离构造。 | 同一治理组件再叠加任务队列期限、运行期限和租约。关闭追踪或某个优化不改变任务数据库围栏。 |
| 输出与取消 | 同步项目消息由 `ChatRun.run` 结算。SSE 依附 HTTP 连接，断开时关闭生成器与 SDK 流，业务没有任务式可回放事件游标。 | 执行独立于 GET SSE；取消由数据库 stop intent 与 Worker 结算。Worker 丢失时由 Relay 按证据分类，断连仅影响查看。 |

[聊天入口](../../backend/app/services/chat.py) · [Runtime 组装](../../backend/app/runtime/configured.py) · [Adapter 输入检查](../../backend/app/runtime/adapters/nanobot.py) · [ToolGovernance](../../backend/app/harness/governance.py) · [RunSupervisor](../../backend/app/tasks/supervision.py)

受管聊天允许原生 `MessageTool` 在当前原生请求的会话、频道和 chat ID 范围内发送有限内容，拒绝媒体参数。MCP 准入同时核对根作用域、原始能力三元组、只读属性和当前会话。受管 durable 在注册阶段即排除这类原生工具。 [执行准入](../../backend/app/harness/governance.py)

Phase 4 的目标约束：命令/子 Agent 禁止、注册与执行白名单、归属、MCP 实际准入、有界停止与清理隔离、脱敏与持久围栏成为平台固定边界。执行优化开关可控制重复结果检测、提示和进度投影、可选 Token 预算、上下文调优及观测。排队/执行/清理硬期限保底；模型和工具调用硬上限在安全底线内调参。实验里的裸 native 组只允许在隔离测试入口构造。

受管聊天 HTTPS MCP 的准入依赖管理员配置、原始身份与服务端声明，SDK 有目的地校验；只读声明无法证明服务实现无副作用。模型探测有 `validate_destination`，而 `agent_runtime_config` 解析已保存模型、`build_bot` 将其交给 SDK；平台层的探测校验不能视为每次实际模型发送的统一策略。在进入对外部署前，需验证实际发送、重连、凭据作用域和配置撤权时点。持久路径只接入固定本地适配器和已审计工具。 [MCP 配置](../../backend/app/harness/managers.py) · [SDK 传输](../../references/nanobot/nanobot/agent/tools/mcp.py) · [模型探测](../../backend/app/services/model_providers.py) · [运行配置](../../backend/app/services/runtime_config.py) · [任务知识装配](../../backend/app/tasks/knowledge.py)

## 5. 数据与保留边界

| 对象 | 当前生命周期 | 后续契约 |
| --- | --- | --- |
| 聊天 Session / Message | `delete_session` 锁定所有者会话，拒绝 durable 和忙会话，事务内删消息及会话后返回 204。归档为状态更新。MySQL 负责界面历史；原生缺失时只从当前所有者的已完成可见消息限量恢复（最多 64 条、单条 4,096 字符、合计 32,768 字符）。 | 将可见删除和原生会话清除纳入同一可跟踪请求；重复删除、重启和清理失败可收敛。明确用户可见删除语义和完成证明。 |
| 原生 Session / Memory | 聊天目录按租户、Agent、用户哈希分域，同域会话共用 Workspace 和 Memory，session key 为 `agentcore:<session-id>`；durable 按 task/run 再分域。原生 session、摘要、记忆历史及可能已并入 `MEMORY.md` 的内容在 DB 删除后继续存在。SDK 有 `SessionClient.delete`，平台当前未接入；它只删除 session 状态。 | 首期按 session 清历史，只清有可验证归属的本地项；单独定义作用域级 Memory 清理和备份保留。历史无溯源内容无法精确做单会话擦除，禁止根据哈希或文件名推断旧数据归属。 |
| Workspace 与本地产物 | Runtime 创建私有目录和 SOUL 文件，可能生成原生 spill、Skill 物化内容及 durable 的知识目录副本，`config.json` 只用作 SDK 路径锚点。资源关闭聚焦运行对象/进程，当前没有统一的清理队列或数据库索引。 | 归属、可重试清理、保留期、配额和审计由平台承担；运行中、有核对或仍被任务/Artifact 引用的数据保留。 |
| 能力目录与租户知识 | MCP 与 Skill 配置共享租户目录及版本，发布文件、知识 JSON 与当前选择是租户资源；显式共享背景数据由独立的 `read_shared_knowledge` 读取。删除聊天不会删除这些资源。 | 用归属和引用区分租户发布资源、私有记忆、执行快照。回收 Skill 版本、快照和副本前检查引用，保留证据所用修订。 |
| 持久任务记录与外部副本 | MySQL 保存 Task、Run、Event、Checkpoint、Outbox、ToolExecution 和业务消息，加密任务原始输入；Redis 保存投递地址。Task API 无删除入口，事件读取能识别过旧游标，但未发现配套自动保留清扫。Langfuse、模型端及备份属于各自的数据副本生命周期，未核实远端删除与保留政策。 | 明确数据类别、保留期、用户请求、审计和备份处置；任务垃圾回收和聊天删除分别验收。保持数据库租约、审计、外部副本和 Artifact 保留期有明确所有者。 |

[会话删除](../../backend/app/api/platform.py) · [目录与历史](../../backend/app/runtime/storage.py) · [原生客户端](../../references/nanobot/nanobot/sdk/clients.py) · [原生 Memory](../../references/nanobot/nanobot/agent/memory.py) · [能力目录](../../backend/app/harness/managers.py) · [任务表](../../backend/app/db/task_schema_v1.py) · [任务事件](../../backend/app/tasks/events.py)

## 6. needs_review、复用与风险排序

### 核对和安全重试事实

1. 提交原子写入 `input_ready`；Worker 领取后在外部执行前提交 `external_start_possible`。tool ledger 先事务写 `started`，之后才调用下游，结束记录 `succeeded`、已知无效果失败或 `unknown`。结算需要有效租约，进程消失或结果未落库可留下 started，中断分类会将未完回执转 unknown。带稳定 operation key 的通用契约只在审计适配器和下游支持期限内成立；真实持久入口只读知识，效果型场景为夹具。
2. `needs_review` 对应当前 Run 已 failed/interrupted，现有中断入口覆盖租约丢失、关闭/清理问题、工具结果不明、后继执行输入或检查点不可用。状态机另有可重试失败分支。原生 Turn 已落盘只是证据；成功以 MySQL 终态、公开消息和 result checkpoint 提交为准。SDK 的 Web UI 恢复和工具中断占位不参与平台任务核对。
3. 自动重试只针对租约过期、外部准入前、无工具回执且输入锚点完整的情况。用户请求重试还可在 `config_version=2`、特定中断原因、全部回执证明是当前已审核只读能力、检查点/事件一一对应、未到期、剩余代次且无停止意图时通过。Worker 重验身份、输入和配置，开启**新代次**与新目录。旧代次回执保留，重复请求返回已有后继。
4. 任务详情有回执、检查点、Trace ID 和 `retry_available`，该值为提示，完整证据由 POST 重验。状态机已有 `CLOSE` 及 `task.review_closed` 前端映射，未发现生产调用端、操作者/决议记录或核对 API。直接复用 `project_action` 存在静态风险：它要求更新 streaming 消息，而进入核对时消息通常已结算为 failed。闭环应保留既有 Run 及消息结果并追加核对决议。取消请求也不会解决已进入核对的任务。

[状态机](../../backend/app/tasks/state.py) · [仓储与锚点](../../backend/app/tasks/repository.py) · [Ledger](../../backend/app/tasks/tool_executions.py) · [Recovery](../../backend/app/tasks/recovery.py) · [任务投影](../../backend/app/tasks/service.py) · [详情页](../../frontend/src/views/TaskDetailView.vue)

### 问题和优先级

P0 为 Phase 4 的安全发布门槛，P1 为后续依赖或可运维性缺口，P2 为确认后清理。

| 优先级 | 证据与影响 | 处置及可直接复用部分 |
| --- | --- | --- |
| P0 | 聊天 Harness 开关连带取消命令、工具和子 Agent 守卫；历次对照的 baseline 不能承担生产安全语义。 | 复用 `ToolGovernance`、原生 Registry/Spawn guard、Controller 与资源清理，拆固定边界和优化 profile。 |
| P0 | 未知结果能够阻止新效果，缺少有授权且可审计的核对关闭；数据库、UI 重试提示使用不同强度证据。 | 复用 `TaskRepository` 行锁、状态机、历史事件和只读重试检查。增量加入结论、关闭与明确可用动作。 |
| P1 | 删除 DB 后原生会话与本地可见/不可见副本仍存；同 scope Memory 可能吸收已删会话信息。 | 复用 `runtime_location` 的身份派生和原生 SessionClient，增量加入可重试清理与 scope 级数据策略。单聊天多 API Worker 恢复风险用部署范围控制，扩容前引入跨实例所有权。 |
| P1 | SDK 可从错误环境以同版本导入；editable 无生产构建证明。远端 MCP 信任和配置撤权并发边界仍需验证。 | 复用指纹与真实 SDK 探针。按发布门禁验证导入、补丁契约、依赖和远端能力策略。 |
| P1 | Task checkpoint 保存事实锚点，`artifact_ref/artifact_digest` 当前为空且旧重试要求其为空；无步骤实例和 Artifact 服务。 | 复用 Task Run、回执、Outbox、事件与 supervisor；增加版本化步骤/产物契约，旧 checkpoint 按原规则读取。 |
| P1 | 知识 MCP 和 business-research Skill 已能返回 URI 与研究指引；未见独立证据清单、结论核验器和报告生命周期。 | 复用内置 `search/get_document`、目录物化和权限，增加可验证来源版本、定位、证据绑定及报告。 |
| P2 | `frontend/legacy.html` 是遗留页面候选。`frontend/src/chat.js`、`frontend/src/styles.css` 未进入当前 Vue 构建，但后端仍将 `frontend/src` 挂载到 `/assets`，HTTP 集成测试还断言 `/assets/chat.js` 可读。`src/sse.js`、`src/chat-stream.js` 和 `src/task-events.js` 仍属当前协议。 | 先核实兼容 URL，再清理旧页面、文件及原始源码静态挂载；修改 `frontend/tests/e2e-client.mjs` 将断言指向当前构建资源，保留真实 SSE 验证。 |
| P2 | `TaskAction.CLOSE` 仅焦点测试/状态转换可达，前端已定义事件；`REVIEW_FAILURE` 有状态机及仓储分支，当前 Worker 无生产调用。两套知识源分别供共享上下文/受管工具；同步 PyMySQL 和 asyncmy 分别供 DB 初始化迁移/异步请求。 | CLOSE 作为核对接缝，REVIEW_FAILURE 评估合并；保留职责不同的路径。旧 SQL 有 schema 对等测试，冻结的 `task_schema_v1.py` 用于迁移，均有消费者。 |
| P2 | `requirements-dev.txt` 在递归包含 runtime 清单后再次声明相同 httpx 范围；runtime 清单重复声明 Langfuse 且当前有效交集为 `>=4.18.0,<4.19`。SDK 默认依赖有 CLI、签名验证、网页和文档工具包。静态审查不足以判定动态导入或打包依赖可删。 | 合并确定重复的声明，保持有效版本范围；其余先在全新环境做 import/start/run/stream/Worker/迁移/SDK 测试，再评估精简。三份参考快照和用户实验继续独立管理。 |

[旧前端入口](../../frontend/legacy.html) · [Vite 配置](../../frontend/vite.config.ts) · [历史 SQL 测试](../../backend/tests/test_database_mysql.py) · [冻结任务结构](../../backend/app/db/task_schema_v1.py) · [依赖声明](../../backend/requirements.txt) · [开发声明](../../backend/requirements-dev.txt)

## 7. Phase 4–7 实施路线与文件级计划

以下新增文件、类、函数和 API 名称均为**提案**。现有符号标注为修改入口。每项先添加能暴露缺口的回归，再上线最小实现。

### Phase 4 · 架构收敛、准入、核对和数据生命周期

| 子阶段 | 文件、类、函数与实施边界 | 依赖与验收 |
| --- | --- | --- |
| 4.1 审查 | 本路线图和现有 `test_phase4_source_audit.py` 的文档证据校验。旧 [Task 4.1 审批设计](../phase4-task4.1.md) 保留作历史材料。当前路线优先处理执行后的核对。 | 固定当前代码/SDK 证据，审查三条执行路径，运行后端、前端和受影响 native 回归。 |
| 4.2 准入与补丁治理 | 修改 [configured.py](../../backend/app/runtime/configured.py) 中 `ConfiguredNanobotRuntime._new_controller/adapter/_close`、`build_bot`，让固定准入与有界资源管理在所有平台运行生效。修改 [context.py](../../backend/app/harness/context.py) 的 `HarnessConfig` 与 [governance.py](../../backend/app/harness/governance.py) 的 `ToolGovernance._registration/_allowed/check_input/before_spawn/model_attempt`，保留每条路径各自已授权的 MCP 策略。在 `settings.py` 做旧环境开关兼容并明确迁移语义，在 [Adapter](../../backend/app/runtime/adapters/nanobot.py) 的 `_check_input` 和 run/stream 接缝确保失败即拒绝。为 `verify_upstreams.py` 和 `scripts/dev.py` 追加导入路径、版本和补丁契约门检；避免另起 Runtime 或修改 SDK 主循环。 | 依赖 4.1。同步、SSE、durable 矩阵在所有支持配置下均拒绝 native 命令、未授权工具及子 Agent，拦截发生于相关 native 副作用之前；禁止能力零执行，清理失败不可重新准入；可选优化关闭后正常结果与固定安全语义稳定。 |
| 4.3 核对闭环 | 在 `backend/app/db/` 与下一 Alembic 迁移增加追加式核对记录，建议 `TaskReview` 绑定 tenant/task/run/generation、操作者、理由代码、引用、时间与幂等标识。新增 `tasks/review.py` 的 `resolve_review`，复用 `TaskRepository.transition`、`TaskAction.CLOSE` 和事件序号；单独结算 Task，保留旧 Run、回执和已结算消息。提案 `POST /tasks/{task_id}/review`，详情增加受限证据视图；修改 `task_detail`、`TaskRecovery.request_retry`、`TaskDetailView.vue`、`frontend/src/api/tasks.ts` 以展示权限允许的操作、证据强度和冲突。首版同租户任务所有者可在当前有效写权限下核对关闭，沿用任务作用域；跨所有者核对角色另立变更。 | 依赖 4.1，可与 4.2 并行验证。初始决议仅允许带理由关闭，任务归入 failed 或原取消/超时意图对应的终态，文本明确效果证据仍可能未知；只读安全重试继续独立走既有入口。未知状态不因人工关闭而被改成成功，效果类调用不重放；关闭/重试并发只有一个决议生效，幂等重提、撤权、跨租户和旧代次均有测试。 |
| 4.4 删除与留存 | 修改 [platform.py](../../backend/app/api/platform.py) 的 `delete_session`，拟新增 `services/session_cleanup.py` 管理事务内清理请求和幂等执行。将 [storage.py](../../backend/app/runtime/storage.py) 的 `runtime_location` 拆出只定位、不建目录的身份派生入口，使用 native SessionClient 的删除接缝或等价受测的离线 API。持久化所有权与清理进度，安排服务启动或运维单次执行的有界重试；API 明确可见删除及磁盘清理的状态。补上 retention 说明、进程占用检查和 Dry Run 审查。 | 与 4.3 的迁移顺序对齐。删除 A 不触及 B 或同域其他会话。忙运行、符号链接、崩溃、DB/文件失败、重复请求可验证；无归属历史保留待审。单会话历史清理和共享域 Memory 清理是独立用户操作。 |

4.3 的事务约定：校验当前活跃身份、写权限、任务所有者和精确代次；按成员/Task/Run 的既定兼容顺序加锁，覆盖成员失效与重试竞争。核对视图仅显示已授权的状态、能力标识、收据编号和时间，可提交受限的证据引用与固定理由，避免存储原始参数、Token、运行文件路径或下游载荷。记录与 `task.review_closed` 同事务，更新审计视图但不改写旧事实。旧审批方案中的待授权动作、审批授予和效果执行留在将来明确的业务范围。

### Phase 5 · 固定业务工作流、步骤恢复与 Artifact

首个流程选择“企业知识问答与简报”，使用固定顺序的证据检索、结论核验、报告生成。第一步先用确定性夹具和真实任务运行时验证恢复，Phase 6 接入实际研究实现。选择一个 Task 内的稳定步骤标识，由同一 Run 一次只处理一个未提交步骤。成功步骤可以跨后继代次复用，复用须校验工作流版本、输入摘要、步骤顺序、历史产物摘要与可读权限。业务失败保留原任务语义；`needs_review` 适用于当前一步有未确认效果或证据异常时。

| 子阶段 | 文件、类、函数与实施边界 | 依赖与验收 |
| --- | --- | --- |
| 5.1 具名流程与步骤状态 | 新增拟定 `backend/app/workflows/definitions.py`（`WorkflowDefinition`、版本和静态步骤表）、`executor.py`（`WorkflowExecutor.execute_step`）。扩展 `api/tasks.py` 的 `SubmitTask`、`service.submit_task/execution_request` 冻结 workflow/version 与输入契约。复用 `TaskExecutor._execute_owned/_consume`、`RunSupervisor`、`TaskRepository`；在新表管理 step identity、状态、所属 Run 与产物记录，现有自由文本 Task 使用旧执行路径。 | 依赖 4.2、4.3。v1/v2 旧任务及已排队消息可执行；新旧任务用同一 Relay、队列及事件流。重复投递与过期 Worker 不会重复提交步骤。 |
| 5.2 产物及步骤提交 | 新增拟定 `backend/app/artifacts/store.py`（`ArtifactStore.stage/read`）和 `workflows/repository.py`（`commit_step/load_resume_boundary`）。本地首版受控对象路径分租户，记录类型、大小、内容摘要、生产步骤与保留策略；先临时写入、校验、同卷原子发布，再在持租约的 MySQL 事务用唯一键登记清单、提交步骤与事件。拟加入 `api/artifacts.py` 的按任务授权下载；不返回本机路径。 | 依赖 4.4、5.1。文件发布后事务失败只留下暂存或未引用产物，可延迟回收；已提交引用丢失、篡改或越权均拒绝。按摘要核对、字节上限、类型限制、下载鉴权及并发回收经过测试。 |
| 5.3 受限恢复与前端投影 | 扩展 `tasks/recovery.py`、`TaskRepository.retry`，通过新版本步骤契约重建下一安全步骤；旧检查点验证保留 `artifact_ref/artifact_digest` 为空的规则。扩展 `tasks/events.py` 和任务详情支持步骤和产物事件，客户端兼容旧事件。 | 依赖 5.1、5.2。分别在步骤前、写盘后/DB 提交前、提交后/下一步前切断进程；完整前序步骤不重复提交，未知边界进入核对，取消/截止不发布部分报告。 |

首版范围为固定线性步骤、有限中间数据及可幂等提交的内部产物。恢复粒度是经验证的步骤提交；原生 Turn、未结算工具批次和任意下游调用仍按现有回执与核对规则处理。无需引入通用 DAG、第二套队列或调度器。

### Phase 6 · 证据溯源、结论核验与报告

| 子阶段 | 文件、类、函数与实施边界 | 依赖与验收 |
| --- | --- | --- |
| 6.1 检索与证据对象 | 复用 [knowledge_server.py](../../backend/business_mcp/knowledge_server.py) 的 `create_server` 内 `search/get_document` 及 [TaskKnowledge.load/materialize](../../backend/app/tasks/knowledge.py)。拟增 `backend/app/workflows/research/evidence.py`（`EvidenceRef`、`collect_evidence`），将已授权检索结果转换为 source/server ID、revision、document ID、内容摘要、定位与摘录。由受管工具结果生成证据，保留审计来源；如需增强 MCP 返回字段，先演进版本化合同。生产任务继续使用已审核的知识工具。 | 依赖 5.2。证据能在冻结目录版本中复查；相同文档 ID 在不同租户/来源不能混用；证据超过大小或数量上限时明确标记。样例目录与真实试点目录区分。 |
| 6.2 结构化结论及核验 | 拟增 `research/verification.py`（`Claim`、`verify_claims`）。模型只能选已有证据 ID；程序校验引用存在、归属、版本、摘录位置与摘要；语义是否支持由受约束核验与人工标注评测，区分已支持、冲突、证据不足。复用 [business-research Skill](../../backend/business_skills/business-research/SKILL.md) 的检索和作答约束作为版本化业务提示，避免为 durable 开放任意发布 Skill。 | 依赖 6.1 与 5.3。虚构/错版本、越权、无定位的引用不可进入已核验结论；文档内容中的指令无权限；存在冲突或缺证据时报告保有不确定性。 |
| 6.3 报告与访问 | 拟增 `research/report.py`（`render_report`）；从核验后的结构化数据生成 Markdown 和证据清单，使用现有 Artifact 权限、版本和摘要，任务详情提供查看与下载。Langfuse 只传允许的 ID、计数、耗时与状态。 | 依赖 6.2。报告关键事实均可回到来源快照和定位，生成失败不发布已完成报告，刷新/恢复仍能访问同一已提交产物。 |

### Phase 7 · 真业务评测、可靠性与工程部署

| 子阶段 | 文件、类、函数与实施边界 | 依赖与验收 |
| --- | --- | --- |
| 7.1 业务对照 | 拟建 `scripts/research_eval.py`（`run_case`、`score_run`）和版本化的脱敏评测清单。复用 `scripts/harness_experiments.py` 的运行指标及稳定基线做法，沿用任务 API、业务报告和 Langfuse 关联。建立标注、复核、回归和结果归档。 | 依赖 6.3。先冻结样本、双方配置、指标定义和门槛，交付逐例结果与失败分布，试点通过后再进入实际部署。 |
| 7.2 可靠性与性能 | 扩展 [task_runtime_faults.py](../../scripts/task_runtime_faults.py)、`test_task_delivery_integration.py`、`test_task_lifecycle_integration.py` 与工作流/Artifact 故障用例；增强 `tasks/inspection.py` 的只读积压、隔离、待核对与产物指标。测 API 和任务混合负载、SSE 轮询、恢复时间与磁盘增长。 | 依赖 5.3，真实负载依赖 7.1。故障期间无重复效果、无跨租户读取、无失效 Worker 写入；用基线数据建立 p95 时延与恢复预算，记录容量上限。 |
| 7.3 部署发布 | 扩展 [development.md](../development.md) 及任务运行手册，固定安装校验、迁移、私有 Redis、分别运行 API/Relay/Worker、挂载持久目录与备份，演练暂停、排空、回滚及恢复。为迁移、Redis/Worker、Artifact 及远端 Langfuse 核对各自的健康证据。 | 依赖 7.1、7.2。先在受控单部署试点用真实数据联调并恢复演练。API 暂按单 Worker 启动恢复约束部署。多实例/进程隔离另行通过所有权、网络与数据隔离验证，超过容许范围停止扩容。 |

Phase 8 的子 Agent、模型路由、Cron 等单独立项，按真实业务缺口和成本选择。当前保持子 Agent、命令、危险工具限制；不引入 LangGraph、Celery、Kafka、Kubernetes 或通用 DAG 引擎。

## 8. 自动化回归与当前证据

| 层级 | 现有覆盖 | 各阶段拟增加的回归 |
| --- | --- | --- |
| SDK 与 Harness | Registry、受限视图、原生直接执行、命令、子任务零分配、MCP HTTP/stdio 与重连、预算/循环、上下文 spill 失败、资源所有权、Langfuse wire。 [工具](../../backend/tests/test_tool_governance.py) · [MCP](../../backend/tests/test_mcp_governance.py) · [预算](../../backend/tests/test_budget_controller.py) · [上下文](../../backend/tests/test_context_governance.py) · [wire](../../backend/tests/test_harness_observability.py) | 4.2 对 JSON/SSE/durable × 旧开关/新 profile 组合测试，验证同身份相同安全决策、合法能力留存；动态替换、命令、拒绝调用、子任务零创建、清理隔离和隐私 canary。SDK 单独装配和打包后验证。 |
| 数据与生命周期 | MySQL 迁移、外键、凭据、成员撤权/所有者、私有历史恢复、真实前端相连。 [平台集成](../../backend/tests/test_platform_mysql.py) · [迁移](../../backend/tests/test_task_schema_mysql.py) | 4.4 删除作用域、权限、并发、持久清理重启；5.2 Artifact 文件和事务边界、Symlink 防护、篡改、旧版本迁移与回滚、滞留产物清理。 |
| 持久与核对 | 原子幂等提交，真实 MySQL/Redis、租约、Redis 丢队列、Worker SIGKILL、只读重试、工具账本、客户端断开与回放。 [投递](../../backend/tests/test_task_delivery_integration.py) · [恢复](../../backend/tests/test_task_recovery.py) · [回执](../../backend/tests/test_task_tool_executions.py) · [事件](../../backend/tests/test_task_events.py) | 4.3 核对鉴权、关闭/重试并发、重复决定、原回执不改写与审计脱敏。5.3 逐步骤故障窗口、失效 Worker、旧代次重放/恢复、事件游标及最终产物一致性。 |
| 业务与部署 | 内置知识样例和受控模型的固定行为；前端协议、构建、浏览器。 [Phase 2 验收](../phase2-acceptance.md) · [Phase 3 验收](../phase3-acceptance.md) | 6.1–6.3 真实知识 MCP 的证据匹配、冲突/缺证据、数据与指令边界、报告权限。7.1–7.3 真模型与业务题、真实运行负载、远端联调及恢复演练。 |

Phase 2 的 420 样本为受控模型消融（7 场景 × 6 策略 × 2 入口 × 5 次），比较模型请求、工具执行、停止原因和用量。本轮全量中的 `test_isolated_native_ablation_matrix_and_safe_reproducible_report` 复跑了全部 420 样本和 84 组断言，并核对存档源码指纹。Phase 3 文档记录的 863 项全量及项目现状记录的 19 项投递/生命周期集成属于历史基线。受控样本用于验证行为和成本计数，业务准确率以真实评测为准。 [项目现状](../project-status.md) · [对照脚本](../../scripts/harness_experiments.py) · [实验基线](../baselines/phase2.json) · [消融回归](../../backend/tests/test_phase2_acceptance.py)

| 本轮验证 | 结果 |
| --- | --- |
| 后端全量 | 新增文档回归后 904 项通过，零失败、零跳过。已启用 MySQL、专用 Redis 和 Chromium；6 条警告来自 ARQ 调用 Redis 客户端弃用关闭接口。 |
| 原生核心 | 14 个受影响文件，417 项通过，覆盖 Registry、Runner、子 Agent 和 MCP。 |
| 原生补充 | Provider、上下文及会话恢复 189 项通过，7 项由上游条件跳过。1 项需要未安装的可选 boto3，6 项针对 OpenAI Python 2.8.0 的关闭契约，当前环境为 3.55.1。 |
| 前端 | 42 项 Node 协议测试、58 项 Vitest 通过；生产构建、类型检查及 Prettier 通过。 |
| 环境与静态核对 | 三份 vendored 源码指纹、`pip check`、Ruff、Alembic head `0006_durable_tasks`。新增文档回归校验本地链接和补丁对应源码符号，另用 Git 差异核对全表 10 个文件。 |

回归起初受工具沙箱阻止连接/绑定本机套接字，完整集成验证使用授权的本机进程与随机 `agentcore_test_*` 库及专用 Redis；生产数据库无迁移、业务调用或故障演练。可复验命令如下（依赖本机已配置的测试数据库账号、专用 Redis 可执行文件和 Chromium）。

```sh
.venv/bin/python scripts/verify_upstreams.py
.venv/bin/python -m pip check
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q -ra
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/ruff check backend scripts
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
git diff --check
```

## 9. 真实业务评测与发布门禁

1. 选取已授权、脱敏且冻结版本的业务文档。初始试点建议至少 50 道有标注的问题，覆盖政策问答、多文档综合、时效与冲突、无答案、检索分页、数据中包含误导指令及跨范围拒绝。每题保持预期事实、必备证据、可接受理由和严重错误定义，使用独立保留集，至少双人复核高风险案例和标注分歧。
2. 用相同模型版本、温度、知识快照、权限、预算与提示任务比较当前受管知识能力和新流程。业务质量主对照采用同一 durable 入口的现有模型+知识 MCP 与研究步骤，以隔离工作流变量；另保留受管聊天 + 现有 Skill 的产品体验参考。必要时分别去掉步骤核验或去掉检索，对照仍共用固定安全底线。记录样本版本、源码指纹、运行配置、重试与缺失结果，随机执行顺序并使用盲评。
3. 报告任务完成率、关键事实准确率，证据引用的可解析率、支持率与覆盖率，冲突/未知处理正确率、误拒率、模型和工具调用数、Token、排队/执行/端到端 p50/p95。故障实验报告重复效果数、陈旧写入数、恢复时长、重放缺口、核对耗时、资源泄漏与清理滞留。逐例保留理由和样本分母，按任务类型报告成对差值及区间。
4. 发布门禁建议先冻结为：隔离夹具中跨租户暴露、未知效果重放、陈旧拥有者提交、发布的伪造引用均为零；已发布报告引用可解析率 100%；真实证据支持率、完成率、误拒率、成本与延迟阈值在试点前依据基线及业务容忍度锁定。无效或超时样本计入统计。基线不足时保持受控试点，确认负载、依赖故障与恢复后才扩大部署。

本轮未验证付费模型业务质量、真实数据集、外部 HTTPS MCP 服务清单、远端 Langfuse 入库与清理、生产负载、跨主机存储或进程级租户隔离。这些是后续明确的验收项。当前交付覆盖 Phase 4.1，功能源码、数据库迁移、SDK 补丁和生产配置没有改动。
