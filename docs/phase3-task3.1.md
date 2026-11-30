# Task 3.1 · 持久化任务运行时审查与设计

审查日期 2026-11-28。源码基线为 `9d593a9b6b4589e92c4b587a84e9dff8f4b90188`。本文记录现状、Phase 3 设计和验收门槛。

## 1. 当前已有能力与缺失能力对照

后端应用版本 `0.1.0`，本机实测 Python `3.13.12`、FastAPI `0.124.4`、SQLAlchemy `2.0.58`、Langfuse `4.18.0`。持久层使用 MySQL、asyncmy 和 Alembic，代码最低支持 MySQL `8.0.16`，迁移头为 `0005_loop_stop_reason`。前端为 Vue 3、Pinia、Vue Router、Vite 和 TypeScript，应用包版本 `0.1.0`。nanobot-ai `0.4.1` 实际从本仓库 `references/nanobot` editable 加载，当前 2,468 个跟踪文件的 SHA-256 为 `fc4d31d4d36f89087f3dcb9a100fcd1d30bbd1d9712f0e6e35962d62a22f07aa`。快照含已记录的 U0 工具拦截、最小 U1 子 Agent 装配、U2 模型准入、上下文截断回退和 MCP 身份过滤补丁。Learn Claude Code 和 DeerFlow 保留为固定参考源码。 [依赖锁](../backend/requirements-local.lock) · [前端清单](../frontend/package.json) · [数据库说明](database.md) · [三上游指纹](upstream-versions.json) · [补丁记录](upstream-patches.md)

