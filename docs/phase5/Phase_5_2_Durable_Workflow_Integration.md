# Phase 5.2 持久工作流集成与验收

审查日期 2026-11-30，开发基准 9d6e3b6。**Phase 5.2 通过 AgentCore 既有回归范围及新增专项验收。** 源码迁移头从 0008_task_review 升至 0009_task_workflow。新增两版受控线性流程用于验收步骤、预算与隔离。 [Phase 5.1 接入契约](Phase_5_1_Workflow_Execution_Contract.md) · [Phase 4.5 基线](../phase4/Phase_4_5_Final_Acceptance.md) · [架构路线图](../architecture/AgentCore_Redesign_Roadmap.md)

## 架构与身份

| 边界 | 实现 |
| --- | --- |
| 执行入口 | 普通 Agent Task 继续走既有 Runtime 流式消费。Workflow Task 由同一 Worker 领取 Task Run，构造持久边界调用 Phase 5.1 的 WorkflowRunner，使用原任务结果投影。RunSupervisor、Outbox、Redis/ARQ 队列寻址及 TaskRepository 状态决策沿用现有实现。 [Worker](../../backend/app/tasks/worker.py) · [Runner 接入](../../backend/app/workflows/durable.py) |
| 任务身份 | Task、TaskRun 和 Workflow Step 都使用租户、任务和代次边界。TaskWorkflow 元数据存在表示 Workflow Task。每个步骤有独立 Step Execution ID，Agent Step 另有 Runtime Execution ID 和原生 Session ID。Task Run 仍是租约、事件序号和对外 API 的地址。 [持久边界](../../backend/app/workflows/persistence.py) · [数据模型](../../backend/app/db/task_workflow.py) |
| 资源与授权 | 提交、领取时复用原任务授权和配置指纹，步骤开始、提交和最终成功时验证当前写身份、Agent 与模型归属及启用状态、任务状态、执行代次、Worker、租约和截止时间。Agent Step 保持强制治理和已审计的只读知识能力，确定性步骤只收到可信作用域和经验证的数据。 [任务服务](../../backend/app/tasks/service.py) · [外部准入](../../backend/app/tasks/repository.py) · [步骤事务](../../backend/app/workflows/persistence.py) |
| 兼容 | 旧任务继续读取配置 v1/v2。Outbox 信封仍为 version、tenant_id、task_id、generation。旧 Agent Task 的安全重试沿用原证据规则，Workflow Task 的仓储重试被明确拒绝，最多一运行代次。 [投递](../../backend/app/tasks/dispatch.py) · [恢复入口](../../backend/app/tasks/recovery.py) |

## 提交与持久化协议

启用 DURABLE_TASKS_ENABLED 和 TASK_WORKFLOWS_ENABLED 后，POST /api/v1/tasks 使用现有 Idempotency-Key 请求头受理工作流。普通提交继续使用 agent_id 和 message。任务列表在功能启用时公布服务器注册的精确工作流版本，任务中心提交表单使用该列表。

```json
{
  "kind": "workflow",
  "agent_id": "00000000-0000-4000-8000-000000000001",
  "workflow": {"workflow_id": "prepare-analyze-validate", "version": 2},
  "input": {"topic": "需要分析的主题"}
}
```

版本 1 串行执行 prepare → analyze → validate。版本 2 在 analyze 后插入 prepare-review 和 review，最终使用第二个 Agent Step 的回答做结构校验及投影。两版是固定流程，业务执行器修订通过服务端目录显式管理。工作流输入大小限制为 4,000 字符。注册信息、规范化输入 HMAC 和配置指纹在提交与领取时核对。提交幂等作用域仍为租户、所有者和请求键，并绑定任务类型、Agent、工作流版本及输入。 [API](../../backend/app/api/tasks.py) · [目录与修订](../../backend/app/workflows/catalog.py) · [任务提交](../../backend/app/tasks/service.py)

### 数据表与迁移

