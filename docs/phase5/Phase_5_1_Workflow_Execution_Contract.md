# Phase 5.1 工作流执行契约与验收

审查日期 2026-11-30，源码起点 `916365e`。**Phase 5.1 验收通过。** 本阶段交付服务端内部可调用的版本化顺序执行协议，使用受控的 Prepare → Analyze → Validate 工作流验收。 [项目现状](../project-status.md) · [Phase 4.5 基线](../phase4/Phase_4_5_Final_Acceptance.md)

## 现有接口与职责

| 接口 | 源码行为与工作流边界 |
| --- | --- |
| `AgentRuntime`、`RunRequest`、`RunResult`、`RunEvent` | `run(request)` 返回一个 `RunResult`，`stream(request)` 产出同一次执行的 `RunEvent`。请求由服务端绑定 Session、Run、Agent 和用户。持久分支额外绑定任务与代次、模型准入、工具账本及可选知识快照和原生 Turn 观测。Agent Step 调用 `run()`，工作流类型独立于原有聊天和任务事件协议。 [协议](../../backend/app/runtime/base.py) · [类型](../../backend/app/runtime/types.py) · [Runtime 组装](../../backend/app/runtime/configured.py) |
| `TaskExecutor`、`RunSupervisor`、`TaskRepository` | Agent Task 以自由文本启动一次受治理的 Runtime 执行。Worker 领取 `RunTarget(tenant_id, task_id, generation)`，提交 `external_start_possible`，装配准入回调和账本，通过 `stream()` 消费事件并投影任务结果。监督器负责租约、截止和取消，仓储持有任务状态、事件和事务围栏。未来 Workflow Task 在同一个 Worker 所持 Run 下推进具名步骤并投影业务结果。 [Worker](../../backend/app/tasks/worker.py) · [监督器](../../backend/app/tasks/supervision.py) · [任务仓储](../../backend/app/tasks/repository.py) |
| `BudgetLedger` | `ConfiguredNanobotRuntime` 每次调用创建 `RunController` 及进程内 Run 预算，按实际模型尝试和工具调用预留与结算。Token 限额按配置启用，估算或用量不可用时按当前规则拒绝模型请求。现有账本的生命周期决定 Phase 5.1 每个定义最多一个 Agent Step。 [控制器](../../backend/app/harness/controller.py) · [账本](../../backend/app/harness/budget.py) · [工具与模型准入](../../backend/app/harness/governance.py) |
| `TaskKnowledge`、`ToolLedger` | `execution_request()` 重新验证任务配置及能力指纹。知识快照只包含通过审核的内置只读 `search`、`get_document`，绑定租户、Agent、工具修订和目录内容。账本在调用前提交 `started`，按证据结算；未知效果继续阻止自动推进。 [任务输入与配置](../../backend/app/tasks/service.py) · [快照](../../backend/app/tasks/knowledge.py) · [工具回执](../../backend/app/tasks/tool_executions.py) |
| Checkpoint、`TaskRecovery` | `input_ready`、`external_start_possible`、`tool_boundary`、`result_committed` 继续作为原有恢复证据。现有重试校验源 Run、当前权限、事件序列和 Checkpoint，符合条件时另开代次。工作流步骤及其恢复边界需独立版本化。 [Checkpoint 与重试谓词](../../backend/app/tasks/repository.py) · [恢复与主动重试](../../backend/app/tasks/recovery.py) |

## 定义与执行协议

| 类型 | Phase 5.1 契约 |
| --- | --- |
| `WorkflowRef`、`WorkflowDefinition` | 精确选择 `workflow_id` 与正整数 `version`，`schema_version` 支持 1。Python 定义使用不可变元组，JSON 支持有序数组。严格类型、拒绝额外字段，未知版本拒绝解析。部署后改变步骤、数据合同或执行器语义应发布新版本。 |
| `StepDefinition` | 由唯一的 `step_id`、`kind`、`executor_id` 和 `depends_on` 组成。第一步无依赖，其余每步只依赖紧邻前驱。注册时重新验证定义和执行器匹配。 |
| `WorkflowRegistry` | 服务端初始化时提供定义和一份确定性执行器映射。Agent 绑定内置 `agent`，Deterministic 绑定显式注册的执行器标识。定义字段仅为元数据。 |
| `StepContext[I]`、`StepExecutor[I, O]` | Context 提供同一 `WorkflowScope(tenant_id, user_id, agent_id)`、步骤标识和严格验证的输入。Executor 声明输入和输出模型，以异步 `execute(context)` 返回 `StepResult[O]`。确定性步骤取得的数据是已授权输入及直接前驱输出。 |
| `StepPayload`、`StepResult[O]` | 输入与输出是服务端注册的 Pydantic 模型。每一步重新验证输出实例及结构，后继再验证上一步的序列化字段。最终按执行顺序返回以步骤 ID 为键的已验证结果。 |
| `WorkflowRunner.run(ref, data, execution)` | 调用方提供可信身份、事件循环单调时钟上的绝对截止和异步授权函数。每步执行前与接收输出前都须显式返回 `True`；授权函数按当前身份、资源和工作流或执行器能力作决定。越权、无效输入输出或步骤异常终止整次调用。触及截止抛出 `WorkflowDeadlineExceeded`，协程取消按 `CancelledError` 向外传播。 |

