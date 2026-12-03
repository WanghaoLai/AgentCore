# Phase 5.3 步骤级 Checkpoint 与安全恢复

2026-12-04。**Phase 5.3 通过专项与历史回归验收。** 开发基准 2e0ec3524b30c8b72053d473cd55ae672062dfad，源码迁移头由 0009_task_workflow 升至 0010_step_checkpoint。本阶段为受控线性工作流实现 Verified Prefix Recovery。 [项目现状](../project-status.md) · [Phase 5.1 执行协议](Phase_5_1_Workflow_Execution_Contract.md) · [Phase 5.2 持久工作流](Phase_5_2_Durable_Workflow_Integration.md) · [架构路线图](../architecture/AgentCore_Redesign_Roadmap.md)

## 源码审查和职责

- Phase 5.2 已有 Task Run 租约、Task Event、Workflow Step、加密输出与累计预算。此前工作流始终以全 pending 初始化，每个任务冻结一个代次。Phase 5.3 在现有步骤记录附加证据，继续用原 Task Run、RunSupervisor、TaskReview、ToolLedger、WorkflowBudget、Outbox 和 Worker。 [任务仓储](../../backend/app/tasks/repository.py) · [步骤持久化](../../backend/app/workflows/persistence.py) · [Worker](../../backend/app/tasks/worker.py)
- 普通 Agent Task 继续使用现有 TaskCheckpoint 和既有 read-only 重试规则。Workflow Task 的恢复计划由服务端根据精确源代次与真实证据计算。客户端通过同一个 POST /api/v1/tasks/{task_id}/retry 提交 generation 和 run_id。租约回收只结算工作流中断和核对状态，人工申请才提供工作流恢复入口。 [恢复服务](../../backend/app/tasks/recovery.py) · [恢复规划](../../backend/app/workflows/recovery.py)

## Checkpoint 证据与迁移

| 位置 | 新增信息与用途 |
| --- | --- |
| task_workflows | recovery_version。新提交记录版本 1，最大执行代次沿用提交时的 TASK_MAX_RUNS。旧记录保持空值及其原 max_runs=1。 |
| task_workflow_steps 开始边界 | 对实际通过 Step 输入 Schema 的规范 JSON 计算输入 HMAC，绑定流程定义、租户、任务、Run、代次、步骤标识、序号和执行器修订。与 running 状态及开始事件同事务。 |
| task_workflow_steps 成功边界 | 保存原有 AES-GCM 输出、输出 HMAC 和 checkpoint_event_seq。输出 HMAC 同时绑定输入摘要、配置指纹、任务输入摘要、步骤来源及提交事件序号。状态、密文、摘要与事件原子保存。 |
| 重用行 | source_step_id 指向实际执行的原始步骤。来源外键同时约束租户和任务。后继行使用独立步骤身份、重新绑定的密文及本代复用事件，Runtime ID、Trace ID 和开始时间保持空值。 |

0010 扩展现有表。先创建列与组合唯一键，再单独安装 MySQL 来源外键，允许从已完成的 DDL 边界复跑。旧工作流数据无需回填，历史输出和最大代次原样保留。有恢复协议或步骤证据的库受降级保护。迁移在独立测试库完成，业务库未执行迁移。 [迁移](../../backend/alembic/versions/0010_step_checkpoint.py) · [证据编码](../../backend/app/workflows/checkpoint.py) · [迁移测试](../../backend/tests/test_task_schema_mysql.py)

## 恢复资格与可信前缀

1. **检查源 Run。** 当前任务处于人工核对，指定 Run 对应准确代次，源 Run 确因为 Worker 停止或租约失效而中断。要求无停止意图、剩余代次、原任务截止和源 Run 局部截止尚有效，并核对终止事件。同一任务上的其他中断原因继续遵循现有核对规则。
2. **检查权限及定义。** 在 Task → Run 围栏内复核当前写身份及 Agent、模型的权限和可用状态。从原授权输入密文还原任务输入，验证配置与能力指纹、规范化输入摘要、工作流精确版本、定义摘要、步骤序号及执行器修订。
3. **检查预算与工具。** 对整个 Task 核对预留及结算、累计计数、模型预算事件。工具回执必须与已结算的预算记录、当前获准的只读能力、原工具事件及 Checkpoint 成对对应。任何已开始但未结算的记录、unknown、效果操作键或消耗证据不一致都会关闭恢复准入。
4. **顺序验证前缀。** 重新校验每步实际输入 Schema/HMAC，检查源代次步骤事件与记录顺序，按原步骤身份解密已提交输出并重验输出 Schema/HMAC。复用行还需验证原始执行凭证和本代复用事件。前缀只能连续；有已开始但未完成的首个步骤时，读取其输入摘要来核对中断位置。后面的步骤应保持待执行。
5. **生成计划。** 只使用验证通过的连续前缀。前缀可以为空，也可以涵盖全部步骤。存在待执行 Agent Step 时，至少保留模型尝试额度和可用 Token 余额。实际模型或工具仍按调用点的现有预算预留判定。 [完整规划](../../backend/app/workflows/recovery.py)