| 表 | 持久事实 |
| --- | --- |
| task_workflows | 任务类型伴随记录。保存工作流 ID、版本、定义摘要、执行器修订、输入 HMAC、冻结的模型尝试/工具调用/Token 上限及任务累计消耗。绝对截止使用 Task.deadline_at，配置指纹和授权输入密文保存在原 Task。 |
| task_workflow_steps | 为本次 Task Run 预建有序步骤。通过租户、任务、Run、代次和步骤标识标记唯一的执行边界。保存状态、确认时间、执行器修订、可选 Runtime ID/Trace ID 及加密输出。 |
| task_workflow_reservations | 按操作 UUID 保存模型及工具预留，每条记录绑定步骤执行。每次调用预留一次，状态为 reserved、settled 或 unknown。工具预留 UUID 与现有 ToolExecution 回执相同。 |

迁移添加三张 InnoDB 表，原 Task、TaskRun、TaskEvent、Outbox、ToolExecution 和核对记录继续作为主事实。升级读取已有 0008 数据无需回填。空表版本可降回 0008，存在工作流数据时阻止降级。验收使用独立 MySQL 测试库。 [迁移](../../backend/alembic/versions/0009_task_workflow.py) · [迁移测试](../../backend/tests/test_task_schema_mysql.py)

### 步骤事务与输出

1. 提交事务同时写原 Task/Run/Outbox/Message、工作流元数据、待执行步骤和类型事件。
2. 开始事务使用 Task → Run 围栏，复核身份和资源、步骤状态及已提交前序，提交 running 和 task.step_started 后释放数据库锁。
3. Runner 在事务外执行并校验输出。规范 JSON 明文限制 32 KiB，使用原凭据 Vault 的 AES-GCM，附加认证数据绑定租户、所有者、任务和步骤。成功事务重新核验身份、租约、代次、截止和预算结算，原子写密文、succeeded 及 task.step_succeeded。只有获得事务提交确认后才进入后继步骤。
4. 已运行步骤的失败或中断与既有任务终止决策同事务记录。尚未开始的步骤保留 pending。取消或旧代次胜出时，后续步骤结果无法提交。数据库提交结果不确定时，Worker 停止推进，由现有租约清理与核对路径处置。
5. 步骤详情、SSE 与 Trace 传输经控制的状态、标识和数字。中间密文留在数据库，任务所有者从原业务消息读取经过现有脱敏的最终答复。工作流提交消息只保存流程名称作为可见标题，原输入走加密存储。步骤密文随任务记录保留，运行目录纳入现有只读生命周期检查。 [加密](../../backend/app/services/credentials.py) · [事务边界](../../backend/app/workflows/persistence.py) · [运行目录检查](../../backend/app/tasks/inspection.py)

## 任务级预算与故障语义

- **模型调用。** 保留本地 BudgetLedger。现有 provider 尝试拦截器使用 SDK 输入估算，在实际请求前锁定 Task、Run 和步骤，检查冻结额度。成功事务扣减输入估算加可分配输出上限，并把受限的 max_tokens 传给 provider。同一运行所有 Agent Step 遵守同一 Task 余额。模型用量凭实际 provider 返回的可靠数值结算，不依赖 RunResult 汇总或 Trace。
- **工具调用。** 在现有 ToolLedger 的 started 事务内同时预留工具次数。只读工具执行后，账本回执与预算结算同事务。成功、已知无副作用及未知回执继续按原规则解释，已获准的工具次数保留。
- **幂等与不确定。** 已存在的预留 UUID 拒绝再次授权外部调用。重复的同值结算不会再扣款或追加预算事件，冲突结算关闭准入。未知用量保留全部预留额并停止推进。取消、进程退出和结算事务不确定时保留已扣额度，终态事务把未结算预留记为 unknown。实际报告超过预留时记录实际扣额并停止执行，后续调用得不到额度。
- **绝对时间。** Task.deadline_at 自提交冻结，TaskRun 保留更短的局部截止和租约。申请与提交事务重新读取 MySQL 时间。预算事务结束后才执行模型或工具请求；已发请求继续按现有清理和核对语义处理。 [任务预算账本](../../backend/app/workflows/budget.py) · [模型准入](../../backend/app/harness/governance.py) · [工具账本](../../backend/app/tasks/tool_executions.py)

## 多 Agent Step 隔离与可观测性