[版本和依赖约束](../../backend/app/workflows/definitions.py) · [注册、步骤与 Runner](../../backend/app/workflows/execution.py)

### Agent Step

调用方提供现有持久路径的 `RunRequest` 与 `ConfiguredNanobotRuntime`。先验证任务、代次、Session/Run、Agent 和所有者绑定，以及模型准入和工具执行回调。Agent Step 只替换 `message`，沿用原请求的 Runtime 配置、任务作用域、知识快照和回调。Runtime 继续执行原生命令拒绝、模型预算、工具授权、工具账本及资源清理。Agent Step 把匹配 Run/Session 且得到完整终止的非空内容作为 `AgentOutput`。截断或未结束的模型结果导致步骤失败。工具结果不确定时，持久账本保留事实，Runner 停止推进。 [Agent Step](../../backend/app/workflows/execution.py) · [实际 Adapter](../../backend/app/runtime/adapters/nanobot.py) · [集成用例](../../backend/tests/test_workflow_integration.py)

### Deterministic Step

注册项是受信服务端代码中的已审核异步数据转换。Context 只提供可信作用域、步骤标识和已验证数据，平台不注入凭据、Runtime、数据库连接、运行目录或工具回调。Python 进程内的受信注册代码由部署方审核，不能承担系统级沙箱职责。需要访问资源的后续业务能力应经既有资源归属与能力准入授权并提供受限接口。MySQL 集成用例复用 `require_current_writer()` 与 `resource()`，再校验执行器授权，覆盖成员降权、资源和能力拒绝。 [鉴权](../../backend/app/auth.py) · [资源作用域](../../backend/app/services/resources.py) · [身份与能力集成用例](../../backend/tests/test_workflow_integration.py)

### 失败、取消与示例

Runner 顺序等待每步，不重试。无效输入不调用该步骤，无效输出或异常不交给后继。完成前的再次授权阻止已撤销权限的结果被用于后续步骤；它与后续持久化事务间的竞态应由事务围栏处理。超时与取消依赖协程配合，已经发出的外部调用按既有 Runtime 和账本规则清理、结算或保留为不确定状态。样例将 `topic` 清理为 `AgentInput.message`，Analyze 返回 `AgentOutput.content`，Validate 返回 `answer` 和 `verified`。单元测试使用三个受控转换，集成测试替换 Analyze 为真实 Configured Runtime、受控模型与本地知识 MCP。这里的 `verified` 标记用于验证数据流，语义核验属于后续业务实现。 [样例与中断用例](../../backend/tests/test_workflows.py) · [真实 Runtime 组合](../../backend/tests/test_workflow_integration.py)

## Phase 5.2 接入契约

以下是下一阶段的约束和验收条件。

1. **绑定任务类型和版本。** 在现有任务提交事务中记录任务类型、精确工作流版本、受授权输入及其摘要、服务端配置与能力指纹。沿用输入加密、租户和所有者作用域及提交幂等规则。缺少类型的历史任务按 Agent Task 读取，保持原有配置 v1/v2 与队列信封兼容。
2. **共用一个 Worker 和一个任务 Run。** 在成功领取、重验配置和建立外部执行边界后选择执行路径。复用 `RunSupervisor`、Task/Run 事务围栏、`ToolLedger`、`TaskKnowledge` 和对外 SSE。当前持久运行目录按任务和 Run 区分，知识快照以独占创建写入。同一代次支持多个 Agent Step 时，需要步骤 Runtime 标识和存储隔离，并关联 Task Run、步骤和观测。持久入口必须装配授权函数，并在步骤开始和结果提交时核对授权、租约、代次、状态和截止。 [运行路径](../../backend/app/runtime/storage.py) · [快照物化](../../backend/app/tasks/knowledge.py)
3. **以步骤为单位提交状态。** 使用任务与 Run 代次及稳定步骤标识作为提交身份。步骤状态、经验证的数据引用及事件同事务提交，持有有效租约的代次才能推进。重复投递、取消和过期 Worker 必须通过现有任务围栏竞争，取消胜出后拒绝提交后续结果。限制输入和中间结果大小，沿用授权和脱敏规则。
4. **任务级预算覆盖全部步骤和代次。** 冻结一份绝对截止和累计模型尝试、工具调用、Token 限额。在现有治理的实际外部准入点事务预留，使用幂等身份结算已用、预留和未知用量。后续步骤继承剩余额度；重试只恢复已确认或保守扣减的余额。无法确认预留、结算或用量时拒绝继续。Runtime run 级预算继续作为局部上限，不能以汇总 `RunResult.usage` 代替调用前限额。预算持久化与并发、取消及故障验收通过后，才可移除多个 Agent Step 的注册限制。
5. **继承现有恢复与人工核对规则。** 保留 `started` 和 `unknown` 原始回执。取消、SQL 提交不确定、租约失效或原生 Turn 已经落盘时，靠现有证据和围栏判断。Agent Step 的通用异常或 Trace 不能证明外部效果。Phase 5.3 再定义步骤 Checkpoint、输入输出摘要及后续安全恢复；Phase 5.4 接入产物登记与按权限读取。

