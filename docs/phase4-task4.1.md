# Task 4.1 · 权限审批源码审查与设计

审查基线为已通过 Phase 3 本机验收的 `f688464170c400234889cdb84aca2e9d9cb04094`，当前迁移头为 `0006_durable_tasks`。本机确认 FastAPI `0.124.4`、SQLAlchemy `2.0.58`、Langfuse `4.18.0` 与从仓库 `references/nanobot` 加载的 nanobot-ai `0.4.1`。本任务交付源码证据、方案和可执行验证。 [Phase 3 验收](phase3-acceptance.md) · [固定源码指纹](upstream-versions.json)

## 现有能力与待补契约

| 证据 | 源码入口 | 符号 | 当前行为与 Phase 4 所需能力 |
| --- | --- | --- | --- |
| E01 | [JWT 鉴权](../backend/app/auth.py#L62) | `current_user` | 请求验证签名、有效期和租户，从 MySQL 取得当前成员身份。GET 支持会话 Cookie。审批写操作沿用 Bearer 和当前身份。 |
| E02 | [实时身份](../backend/app/auth.py#L92) | `active_identity` | 检查租户、账户和成员有效性。审批决议及工具准入需增加事务内当前读，以处理与撤权并发。 |
| E03 | [资源归属](../backend/app/services/resources.py#L64) | `resource` | 私有 Agent、模型及会话受所有者限制。审批者需有独立的最小审批视图。 |
| E04 | [成员更新](../backend/app/api/platform.py#L201) | `update_membership` | 修改成员关系使用行锁。审批服务需与该锁协调，覆盖成员失效、角色变化和自批限制。 |
| E05 | [任务归属](../backend/app/tasks/service.py#L299) | `owned_task` | 仅按当前租户和提交者读取任务。审批查询使用单独作用域，原有任务查询和 SSE 继续保留所有者边界。 |
| E06 | [执行配置](../backend/app/tasks/service.py#L508) | `execution_request` | Worker 领取后核验身份、配置摘要及加密输入。审批首版须同时核验被冻结的业务操作和有效审批。 |
| E07 | [持久能力清单](../backend/app/tasks/knowledge.py#L26) | `TaskKnowledge.load` | Durable Agent 目前只装配选择过且经过审计的内置知识工具。审批能力须有独立的固定版本适配器和数据契约。 |
| E08 | [实际工具调用](../backend/app/harness/governance.py#L295) | `ToolGovernance._execute` | 现有鉴权、循环、预算和资源所有权检查在 native Tool 边界运行。审批应复用此入口，工具账本事务承担最终准入。 |
| E09 | [工具凭据](../backend/app/tasks/tool_executions.py#L89) | `ToolLedger._start` | 先验证 Run 归属、写 MySQL 调用凭据，然后才触发实际执行。审批的一次性消耗可加入此事务。 |
| E10 | [外部调用围栏](../backend/app/tasks/repository.py#L268) | `TaskRepository.check_external_admission` | 校验当前代次、Worker、租约、状态和截止，适用于审批通过后的执行。 |
| E11 | [Task 重试](../backend/app/tasks/repository.py#L348) | `TaskRepository.retry` | 自动恢复只覆盖调用准入前中断，准入后显式重试依赖只读证据。批准的动作需要独立的重试策略。 |
| E12 | [真实 SDK 注册表](../references/nanobot/nanobot/agent/tools/registry.py#L223) | `ToolRegistry.execute_prepared` | 已校验调用经过现有执行拦截器；如果已准备的工具被替换，SDK 会中止调用。 |
| E13 | [原生流式 SDK](../references/nanobot/nanobot/nanobot.py#L206) | `Nanobot.run_streamed` | 启动一个有后台生产者的 RunStream。长期等待审批需要由 AgentCore 管理持久生命周期。 |
| E14 | [原生恢复](../references/nanobot/nanobot/session/recovery.py#L323) | `restore_runtime_checkpoint` | 待执行的工具会物化为中断且结果未知的记录。SDK 的检查点恢复可用于理解执行进度。 |
| E15 | [原生 Web UI 恢复](../references/nanobot/nanobot/webui/recovery.py#L257) | `RecoveryCoordinator._recover_session` | 未知工具状态进入等待用户处理；该组件属于 nanobot Web UI 的会话恢复。 |
| E16 | [观测隐私](../backend/app/observability/privacy.py#L106) | `sanitize_span` | OTLP 保留允许的元数据和指标。审批决议须以 MySQL 审计为准，追踪只接受经批准的关联 ID。 |

当前数据契约支持 Task、Run、Event、Checkpoint、Outbox 与工具凭据，表中缺少审批请求、审批主体、过期时间、决议与消耗记录。现有 `needs_review` 对应已中断或失败的 Run，用于不确定结果处理。审批等待是尚未开始业务动作的阶段，需有独立状态。 [任务状态](../backend/app/tasks/state.py#L7) · [0006 冻结结构](../backend/app/db/task_schema_v1.py#L74)

## 首版选择

从**提交时已确定的一项受控业务动作**开始建设持久审批闭环。提交者通过类型化输入选择能力与目标，服务端验证并冻结操作，先写入待审批的 Task 和 Run。审批通过后将原 Run 入队，Worker 用原有围栏和工具账本执行被冻结的操作。首个验证适配器使用隔离测试下游，生产功能默认关闭。普通自由文本 Task、同步聊天和已审核只读能力保留现有执行契约。

在模型执行中发现待审批动作是后续扩展方案。它需要跨 Worker 保存可信操作意图，并证明新执行不会重新进入已产生效果的调用路径。nanobot 的 `awaiting_tools` Checkpoint 记录模型计划，恢复时会为未完成调用补中断结果；`RunStream.cancel()` 与 `aclose()` 管理本地执行生命周期。Web UI 恢复逻辑实现的是会话恢复提示。首版采用审批前置的路径，把它们用于已有聊天、资源清理和诊断。 [原生工具批次边界](../references/nanobot/nanobot/agent/runner.py#L566) · [RunStream](../references/nanobot/nanobot/sdk/streaming.py#L24)

## 授权、输入与审计

- 申请人需是当前有效的 `owner`、`admin` 或 `member`，并通过任务、Agent、能力和目标归属校验。审批人首版选用同租户有效的 `owner/admin`，且与申请人不同。单用户租户可以使用已有只读功能。
- 决议与执行准入各检查一次当前资格。提交后的角色降级、成员禁用、Agent 禁用、目标归属变化，以及能力、审核策略或输入版本变化，都应在准入阶段拒绝调用。记录成员权限版本，撤权后重新授予权限也须重新申请。审批是在原有权限上的附加条件。
- 冻结元组包含租户、申请人、Task、Run、代次、Agent、能力及版本、策略版本、业务操作标识、授权目标和规范化参数摘要。服务端为动作定义稳定类型、默认值、长度和唯一编码；从受管适配器取得业务操作标识。模型调用 ID、SSE 序号和参数摘要各有独立职责。
- 原始结构化参数采用认证加密保存，并以独立用途和上述身份字段绑定。审批人可见的是该能力生成的结构化预览，包括动作、可识别目标及关键后果。审批视图使用字段白名单，普通任务消息、连接凭据、原始载荷和模型上下文保持原有访问域。用户评论可延后，审核理由首版用固定代码。
- 追加记录申请、决定、到期、撤销、授予消耗和效果结算。决定事件记录实际数据库身份和权限策略版本，保持不可覆盖。审计按主体、租户和审批记录授权；Langfuse 仅用于受控关联，保留现有脱敏与导出故障隔离。

审批能力来自平台审计过的适配器清单。MCP 的 `readOnlyHint`、`idempotentHint` 和 native 重连标志只用于理解 SDK 行为。 [Phase 3 工具范围](phase3-task3.7.md)

## 数据模型与状态转换提案

| 对象 | 建议改动与约束 |
| --- | --- |
| `tasks`、`task_runs` | 为审批任务增加显式执行类型和 `approval_pending` 状态。待审批时 Run 尚未领取，无租约、无外部准入标记，排队截止为空。获批时才设置排队期限。已进入排队的 Run 继续使用当前的状态机围栏。 |
| `task_approvals` | 成员、租户、Task、Run 和代次使用复合作用域键。包含申请人、审核人、状态与决议版本、密文和摘要、能力/策略版本、审核截止、授权有效期以及 `consumed_at` 与关联执行凭据。首版每个 Run 最多一条审批，决议原值与授权撤销、消耗分别记录。索引覆盖租户审批列表和待审批到期扫描。 |
| `task_approval_events` | 审批内单调序号、不可变操作者与状态转换，约束同一决定只写一次。与 TaskEvent 分别投影。TaskEvent 仅回放所有者可以看到的审批状态摘要。 |
| `task_outbox` 与 `tool_executions` | 决议、Task/Run 排队和 Outbox 同事务提交，沿用当前 Redis 寻址协议。工具准入写入 `started` 时一并消耗授权并关联实际凭据。原有工具凭据继续记录成功、确定无效果或未知效果。 |

审批状态采用 `pending`、`approved`、`rejected`、`expired`、`cancelled`。批准后的撤销单独记录 `revoked_at/by`。未入队的 Task 由审批转换处理用户可见状态。现有结果投影需要找到流式助手消息，建议批准与创建该占位消息同事务执行，并给批准前取消、拒绝和过期提供单独投影路径。 [当前任务消息投影](../backend/app/tasks/service.py#L448)

```mermaid
stateDiagram-v2
    state "待审批" as Pending
    state "已排队" as Queued
    state "运行中" as Running
    state "正在停止" as Stopping
    state "执行失败" as Failed
    state "已取消" as Cancelled
    state "已超时" as TimedOut
    state "待核对" as Review
    state "已完成" as Done
    [*] --> Pending
    Pending --> Queued: 授权通过并提交 Outbox
    Pending --> Failed: 拒绝审批
    Pending --> Cancelled: 申请人取消
    Pending --> TimedOut: 审批超时
    Queued --> Running: Worker 领取
    Queued --> Cancelled: 取消或撤销
    Queued --> TimedOut: 排队超时
    Running --> Failed: 准入前权限失效
    Running --> Done: 结果提交
    Running --> Review: 执行结果不确定
    Running --> Stopping: 取消或运行超时
    Stopping --> Cancelled: 确认停止
    Stopping --> TimedOut: 超时停止完成
    Stopping --> Review: 效果待核对
```

审批到期、授权到期、Task 总截止和 Run 运行截止分别定义，以 MySQL UTC 为准。审批通过只改变提交后的排队状态。批准后排队窗口取总截止、授权有效期和排队预算中的最早值。Worker 在实际调用前还应重查时钟及授权。批准动作首版使用单代执行，后续再次申请关联原审计记录，并按下游业务契约处理对账和业务标识。

## 事务与故障边界

1. **提交。** 先完成授权和确定性参数解析，同一事务写入待审批 Task/Run、审批记录及安全事件。入队由有效决议触发，因此审批等待无需 Redis 地址、Worker 槽或心跳。
2. **裁决。** 按 Task → Run → Approval 顺序锁定记录，检查期望版本、MySQL 时钟和当前成员权限。所需租户、账户或成员行使用固定顺序的当前读，并覆盖与现有成员更新事务的竞争。批准和拒绝只有一个胜者，同主体同决议的合法重放返回已提交记录。
3. **执行。** 领取后解封被批准的指令。复用 SDK Registry 的已有校验与拦截器、Harness 预算、Worker 所有权和工具账本。最终以同一数据库事务比较审批绑定和当前授权，原子消耗授权、写工具凭据及事件。提交确认后通过受审计的适配器执行，业务接收方对受信任操作键负责去重。
4. **撤销与取消。** 在授权消耗前，撤销与工具准入争同一行锁，先提交的动作确定后续路径。授权已被消耗时保留原决议和工具记录，取消只停止后续工作；未决效果留给对账。数据库不可用、提交确认不明、下游已生效但回包丢失，均按已知事实停止盲目重试。
5. **排空。** 沿用 `TASK_SUBMISSIONS_PAUSED` 暂停新申请和新批准所触发的入队。既有决议的幂等重放、查看、拒绝、取消和到期扫描继续可用。诊断单独计数待审批记录，运行排空后保留审批审计。滚动启用前统一 API、Relay、Worker 和前端契约。

## API 与用户界面提案

| 入口 | 范围 |
| --- | --- |
| `POST /api/v1/approvals` | 受控动作申请，要求幂等键，在成功提交后返回申请、Task 和 Run 标识。原有 `POST /api/v1/tasks` 继续接受自由文本。 |
| `GET /api/v1/approvals`、`GET /api/v1/approvals/{id}` | 按租户分页返回本人申请或审批人有权查看的最小视图，并标明决议版本与截止。 |
| `POST /api/v1/approvals/{id}/decision` | 传入期望版本、决议及固定理由代码。作用域外返回 404，缺少权限返回 403，过期、版本变化或已裁决冲突返回 409。 |
| `POST /api/v1/approvals/{id}/revoke` | 同租户且具备当前审批资格的原批准者撤回尚未消耗的授权。超期或已使用返回冲突，并保留已存在的工具凭据。 |

任务详情显示等待审批、拒绝、过期及已排队后的运行进度。审批视图展示操作范围、目标、决定与到期时间。Task SSE 通过安全状态事件更新所有者界面，审批列表使用独立的鉴权查询。

## 后续实施

| 任务 | 文件入口与验收门 |
| --- | --- |
| **4.2 数据和状态契约** | 新增 `backend/alembic/versions/0007_task_approvals.py`、`backend/app/db/approval_schema.py` 与审批状态测试。扩展 `backend/app/db/task_schema.py` 的当前映射、`backend/app/tasks/state.py` 与 `repository.py`，保留 0006 冻结定义。验证从已填充的 0006 与空库升级，检查租户、截止时间与一次性消费约束。 |
| **4.3 审批服务与 API** | 新增 `backend/app/api/approvals.py` 和 `backend/app/tasks/approvals.py`，接入现有身份、凭据与 Relay 到期扫描。验证自批、越权、降级、审批冲突、重放和 Redis 故障下的数据库原子性。 |
| **4.4 执行和副作用边界** | 复用 `backend/app/tasks/worker.py`、`tool_executions.py`、`backend/app/harness/governance.py` 与 native Registry。围绕唯一受控适配器验证严格参数绑定、死锁重试、消耗 ACK 丢失、SIGKILL 和独立效果账。 |
| **4.5 审批界面与验收** | 扩展 Vue 任务中心、审批入口、API 客户端和 task SSE 契约。补充 Playwright 角色视图与重连、OTLP 脱敏以及排空回滚演练，复跑 Phase 3 的发布检查。 |

## 重点测试与验收标准

| 关键风险 | 自动化验证 |
| --- | --- |
| 审批越权与敏感字段泄露 | 真实 MySQL 的同租户不同主体及跨租户用例。自批、被禁用成员、普通成员、过期令牌、错误能力与资源归属均无法产生执行凭据。用 canary 检查 API、任务 SSE、队列、日志和 OTLP。 |
| 状态和时间竞争 | 并发批准/拒绝、批准/截止、撤销/准入、角色更新/准入、撤权后重新授权、重复请求和审计写入回滚。在数据库时钟和明确的锁顺序下验证唯一决议、唯一 Outbox 和唯一消耗。 |
| 内容偷换、许可复用及旧 Worker | 改变参数默认值、目标、能力版本、策略版本、代次、审批身份或加密作用域，统计下游调用必须为零。两 Worker 竞争同一批准只允许一个持久执行凭据。 |
| 结果未知 | 在消耗事务之前、提交确认之前、调用前、远端效果之后、回包后与结果持久化前分别注入中断。以独立效果计数和下游对账证据验证保守恢复。 |
| 等待、投递与旧功能 | 等待审批时实际流式模型和工具调用计数为零。启动重连和 Redis 丢失后，只有已批准且在有效期内的任务可以取得执行资格。继续运行旧对话、只读 MCP、RBAC、预算、取消、SSE 和观测回归。 |

## 本轮已验证

- 审查测试核验 16 处源码锚点与本地链接，并在真实固定版 SDK 中演练拦截器拒绝、工具被替换和待执行工具的 Checkpoint 恢复。工具被拒绝或未完成时，测试计数和恢复记录符合上述边界。
- 按 [Phase 3 验收命令](phase3-acceptance.md) 运行全量回归，后端 866 项、前端 95 项全部通过，零跳过。生产构建、格式、Alembic 迁移头及三份上游指纹核验通过。测试 Worker 关闭时产生 6 条既有 ARQ 弃用提示。