版本 2 使用 Task Run 内的两个独立 Step Execution；两次 Runtime 的原生会话 ID、运行目录和知识快照各自独立。ToolExecution 使用 Runtime ID 加原生 Call ID 派生调用键，测试已用同一个原生 Call ID 完成两条独立回执。Trace 的 run_id 指向 Runtime ID，并通过 task_id、task_generation、task_run_id 与 step_execution_id 连接到持久执行。一般注册表仍限制单 Agent Step；受控持久目录显式授权多步，并要求 Runner 收到任务预算回调、独立 Runtime/Session/Step 标识和提交钩子。

TaskEvent 与 Last-Event-ID 续读覆盖工作流提交、步骤开始/成功/失败/中断和模型预算更新。前端 TaskDetailView 从同一任务详情快照显示步骤和累计余额，可查看步骤的 Trace。 [Runtime 绑定](../../backend/app/workflows/durable.py) · [Trace 白名单](../../backend/app/observability/privacy.py) · [SSE](../../frontend/src/task-events.js) · [任务详情](../../frontend/src/views/TaskDetailView.vue)

## Phase 5.3 接口契约与本阶段限制

- Workflow Task 在 Phase 5.2 只有一个执行代次。租约失效、未知工具效果或不确定提交交由现有人工核对。关闭核对保留步骤、工具、预算与运行目录证据。
- Phase 5.3 应版本化定义步骤 Checkpoint，绑定工作流/执行器修订、输入摘要、源 Task Run、步骤序号及输出摘要。恢复时须验证提交事件、加密输出及当前读权限，再决定是否复用该步骤。已成功的前序只可从可验证证据重建；原生 Turn、未结算工具及未知预算凭据不能充当安全推进证明。
- 后继代次应使用同一 Task 预算与原绝对截止，归属当前获准 Task Run，并分配新的 Step/Runtime 身份。需要原子定义后继代次、旧结果引用、预算权威和重试权限。普通 Agent Task 的 Checkpoint 条件继续适用旧路径。
- SDK 的输入 Token 是本地估算，真实 tokenizer 与显式报告可能有偏差。系统在调用前约束输出并保守结算，无法取得可信用量时停止。已准入的网络请求可能完成。步骤密文与运行目录的主动清理由后续生命周期工作处理，当前工具范围为内置只读知识能力。
- 功能开关默认关闭。提交仅开放受控版本与结构化输入，工作台使用固定表单。已受理任务仍可在现有 Worker 中排空。数据库验收使用隔离数据库，本轮没有迁移业务库。

## 自动化验收

后端全量 **1,065 项通过**，零失败、错误和跳过，耗时 172.39 秒。9 条警告来自既有 ARQ 调用 Redis close() 的弃用提示。自动化验收包含普通 JSON/SSE 聊天、历史 Agent Task、真实 MySQL/Redis、实际 Chromium 与 OTLP 回环。首轮全量存在 6 项旧元数据和源码锚点断言失败，更新断言后相关专项 181 项及最终全量均通过。

M1 专项 15 项通过，M2 专项 72 项通过，M3 多步骤、迁移及故障专项 77 项通过，Chromium 与 OTLP 独立专项 2 项通过。各批次含复用测试，计数不相加。固定 nanobot 集成 417 项通过。前端协议 44 项、组件与 Store 60 项通过，类型检查、构建及格式检查通过。Harness 420 个样本、84 组全通过，逐例比较模型请求数、工具数、停止原因、回答等价、事件配对和资源释放均与 Phase 5.1 一致。上游快照、依赖一致性、迁移头、文档链接、Ruff 和 Git 差异检查通过。 [Harness 归档](../baselines/phase2.json)

| 验收范围 | 证据 |
| --- | --- |
| M1 提交与步骤边界 | 同一幂等键并发提交、错误版本、越权、双 Worker 重复领取、步骤事务回滚、SSE 续读、过期后禁止重试。 [M1 专项](../../backend/tests/test_durable_workflows.py) |
| M2 预算 | 模型实际接收预算输出上限、零余额无调用、预留和结算 SQL 故障、超额及未知用量、并发余额竞争、重复操作与幂等结算、预算与工具回执原子落库。 [M2 专项](../../backend/tests/test_workflow_budget.py) |
| M3 运行隔离 | 两步共用模型/工具/Token 上限、相同 Call ID 隔离、文件与快照隔离、实际 Redis 重复投递、取消和 SIGKILL 后保留扣款、旧代次拒绝、Chromium 提交与续读、真实 OTLP Trace 关联。 [隔离与故障](../../backend/tests/test_workflow_isolation.py) · [Chromium 与 OTLP](../../backend/tests/test_workflow_views.py) |