## 新代次、调度与预算

人工申请在既有事务中同时创建后继 Task Run、步骤记录和来源、TaskReview、助手消息状态、恢复事件和 Outbox。读取旧步骤密文时使用原租户、所有者、任务及步骤身份，重新加密时使用新步骤身份。重复申请返回同一后继地址，旧代次投递不能领取后继执行。

Worker 领取后在实际执行前再次验证当前写身份、源核对记录、源计划、复用密文、预算和工具。发现证据损坏或授权撤销时进入现有核对，后续步骤保持待执行。Runner 跳过经验证的前缀，从首个未完成步骤开始。全部步骤已提交但最终消息投影尚未提交的情况下，后继 Run 使用已验证的最终输出进行结算。

新代次使用原 Task 的额度和累计扣减，同时受原绝对截止、源 Run 局部窗口和当前租约约束。某个未完成 Agent Step 若符合恢复资格，从新的 Runtime 和原生会话重新执行该业务步骤；既有工具回执、未知消耗和历史预算记录保留。 [后继事务](../../backend/app/tasks/repository.py) · [Worker 领取复核](../../backend/app/workflows/durable.py) · [预算](../../backend/app/workflows/budget.py)

## API、人工核对与前端

任务详情显示步骤的 Checkpoint 事件 ID、复用来源 Run、来源代次和步骤 ID，沿用任务预算投影。任务详情里的「安全恢复」是申请入口，资格以服务器事务的完整核查为准。SSE 增加 task.workflow_recovery_queued 和 task.step_reused，仍用现有 TaskEvent 序号和 Last-Event-ID。界面可选回原执行代次核对，复制输出的步骤可见「已复用」，原 Trace 仍在原执行记录。 [任务详情投影](../../backend/app/workflows/persistence.py) · [事件客户端](../../frontend/src/task-events.js) · [详情页](../../frontend/src/views/TaskDetailView.vue)

## 故障注入和对照实验

| 实验或故障 | 验证点 |
| --- | --- |
| v1 事务失败及最终投影失败 | 前驱结果已提交时复用相应前缀；所有步骤已提交时仅结算任务消息；新代次投影失败同事务回滚 Run、复用步骤、事件、审查和 Outbox。 |
| v2 Worker SIGKILL 后用 Redis 重投 | 中断发生在 review 开始前，原代次已提交 3 步、消耗 1 次模型调用和 5 Token。人工恢复后新增 1 次模型调用和 5 Token，同任务累计 2 次和 10 Token。旧代次和重复 Redis 投递没有额外执行。 |
| v2 从头执行对照 | 以同输入和受控模型另建测试任务，从第一步运行，新增 2 次模型调用和 10 Token，最终输出与恢复组相同。此组用于测量从头执行的成本，不作为业务恢复路径。 |
| 其他中断和篡改 | 覆盖空前缀、第三代复用最初来源、提交事件与开始事件缺失、密文身份错误、输入摘要和修订损坏、未知预算、工具边界不完整、截止、停止意图、排队期间撤权及取消。 |
| 真实浏览器与 SSE | 在任务详情申请恢复、跳转查看来源代次、重载页面并继续观察剩余步骤和累计预算。 |

[恢复和对照实验](../../backend/tests/test_workflow_recovery.py) · [Chromium 联调](../../backend/tests/test_workflow_views.py)

## 已知限制与 Phase 5.4 接口