## 文件清单

| 变更 | 文件 |
| --- | --- |
| 新增 | [工作流包](../../backend/app/workflows/__init__.py)、[定义](../../backend/app/workflows/definitions.py)、[执行协议与 Runner](../../backend/app/workflows/execution.py)、[单元测试](../../backend/tests/test_workflows.py)、[集成测试](../../backend/tests/test_workflow_integration.py)、本报告 |
| 修改 | [项目现状](../project-status.md)、[架构路线图](../architecture/AgentCore_Redesign_Roadmap.md)、[Harness 实测基线](../baselines/phase2.json) |
| 删除 | 无 |

## 自动化验收

### Phase 5.1 专项

48 项单元测试与 4 项隔离 MySQL 集成测试通过。专项覆盖版本和定义拒绝、严格输入输出验证、取消与截止、身份与资源隔离、执行器授权以及只准一项 Agent Step。真实 Runtime、持久 Run 租约与 ToolLedger 联用，验证 Harness 可选优化关闭时，模型预算和工具授权仍在实际调用点生效。未知工具结果产生 `unknown` 回执，流程在 Analyze 停止。

```sh
AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q -ra --tb=short backend/tests/test_workflow{_integration,s}.py
```

### 历史功能回归

后端全量 **1,041 项通过**，失败、错误与跳过均为 0，耗时 158.20 秒。涵盖普通 JSON/SSE 聊天、持久 Agent Task、租约及恢复、工具账本、人工核对、数据生命周期、OTLP 与 Chromium。6 条警告均为现有 ARQ 调用 Redis `close()` 的弃用提示。

固定 nanobot 影响面回归 417 项通过。前端协议 42 项、组件单测 60 项通过，类型检查、生产构建及格式检查通过。重新测量的 Harness 420 个样本和 84 个分组全部通过。以场景、策略、入口和重复轮次匹配后，模型请求数、工具执行数、停止原因、回答等价性、事件配对及资源释放与上一版一致。已有基线检查对整个应用源码计算摘要，本轮归档实际复验结果。 [当前基线](../baselines/phase2.json) · [基线检查](../../backend/tests/test_phase2_acceptance.py)

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  .venv/bin/python -m pytest -q -ra --tb=short
PYTHONPATH="$PWD/references/nanobot/tests" TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" \
  .venv/bin/python -m pytest -q -ra --tb=short -o asyncio_default_fixture_loop_scope=function \
  references/nanobot/tests/tools/{test_tool_registry,test_mcp_tool,test_mcp_probe,test_mcp_proxy,test_mcp_schema_integration}.py \
  references/nanobot/tests/agent/{test_runner_tool_execution,test_loop_session_policy,test_subagent,test_subagent_control,test_subagent_lifecycle,test_subagent_consolidator_contract,test_mcp_connection,test_mcp_reconnect_crash,test_mcp_transient_retry}.py
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-phase51-harness.json
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run format:check
```

### 源码与依赖

本轮变更限于新增工作流包、测试和文档基线。三份参考源码快照核验通过，Python 加载的是仓库固定的 nanobot。Alembic 迁移头仍为 `0008_task_review`，`pip check` 通过。

```sh
.venv/bin/python scripts/verify_upstreams.py --check-install
PIP_DISABLE_PIP_VERSION_CHECK=1 .venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/ruff check backend scripts
git diff --check
```

## 已知限制

- 当前入口仅用于受信服务端及测试组合。公开聊天、任务提交与 Worker 继续走原有路径，工作流内部结果仅驻留在调用进程中。
- 首版支持线性定义、直接前驱传值和最多一个 Agent Step。它没有独立调度、数据库步骤状态、跨代次预算、恢复、产物管理或生产知识研究入口。
- 时间控制依赖协程配合，不能抢占阻塞的 Python 处理函数。平台治理可阻止新模型或工具准入；已准入的网络请求可能完成。远端模型质量与生产负载未在本阶段测量。