### 复跑命令

AgentCore 沿用 Phase 4.5 和 5.1 固定的 nanobot 执行影响面，这 417 项全部通过。额外从 nanobot 自身目录尝试收集独立上游套件时，收集 11,348 项后在文档打包测试遇到缺少 Hatchling。独立包装和渠道 CI 全矩阵没有计入通过结果。 [Phase 4.5 回归范围](../phase4/Phase_4_5_Final_Acceptance.md)

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" .venv/bin/python -m pytest -q -ra --tb=short
PYTHONPATH="$PWD/references/nanobot/tests" TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" \
  .venv/bin/python -m pytest -q -ra --tb=short -o asyncio_default_fixture_loop_scope=function \
  references/nanobot/tests/tools/{test_tool_registry,test_mcp_tool,test_mcp_probe,test_mcp_proxy,test_mcp_schema_integration}.py \
  references/nanobot/tests/agent/{test_runner_tool_execution,test_loop_session_policy,test_subagent,test_subagent_control,test_subagent_lifecycle,test_subagent_consolidator_contract,test_mcp_connection,test_mcp_reconnect_crash,test_mcp_transient_retry}.py
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-phase52-harness.json
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/python scripts/verify_upstreams.py --check-install
PIP_DISABLE_PIP_VERSION_CHECK=1 .venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/ruff check backend scripts
git diff --check
```

## 文件清单

### 新增（12）

- `backend/alembic/versions/0009_task_workflow.py`
- `backend/app/db/task_workflow.py`
- `backend/app/workflows/budget.py`
- `backend/app/workflows/catalog.py`
- `backend/app/workflows/durable.py`
- `backend/app/workflows/persistence.py`
- `backend/tests/test_durable_workflows.py`
- `backend/tests/test_workflow_budget.py`
- `backend/tests/test_workflow_isolation.py`
- `backend/tests/test_workflow_views.py`
- `docs/phase5/Phase_5_2_Durable_Workflow_Integration.md`
- `frontend/tests/workflow-browser.mjs`

### 修改（38）

- `.env.example`
- `backend/alembic/env.py`
- `backend/app/api/tasks.py`
- `backend/app/db/async_engine.py`
- `backend/app/harness/governance.py`
- `backend/app/observability/privacy.py`
- `backend/app/observability/service.py`
- `backend/app/runtime/configured.py`
- `backend/app/runtime/types.py`
- `backend/app/services/credentials.py`
- `backend/app/settings.py`
- `backend/app/tasks/inspection.py`
- `backend/app/tasks/repository.py`
- `backend/app/tasks/service.py`
- `backend/app/tasks/tool_executions.py`
- `backend/app/tasks/worker.py`
- `backend/app/workflows/definitions.py`
- `backend/app/workflows/execution.py`
- `backend/tests/test_database_schema.py`
- `backend/tests/test_env_example.py`
- `backend/tests/test_task_recovery.py`
- `backend/tests/test_task_schema_mysql.py`
- `backend/tests/test_workflows.py`
- `docs/architecture/AgentCore_Redesign_Roadmap.md`
- `docs/baselines/phase2.json`
- `docs/database.md`
- `docs/phase2-source-audit.md`
- `docs/phase4-task4.1.md`
- `docs/project-status.md`
- `docs/user-guide.md`
- `frontend/src/api/tasks.ts`
- `frontend/src/stores/tasks.ts`
- `frontend/src/task-events.d.ts`
- `frontend/src/task-events.js`
- `frontend/src/types/index.ts`
- `frontend/src/views/TaskDetailView.vue`
- `frontend/src/views/TasksView.vue`
- `frontend/tests/task-events.test.js`

### 删除（0）

无。