- 仅受控线性定义支持人工恢复。旧工作流保持原单代次语义。恢复会因事件留存不足、模型用量未知、不可解密输出、权限变化或不足的原运行窗口而拒绝。后端提供通用冲突响应，详细证明保留在任务事实和管理员诊断中。
- 步骤输出继续采用限量规范 JSON 和按步骤身份认证的密文。继续依赖原生工具和预算围栏，处于运行中的外部请求可能在取消后完成。当前受控对照结果不代表生产模型质量或总体性能。
- Phase 5.4 可用 Task、Task Run、步骤 ID、规范输出摘要、Checkpoint 事件序号及原执行来源作为产物归属与复用证据。产物记录和可读授权应独立版本化。写入、索引和引用需与当前代次围栏协同；回收必须保护复用来源、有效恢复证据与人工核对记录。对缺失或无权的产物引用关闭恢复准入。既有 TaskCheckpoint 的 artifact 字段继续遵守普通 Agent Task 的旧契约。

## 自动化验收

| 范围 | 最终结果 |
| --- | --- |
| 里程碑专项 | M1 迁移及证据校验 77 项通过。M2 MySQL 后继代次及历史重试 86 项通过，1 项 Redis 测试留待 M3 与全量。M3 含实际 Redis、Chromium、OTLP 和 SIGKILL 的 68 项通过。各批次复用部分测试。 |
| 后端全量 | 1,089 项通过，0 失败、错误与跳过，耗时 189.12 秒。11 条警告为既有 ARQ 调用 Redis close() 的弃用提示。包含 M3 后新增的步骤事件校验及空前缀恢复、取消测试。 |
| 固定 nanobot 影响面 | 417 项通过。三份内置参考快照和 Python 导入路径核验通过。 |
| Harness | 420 样本、84 组通过。按场景、策略、入口及重复轮次比较，模型请求、工具执行、停止原因、回答等价、事件配对和资源释放与 Phase 5.2 相同。 [实测归档](../baselines/phase2.json) |
| 前端 | 45 项协议、60 项单元测试通过。类型检查、生产构建、格式检查及 Chromium 恢复页面通过。 |
| 代码与部署边界 | 迁移往返、历史 0009 工作流、降级保护、Alembic 单一迁移头、Ruff、依赖一致性、文档链接及 Git 差异检查通过。 |

### 复验命令

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" .venv/bin/python -m pytest -q -ra --tb=short
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-phase53-harness.json
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/python scripts/verify_upstreams.py --check-install
PIP_DISABLE_PIP_VERSION_CHECK=1 .venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/ruff check backend scripts
git diff --check
```

使用全量后端命令追加测试路径和选择符，可单独复验对照实验。测试路径为 `backend/tests/test_workflow_recovery.py`，选择符为 `-k sigkill_recovery_vs_restart_control`。固定 nanobot 影响面使用 Phase 5.2 相同测试文件与运行参数。 [固定影响面命令](Phase_5_2_Durable_Workflow_Integration.md#复跑命令)

## 文件清单

### 新增（6）

- `backend/alembic/versions/0010_step_checkpoint.py`
- `backend/app/workflows/checkpoint.py`
- `backend/app/workflows/recovery.py`
- `backend/tests/test_workflow_recovery.py`
- `docs/phase5/Phase_5_3_Step_Checkpoint_and_Recovery.md`
- `frontend/tests/workflow-recovery-browser.mjs`

### 修改（29）

- `backend/alembic/versions/0009_task_workflow.py`
- `backend/app/db/async_engine.py`
- `backend/app/db/task_workflow.py`
- `backend/app/services/credentials.py`
- `backend/app/tasks/recovery.py`
- `backend/app/tasks/repository.py`
- `backend/app/tasks/service.py`
- `backend/app/tasks/worker.py`
- `backend/app/workflows/catalog.py`
- `backend/app/workflows/durable.py`
- `backend/app/workflows/execution.py`
- `backend/app/workflows/persistence.py`
- `backend/tests/test_durable_workflows.py`
- `backend/tests/test_task_recovery.py`
- `backend/tests/test_task_schema_mysql.py`
- `backend/tests/test_workflow_budget.py`
- `backend/tests/test_workflow_isolation.py`
- `backend/tests/test_workflow_views.py`
- `docs/architecture/AgentCore_Redesign_Roadmap.md`
- `docs/baselines/phase2.json`
- `docs/database.md`
- `docs/phase4-task4.1.md`
- `docs/project-status.md`
- `docs/user-guide.md`
- `frontend/src/task-events.d.ts`
- `frontend/src/task-events.js`
- `frontend/src/types/index.ts`
- `frontend/src/views/TaskDetailView.vue`
- `frontend/tests/task-events.test.js`

### 删除（0）

无。