| 领域 | 现有能力及源码证据 | Phase 3 缺口 |
| --- | --- | --- |
| 执行入口 | `POST /api/v1/chat` 等待当前执行结果，`POST /api/v1/chat/stream` 由响应体驱动执行。`prepare_chat` 鉴权、锁定既有 session 行、检查是否存在 `streaming` 消息、加载历史及模型配置、提交一对消息后释放行锁。`run_id` 为本次请求标识。 [入口](../backend/app/main.py#L128) · [准备与终结](../backend/app/services/chat.py) | 独立任务提交、提交幂等键、后台 Worker、任务查询和执行历史。 |
| 数据库 | 应用 ORM 含 `users`、`roles`、`tenants`、`memberships`、`model_credentials`、`model_configs`、`agents`、`sessions`、`messages`。消息有租户关联外键、会话顺序、同 Run 同角色唯一约束、结果及用量。助手状态为 `streaming/completed/failed/cancelled`。归档和删除经 `require_idle`。 [Schema](../backend/app/db/schema.py) · [会话锁](../backend/app/services/resources.py#L111) · [会话 API](../backend/app/api/platform.py#L313) | 独立 Task、Run、Event、Checkpoint、投递记录及工具执行凭据。消息状态继续服务聊天展示。 |
| Runtime 与 Harness | `ConfiguredNanobotRuntime` 在进程内串行准入，按次装配 bot、模型、私有存储和 MCP/Skill。Adapter 调用 `Nanobot.run` 或 `run_streamed`。Harness 的 Controller、ContextVar、预算、Loop 检测、资源清理及 `ExecutionContextHook` 在运行进程中生效。现有 `checkpoint` Hook 验证运行上下文。 [装配](../backend/app/runtime/configured.py) · [Adapter](../backend/app/runtime/adapters/nanobot.py) · [Hook](../backend/app/harness/hooks.py#L106) | Worker 进程装配、跨进程租约、失效代次拒绝、可审计的恢复边界。 |
| 异步、取消与超时 | 已使用 asyncio、AnyIO、异步 MySQL、SDK 的后台 Task 与进程内事件队列。SSE 断线取消迭代并关闭 `RunStream`，聊天写 `client_disconnected`。Harness 有排队、运行、清理限制。API 启动时把全部遗留 `streaming` 消息标记 `server_shutdown`，注释明确限定单 Worker 场景。 [SSE](../backend/app/api/streaming.py) · [启动恢复](../backend/app/services/chat.py#L249) · [Harness 资源](../backend/app/harness/resources.py) | Redis/ARQ、跨进程心跳、排队截止、显式取消、失联检测和按状态安全恢复。 |
| 事件和 Vue | 旧 SSE 发送 `event:`、`data:` 和心跳。Harness 进度有局部序号和有界缓冲，满时可丢。Vue Workbench 通过带 Bearer 的 Fetch POST 消费事件，停止按钮中止浏览器流，刷新可重新查询消息历史。 [进度](../backend/app/harness/progress.py) · [客户端](../frontend/src/chat-stream.js) · [工作台状态](../frontend/src/stores/workspace.ts#L415) | 稳定事件游标、持久化回放、断线后的实时追尾、任务中心和服务端控制。 |
| 会话及原生恢复 | `runtime_location` 按租户、Agent、用户分区工作区及会话目录，原生键为 `agentcore:{session_id}`。只在私有原生历史为空时用已鉴权、有限的公开对话初始化。nanobot SessionManager 使用本地 SQLite。 [存储与初始化](../backend/app/runtime/storage.py) · [原生存储](../references/nanobot/nanobot/session/manager.py#L430) | Run 级恢复记录、平台与原生身份关联、跨宿主机的存储发现、陈旧执行的文件写入隔离。 |
| 工具与可观测性 | 治理入口 `ToolGovernance._execute` 保留原生执行对象，启用时允许受管只读 MCP 与限定会话内的原生 `MessageTool`，限制子 Agent。Langfuse 已有 Run 根、原生 OpenAI-compatible Generation、Anthropic observer、实际工具 Span 和 Harness 汇总，复用脱敏 OTLP 导出。 [治理](../backend/app/harness/governance.py#L187) · [观测服务](../backend/app/observability/service.py) · [观测文档](observability.md) | 工具效果凭据及对账、跨重试 Task 关联、Worker 观测生命周期和查询限权。 |

当前流式链路可以沿下面的入口复现。

```text
Vue Workbench → Fetch POST /api/v1/chat/stream → prepare_chat / MySQL
  → ChatStreamingResponse → ChatRun.stream → ConfiguredNanobotRuntime.stream
  → Harness + NanobotRuntimeAdapter → Nanobot.run_streamed → AgentLoop / Runner
  → 脱敏事件 → SSE，助手消息终态 → MySQL
```

### 固定版 nanobot 的真实恢复能力

- `run_streamed()` 返回 `RunStream`。事件队列上限 256，`stream_events()` 单消费者。提前关闭会触发 `aclose()`，`cancel()` 委托同一路径取消并等待 asyncio Task。`wait()` 暴露完成结果及运行错误。这些接口可直接复用在 Worker。 [SDK 入口](../references/nanobot/nanobot/nanobot.py#L206) · [RunStream](../references/nanobot/nanobot/sdk/streaming.py#L24)
- Runner 通过 `checkpoint_callback` 将 `model_input`（压缩后输入）、`awaiting_tools`（待调用或部分完成）、`tools_completed`、`final_response` 等边界交给 AgentLoop 和 SessionState。SQLite 按会话保存 checkpoint，核对原生 session generation，原生 turn 提交时清掉中断信息和 checkpoint。摘要 checkpoint 另有用途，用于转录边界及上下文压缩。 [Runner](../references/nanobot/nanobot/agent/runner.py) · [持久化](../references/nanobot/nanobot/session/state.py#L673) · [SQLite](../references/nanobot/nanobot/session/sqlite_store.py)
- `_restore_turn` 将原生中断资料纳入下一次会话装配。`restore_runtime_checkpoint` 保留已完成工具结果，把待完成调用记录为 `_recovery_interrupted`，文本提示其外部结果未知。原生 WebUI 的 `RecoveryCoordinator` 筛选其自己的会话，能从合法的 `final_response` 恢复已保存答案，其他可继续的执行经显式确认再投递内部 continuation，使用可信恢复元数据。AgentCore 当前走 SDK 的 direct turn，公开 SDK 提供 `run`、`run_streamed`、`sessions.get/export/restore` 和会话持久化回调。`restore` 只导入空会话，`SessionSnapshot` 的导出内容与运行、配置和工具效果均须独立验证。该 SDK 路径缺少通用 `resume(run_id)` 契约。 [Loop 恢复](../references/nanobot/nanobot/agent/loop.py#L1996) · [中断物化](../references/nanobot/nanobot/session/recovery.py#L323) · [WebUI 协调器](../references/nanobot/nanobot/webui/recovery.py) · [SDK 会话](../references/nanobot/nanobot/sdk/clients.py#L20)

## 2. 技术可行性与首版范围

持久提交、异步执行、多个 Worker 竞争领取、断线回放、取消、超时和中断检测可通过现有 MySQL 事务、ARQ 与 Runtime Adapter 交付。运行中断后的执行延续取决于 checkpoint 完整性、运行隔离、外部效果证据和 SDK 契约。首版复用原生会话及检查点保存行为，验证有限的安全重启路径。原生上下文续跑单独设置验证门槛。

```mermaid
flowchart LR
    UI[Vue 任务中心] --> API[FastAPI 任务 API]
    API --> DB[(MySQL Task / Run / Event / Outbox)]
    DB --> Relay[投递与过期扫描进程]
    Relay --> Q[(Redis / ARQ)]
    Q --> W[Agent Worker]
    W --> DB
    W --> H[现有 Harness 与 Runtime Adapter]
    H --> N[nanobot RunStream]
    N --> S[(每次 Run 私有会话及工作区)]
    H --> L[现有 Langfuse 导出]
    DB --> SSE[回放及实时 SSE]
    SSE --> UI
```

- 用默认关闭的 `DURABLE_TASKS_ENABLED` 启用独立任务入口。旧 Workbench 与聊天 API 保留。首版每个新 Task 分配自己的 `ChatSession`，`sessions.execution_mode` 默认 `chat`，任务会话为 `durable`。任务可显示在任务中心并读取其消息。现有聊天发送和物理删除拒绝 durable 会话，终结后的归档由统一状态检查控制。旧消息、旧 `run_id` 和原生私有历史无需回填。未来同一 durable 会话串行提交多个 Task 需要另行验证历史基线与工作区发布。 [现有会话控制](../backend/app/api/platform.py#L313)
- 每个 Worker 一次领取一条执行并复用现有串行配置。每个 Run 使用 `tenant/user/agent/task/run` 作用域派生的独立工作区和 SQLite 目录，保留 SDK 原生会话键与权限。首次 Worker 部署可用单机持久卷验证。不同宿主机可以独立竞争 MySQL 领取。新 Run 领取后仅使用可信输入和已验证的只读历史基线。旧进程继续清理时，Runtime 的可写路径仍绑定旧 Run。工具准入继续约束工作区访问，共用宿主机的目录隔离依赖受信任 Worker 与文件权限。未来需要转移原生状态时，用已封存且经校验的制品或经过验证的 SQLite 快照，连同受控工作区引用一起管理。
- ARQ 是唤醒通道。其文档明确说明 job 可多次调用，默认 pickle 与默认重试配置需要主动覆盖。项目上游处于维护模式。Task 3.3 在 Python 3.13 上验证并锁定 ARQ、redis-py 和测试 Redis 版本，把队列依赖限制在一个模块。MySQL 批量调度可在实际 8.0 实例上使用 `FOR UPDATE SKIP LOCKED`，业务状态以条件更新和租户约束裁决。 [ARQ 官方文档](https://arq-docs.helpmanual.io/) · [ARQ 仓库](https://github.com/python-arq/arq) · [MySQL 锁定读](https://dev.mysql.com/doc/refman/8.0/en/innodb-locking-reads.html)

## 3. 数据库与状态机设计

| 表 | 字段与约束 |
| --- | --- |
| `tasks` | `id, tenant_id, user_id, agent_id, model_config_id, session_id, status, reason, current_generation, next_event_seq, deadline_at, max_runs, created_at, finished_at`。保存加密输入和版本化执行配置引用，以及提交幂等键和请求 HMAC。唯一 `(tenant_id,user_id,idempotency_key)` 与 `(tenant_id,session_id)`。分页索引 `(tenant_id,user_id,created_at,id)`。 |
| `task_runs` | `id, tenant_id, task_id, generation, retry_of_run_id, status, reason, worker_id, lease_expires_at, heartbeat_at, started_at, run_deadline_at, finished_at, external_start_possible, trace_id`，以及校验后的用量。`(tenant_id,task_id,generation)` 和 `(tenant_id,task_id,retry_of_run_id)` 唯一，后一项允许首个 Run 的 `NULL`。过期扫描索引 `(status,lease_expires_at,id)` 及截止索引。 |
| `task_events` | `(tenant_id,task_id,seq)` 主键，`run_id, event_type, schema_version, payload, created_at`。`seq` 为每 Task 单调递增的无符号整数，跨 Run 统一。通过锁定 Task 行分配序号并提交，终态与事件同事务。 |
| `task_checkpoints` | `tenant_id,task_id,run_id,generation,ordinal,kind,schema_version,event_seq,created_at`，含运行标识、配置摘要和版本，以及可选加密制品引用与摘要。每 Run 顺序号唯一。首版写 `input_ready`、`external_start_possible`、工具凭据边界和 `result_committed`。原生 checkpoint 可作为私有证据引用。读取、大小限制和清理受控。 |
| `task_outbox` | 每 `(tenant_id,task_id,generation)` 一行，含 `dispatch_seq, status, available_at, claim_token, claim_expires_at, enqueued_at, attempt_count, last_error_code`。索引 `(status,available_at,id)`。领取 Task、取消排队或超时关闭其投递记录。 |
| `tool_executions` | `tenant_id,task_id,run_id,generation,invocation_id,capability_id,capability_revision,operation_key,arguments_hmac,state,started_at,finished_at`，可选 `external_receipt_ref` 和经审查的最小结果引用。单次调用去重键 `(tenant_id,run_id,invocation_id)`。已支持稳定业务操作键的工具用可空的 `operation_claim_key` 建立 `(tenant_id,task_id,capability_id,operation_claim_key)` 唯一约束。首次调用持有操作认领，后续调用凭据引用首条凭据，沿用下游幂等键并保留自己的尝试记录。 |

用复合外键固定租户、Task、Run 与其代次的归属，保留身份证明、会话和 Agent/模型引用完整性。先插入 Task 再插 Run，Task 以 `current_generation` 指向当前 Run，所有转换在短事务中更新两者。时间列沿用 UTC 微秒精度，租约与业务截止以 MySQL 时钟判定。现有 `messages` 每个 Task 一对消息，重试继续同一对消息。可沿用第一代 Run ID 作为该对消息的固定聊天关联，Run 历史从任务表读取。提交时用户消息 `completed`、助手占位 `streaming`，正常终态事务才投影最终脱敏内容、消息状态及用量。`needs_review` 对应历史助手展示为 `failed` 和兼容错误码，允许经授权重试再回到 `streaming`。任务专用原因保存在 Task/Run，旧消息接口继续使用现有错误白名单。

| 当前 Task / Run | 条件 | 后续 Task / Run |
| --- | --- | --- |
| 无记录 | 提交事务通过鉴权、幂等和配置校验 | `queued / queued`，建立 `task.submitted` 和 outbox |
| `queued / queued` | 当前代次匹配，DB 时间未过截止，Worker 成功领取 | `running / running`，记录 owner、租约和运行截止 |
| `queued / queued` | 取消先提交，或已超过排队/总截止 | `cancelled / cancelled` 或 `timed_out / timed_out` |
| `running / running` | 完成事实、清理及归属确认，且无优先停止意图或未决工具效果 | `succeeded / succeeded`，原子提交消息、最终事件和 `result_committed` |
| `running / running` | 明确失败且无重试资格，或明确失败经分类具备安全手动重试资格 | `failed / failed` 或 `needs_review / failed` |
| `running / running` | 用户取消或到达运行/总截止 | `cancelling / cancelling`，冻结最先成立的停止原因 |
| `cancelling / cancelling` | 已确认本地退出并结算工具效果 | `cancelled / cancelled` 或 `timed_out / timed_out` |
| `running` 或 `cancelling` | 租约过期、拒绝清理、工具效果未决或关键边界缺失 | `needs_review / interrupted`。仅在未越过外部调用边界、原状态在运行且剩余预算允许时，系统可以同事务切换到新代次 `queued / queued` |
| `needs_review / terminal` | 拥有者重试且证据符合策略。或显式结束待核对任务 | 重试创建新代次 `queued / queued`，原 Run 保留。结束时按已有停止意图映射 `cancelled/timed_out/failed`，保留未决副作用标记 |

`succeeded/failed/cancelled/timed_out` 为 Task 终态。Run 终态保留为历史，每次重试都生成新 Run。动作校验当前代次和目标 Run，重复重试请求返回已创建的后继，过期动作返回 `409`。待核对任务超过截止后保留证据和核对状态，重试变为不可用。完成与取消竞争在同一 Task 行线性化，完成事务若先提交则返回已有终态。取消先提交时晚到的完成无法改写。总截止随 Task 维持，单 Run 截止受总截止限制，心跳只延长租约。人工接手展示 `can_retry` 和固定原因码，前端以服务端判定为准。

## 4. 投递、并发、事件与恢复风险

### 投递与执行所有权

1. `POST /api/v1/tasks` 事务内提交 Task、第一代 Run、事件、会话消息和 outbox，成功后返回 `202`、`task_id` 和查询地址。按提交者域匹配幂等键，相同键和请求 HMAC 返回原 Task，参数冲突返回 `409`。Redis 停机期间已接受 Task 留在 MySQL 等待投递，超过截止按排队超时处理。
2. Relay 用短事务租约取一批 outbox，释放事务后 enqueue。队列参数只含版本和受限标识，使用严格 JSON 序列化、专用队列名与配置。传输 ID 按 outbox ID 与 `dispatch_seq` 派生。同一次投递结果不明时沿用 ID。收到 ARQ 回应后只更新观测字段，记录 enqueue 结果及下一次核查时间。仍为 `queued` 的已过核查时间记录递增投递序号并按退避重发，直到成功领取或截止。因此进程在 enqueue 与本地记录之间宕机、队列 TTL 到期、Redis 清空、残留去重键均有恢复路径。不同传输 ID 的同代次消息都可来竞争。其中最多一个赢得 MySQL 领取。 [ARQ enqueue 语义](https://arq-docs.helpmanual.io/#arq.connections.ArqRedis.enqueue_job)
3. Worker 按约定顺序锁定 Task 再 Run，核对当前代次、排队状态和 DB 截止。在短事务更新 owner、时间、事件和 outbox 核销，提交后才装配 runtime。每次续租、进度批次、凭据或 checkpoint 写入及完成都核对 `(task_id, generation, worker_id, status, lease_expires_at)`。过期租约不能被续活。读取长连接的各个批次也使用新事务，避免 MySQL 一致性读快照停在首次订阅。所有读写用短事务与独立会话，外部 I/O 不占行锁。死锁只重试完整的短数据库事务。出现提交应答不明先按业务键读回。扫描器同样按条件更新，允许多个副本运行。
4. 心跳在消费 SDK 事件之外运行，定时轮询取消意图并续租。初始验证参数可取 10 秒心跳、45 秒租约、5 秒控制轮询、5 秒过期扫描，最终按测试调整。无法确认有效租约即停止新模型/工具准入，并关闭流、执行有界清理。后续扫描只接管已过期的执行。租约约束数据库写入及新调用准入。已通过准入后发生进程停顿，或已经发出的外部请求，都可能跨过租约截止。在这种窗口留存凭据并按未知效果处理。ARQ 的 job timeout 设在业务截止和清理窗口之外作为保护，业务重试由 MySQL 决策。部署先排空旧同步执行，再允许新 Worker 运行。API 启动恢复的批量回写必须限定旧聊天，否则会误标活跃任务。熔断、容量、队列等待、最老 outbox 和过期租约数量进入健康与监控。

### SSE 与查询契约

`GET /api/v1/tasks` 支持个人范围内的状态过滤、稳定游标分页。`GET /api/v1/tasks/{id}` 返回当前任务、各代 Run 摘要、当前可用动作和 `last_event_seq`。`POST /api/v1/tasks/{id}/cancel` 、`/retry` 与 `/close` 接收预期代次和目标 Run，查询、事件和动作都重新验证当前租户及所有权，跨租户查询一致返回 `404`。有写权限的拥有者才可提交或采取动作。异步 Worker 领取时再次校验成员、资源开关、模型凭据版本和能力版本。排队期间的权限撤销、Agent/模型停用或版本不兼容应以固定原因关闭或待核对。模板只存配置名，任务记录仅持有受控引用，Worker 在可信进程中解密凭据。任务输入完整文本独立加密并以租户、拥有者、任务和用途绑定，消息保留脱敏投影。运行和回放边界过滤模型及 MCP 密钥、工具参数和结果、内部推理与原生路径。

`GET /api/v1/tasks/{id}/events` 按 MySQL 中 `seq > cursor` 回放，再用短轮询追尾，发送 `id: <seq>`、`event:`、`data:` 及无 ID 的心跳。浏览器继续使用带 Bearer 的 Fetch，并在重连时提供 `Last-Event-ID`。首次只需显示当前快照时从详情游标继续，完整时间线从零回放。详情投影与游标由同一数据库快照读取，前端以 `task_id/seq` 去重。无并发窗口的实现让历史与实时阶段共享同一个数据库游标。需先校验游标范围和权限。若启用事件保留并过期，在响应头前返回 `410` 和最小可用序号，客户端重取详情后继续。SSE 遇到 Task 终态并发送到最新游标即结束，`needs_review` 下继续允许浏览或重新连接。初版短轮询足够，后续 Redis 通知仅能缩短等待。客户端关闭或重连只释放读流。取消是独立 POST，重连只重放 GET。长连接到达令牌有效期或连接时长上限时关闭，由客户端重新鉴权后继续。写入前合并文本增量并约束事件字节量，最终文本取已脱敏的 Runtime 结果。进度缓冲丢失可记录 `dropped_events`，生命周期和工具凭据在权威写入点独立提交，严禁用这类非完整进度观察补做效果判定。

### Checkpoint、工具凭据与安全重试

| 中断证据 | 处理 |
| --- | --- |
| Worker 未领取或队列消息丢失 | 同代次重投，领取 CAS 保证去重。 |
| 已领取且 `external_start_possible=false`，并且没有可能已发出的凭据 | 仅在当前未取消、未到截止且额度允许时自动生成新 Run。标记必须在启动 SDK 或任何业务外部调用前提交，后续无法从 `true` 改回。 |
| MySQL `result_committed` 存在 | 直接读取已提交结果和终态，重复消息只确认已有状态。原生 SQLite 已提交但 MySQL 终态未提交时仍按中断处理，避免把原生最后一条消息或 `final_response` 误认成 AgentCore 成功。 |
| 已越过外部调用边界，但能力被独立审计为只读，或者所有有副作用的操作均有可对账的受控业务去重契约 | 若配置、凭据、保留期限、证据和预算检查通过，允许显式发起新 Run，使用验证过的输入基线。只读重跑仍可能重复模型费用和得到新数据。首版自动范围仅限调用前中断。 |
| 有未知或非幂等外部效果、checkpoint 缺失/损坏、workspace 丢失、模型或能力版本不兼容 | 落为 `needs_review` 并展示原因。若涉及未决外部操作，重试保持关闭，直到可信对账取得明确效果证据或已验证的下游幂等契约。人工作业可以结束任务并保留未决标记。 |

工具凭据在既有治理拦截器内写入，保留原工具、预算、Loop、Hook 与观测逻辑。通过已有准入后，执行前以当前代次原子插入 `started` 凭据。提交失败即停止，提交成功后才调用工具。调用完成后按契约写 `succeeded`、`failed_known_no_effect` 或 `unknown`。客户端超时、取消、进程失联、一般异常以及工具已返回但 MySQL 写失败都可能留下 `started`。扫描归类为 `unknown`，且阻断不安全后继。即使 Adapter 返回 `run.completed`，只要存在这种状态就不得发布 Task 成功。只有经审计的工具可取得稳定业务 `operation_key`，并在外部请求传给实际支持它的下游。重复操作先查询凭据或按契约对账。模型 `call_id` 仅可关联当前尝试，参数 HMAC 只用于匹配和审计，同参两次可以是两次不同操作。通用结果正文保持私有且有界。

Durable 首版只开放有独立证据的受管只读能力（例如仓库知识样例，按实现和 fixture 审查）。第三方 MCP `readOnlyHint`、`idempotentHint` 和原生 `replay_safe` 的含义各自有限。当前 native MCP 在 reconnect 分支也可能按这些注解再次发送。凡无法确认其效果和内部重试的工具，包括 `MessageTool`，durable 模式默认拒绝，旧聊天仍使用现有治理策略。后续有副作用的工具先通过下游幂等键、查询证据、有效期和未知结果故障测试。取消只结束本地运行，界面需单独显示未决外部效果。 [现有治理](../backend/app/harness/governance.py#L267) · [原生 MCP 重连](../references/nanobot/nanobot/agent/tools/mcp.py#L587)

Task 3.6 验证原生会话持久化回调用于记录身份与进度。阶段内保留原生 checkpoint 生产和物化能力，平台 checkpoint 仅记录恢复决策所需的身份、时间、代次和已确认的边界。若未来启用原生续跑，验证须覆盖固定版公开接口或有回归测试的最小兼容扩展，以及受控工具依赖、已完成调用状态、旧 SQLite 写入隔离、模型版本一致性和不会重复插入用户输入。证据缺失时维持安全重启或 `needs_review`，避免重新提交相同 prompt 被当成续跑。重试限制在 Task 的总截止、有限代次和有限总预算内。初版可通过 `max_runs × 每代上限` 预先限定任务总暴露。调用前中断若占用代次也计入上限，越过调用边界而用量未知的 Run 以整代上限计入。

### Langfuse 与故障定位

复用现有 `Observability`、脱敏 exporter 和工具观察器。每个 Run 保持现有根 Trace 结构，传递同一 `task_id` 和持久化 `run_id`、`generation`、`agent_id`，用共同的 Task 元数据关联多个 Run。工具凭据 ID 只做安全关联，实际执行 Span 保持一次，缓存或对账产生单独生命周期事件。Task 详情经授权提供可用的 trace 标识。以数据库事件查询业务结论。若 Runtime 已完成而最终事务失败，观测应能区分 Runtime 结果与 MySQL 已提交状态。Worker 异常退出可能缺失 Span，导出故障保持对执行结果透明。 [现有根 Trace 与工具 Span](../backend/app/observability/service.py#L132)

## 5. 预计新增或修改的文件

| 阶段 | 交付及预计新增文件 | 预计复用或修改 |
| --- | --- | --- |
| 3.2 · 数据契约 | `backend/alembic/versions/0006_durable_tasks.py`、`backend/app/db/task_schema.py`、`backend/app/tasks/state.py`、`backend/app/tasks/repository.py`、`backend/tests/test_task_state.py`、`backend/tests/test_task_schema_mysql.py` | `backend/app/db/schema.py`、`backend/alembic/env.py`、`backend/app/db/async_engine.py`、`backend/tests/test_database_schema.py`、`docs/database.md`。将新模型注册到当前 Alembic metadata，继续用冻结的 `initial_schema.py` 及初始 SQL 作为历史基线。验证既存 `0005→0006` 与空库迁移。 |
| 3.3 · 提交、投递与 Worker | `backend/app/api/tasks.py`、`backend/app/tasks/service.py`、`backend/app/tasks/dispatch.py`、`backend/app/tasks/worker.py`、`backend/tests/test_task_submission_mysql.py`、`backend/tests/test_task_delivery_integration.py` | `backend/app/main.py`、`backend/app/settings.py`、`backend/app/services/credentials.py`、`backend/app/services/chat.py`、`backend/app/api/platform.py`、`backend/requirements.txt`、`backend/requirements-local.lock`、`.env.example`、`scripts/dev.py`、`docs/development.md`。拆出 Worker 可复用的本地资源初始化和受限凭据解析，保留已有鉴权。 |
| 3.4 · 事件及重连 | `backend/app/tasks/events.py`、`backend/tests/test_task_events.py` | `backend/app/api/tasks.py`、`backend/app/api/streaming.py`（复用安全编码、心跳和清理组件）、`docs/streaming.md`。 |
| 3.5 · 取消、截止、租约 | `backend/app/tasks/supervision.py`、`backend/tests/test_task_lifecycle_integration.py` | `backend/app/tasks/worker.py`、`backend/app/tasks/dispatch.py`、`backend/app/runtime/configured.py`、`backend/app/runtime/adapters/nanobot.py`。已持有的 RunStream 由运行拥有者关闭，读流继续独立。 |
| 3.6 · Checkpoint 和安全恢复 | `backend/app/tasks/recovery.py`、`backend/tests/test_task_recovery.py` | `backend/app/runtime/storage.py`、`backend/app/runtime/types.py`、`backend/app/runtime/configured.py`、`backend/app/tasks/repository.py`。以 Run 工作区隔离和原生固定版验证为发布门槛。 |
| 3.7 · 工具凭据与安全重试 | `backend/app/tasks/tool_executions.py`、`backend/tests/test_task_tool_executions.py` | `backend/app/harness/governance.py`、`backend/app/tasks/recovery.py`、`backend/app/runtime/configured.py`。复用真实 Tool 的受控执行路径。 |
| 3.8 · 任务中心与可观测 | `frontend/src/api/tasks.ts`、`frontend/src/stores/tasks.ts`、`frontend/src/views/TasksView.vue`、`frontend/src/views/TaskDetailView.vue`、`frontend/tests/unit/tasks.test.ts`、`frontend/tests/task-browser.mjs` | `frontend/src/router/index.ts`、`frontend/src/layouts/AppLayout.vue`、`frontend/src/types/index.ts`、`backend/app/observability/service.py`、`backend/tests/test_harness_observability.py`、`docs/observability.md`。组件复用 `ToolTimeline`、`HarnessPanel` 的展示能力，区分任务、尝试和副作用状态。 |
| 3.9 · 演练及验收 | `scripts/task_runtime_faults.py`、`docs/phase3-acceptance.md` | `docs/development.md` 与 README 入口。归档故障场景、命令、结果和回滚手册。 |

## 6. 分阶段实施计划

1. **3.2 冻结数据与状态契约。** 先通过两条迁移路径、状态转换和租户约束测试，再开始连接 Worker。
2. **3.3–3.5 打通后台执行与控制。** 先验证只运行模型的最小链路，再完成事件回放、取消和失联检测。工具执行凭据上线前，durable 测试和试运行保持工具拒绝，旧聊天继续按现有治理运行。
3. **3.6–3.7 明确恢复与外部效果。** 先验证可重试窗口及私有工作区，再启用通过效果验收的只读能力和有限重试。原生上下文续跑按 SDK 验证结果决定开放范围。
4. **3.8–3.9 完成任务中心和发布门槛。** 用真实浏览器、MySQL、Redis、多进程与 OTLP 演练全链路。各阶段独立提交并记录测试和验收。关闭新任务提交开关后仍可排空运行和查看已存任务。回滚应用前先处置库存任务并保留审计数据，API 与 Worker 对齐迁移版本和队列协议。Phase 4 权限审批及 Phase 5 DAG 另行实施。

## 7. 自动化测试与验收标准

| 关口 | 层级和故障注入 | 通过标准 |
| --- | --- | --- |
| 3.2 数据与状态 | 表驱动覆盖允许和禁止动作。真实 MySQL 迁移空库和带历史数据的 `0005`，验证外键、唯一约束、CHECK、UTC 和序列分配。失败事务回滚 | 旧消息、角色、模型凭据和历史快照不受影响。跨租户引用和非法状态被拒绝。状态、Run 和事件要么一起提交，要么不出现。 |
| 3.3 投递 | 真 Redis + MySQL，两 Worker 同代次争抢。提交回包丢失。Redis 不可用、清空测试实例、消息过期、Relay 在 enqueue 前后 `SIGKILL`。模拟死锁和提交 ACK 丢失 | 相同提交只产生一个 Task。相同代次最多一次进入业务执行。已提交排队任务在恢复后可投递或超时终结。旧代次和重复 job 不会改变已提交结果。 |
| 3.4 SSE | 真实 HTTP 与浏览器断线，在文本拆包、重连、缓冲落差、事件提交边界两侧注入中断。非法游标、越权、过期、终态后的重连 | 已提交事件按 seq 顺序回放，刷新不触发新运行。重连后最终文本和历史一致。断线不取消 Worker。凭据、参数、推理和原始异常不进入公开事件。 |
| 3.5 生命周期 | 排队取消、慢模型/慢工具取消、同时完成与取消、排队超时、运行超时、SIGTERM/SIGKILL、心跳停顿、MySQL 断开、任务清理卡住 | 只有一个有效归属，终态不被覆盖。过期 owner 写入零行，新调用准入被拒绝，已准入但结果未知的调用有凭据。过期发现目标为一个租约窗口加一个扫描间隔及数据库恢复时间。卡住的 Worker 的输出仍写入自身 Run 的工作区。 |
| 3.6 Checkpoint | 固定版真实 SDK，注入调用前中断、SQLite checkpoint 写后崩溃、原生提交后 MySQL 写前崩溃、文件丢失、损坏与配置变更 | 调用前崩溃可用新代次有限恢复。原生与平台状态可解释。不合法恢复进入 `needs_review`。旧 Run 不会污染工作区或重写平台终态。 |
| 3.7 工具效果 | 受控 fake 远端有独立效果计数与幂等账。在开始凭据前、提交后调用前、工具生效后响应前、工具返回后结果提交前崩溃。注入原生 MCP 重连 | DB 拒绝准入时调用次数为零。未知副作用阻断全量重跑。有契约的同一操作键经远端验证不会重复生效。同参数的独立操作仍被区分。保留所有尝试和凭据。 |
| 3.8 UI 与 Langfuse | Vitest、Playwright、真实 SDK + 本机 OTLP。模拟 token 过期、重新登录、无权限操作、Export 故障以及 Runtime 成功/MySQL 失败 | 导航、刷新、回放、取消、重试及 `needs_review` 状态可用。Task 可关联各 Run、Agent、Generation 和工具 Span，真实执行的 Span 不重复。canary 无泄漏，导出失败不阻断任务。 |
| 3.9 回归及验收 | 随机隔离 MySQL 库、专用 Redis 与 Worker 进程执行完整测试，叠加 Phase 1/1.5/2 回归、前端构建和三上游指纹 | 发布范围内的集成场景全部通过且零跳过，旧入口的请求、取消、RBAC、预算与隐私契约通过。操作手册记录队列重建、故障计数和排空恢复。 |

## 8. Task 3.1 审查复验

复验使用现有测试，不引入功能改动。Phase 3 新增能力按上表逐阶段实现与验收。

```sh
.venv/bin/python scripts/verify_upstreams.py
.venv/bin/python -m alembic -c backend/alembic.ini heads
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q --tb=short
.venv/bin/python -m pytest -q -o addopts='' -o asyncio_default_fixture_loop_scope=function \
  references/nanobot/tests/session/test_recovery.py \
  references/nanobot/tests/session/test_turn_continuation.py \
  references/nanobot/tests/session/test_sqlite_storage.py \
  references/nanobot/tests/agent/test_loop_recovery.py
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
```

| 检查 | 实测结果 |
| --- | --- |
| 三上游指纹与 Alembic 头 | 三树匹配，唯一迁移头 `0005_loop_stop_reason`。 |
| 后端全量回归 | 772 项通过，0 跳过，59.82 秒。启用本机 MySQL 和浏览器开关，包含现有真实 HTTP/SSE 与本机 OTLP。默认沙箱首次运行因限制本机端口而报错，放行本机测试后完整通过。 |
| 固定版 nanobot 恢复专项 | 104 项通过，含 SQLite、恢复、原生 continuation 与 Agent Loop 恢复。 |
| Vue 和 SSE 客户端 | 30 项 Node、45 项 Vitest 通过。生产构建、类型检查和 Prettier 通过。 |
