# Phase 5.4 业务产物管理

2026-12-04。**Phase 5.4 通过专项与全量回归验收。** 开发基准为 `bc59cdc06b34fa3d24d33afae63bc8a3632d8726`。Alembic 从 `0010_step_checkpoint` 升至 `0011_task_artifacts`。本阶段使用既有 Durable Task Runtime 交付版本化 JSON 和 Markdown，并在 Verified Prefix Recovery 中复用原始产物。 [项目现状](../project-status.md) · [Phase 5.2 持久工作流](Phase_5_2_Durable_Workflow_Integration.md) · [Phase 5.3 安全恢复](Phase_5_3_Step_Checkpoint_and_Recovery.md) · [架构路线图](../architecture/AgentCore_Redesign_Roadmap.md)

## 源码审查与设计

- Phase 5.3 已在 `change_step()` 中原子保存成功状态、经过 Schema 校验的步骤输出和成功事件，输出大小为 32 KiB。恢复以 Task Run 已提交的连续前缀为依据，继承任务预算与绝对截止，通过 `source_step_id` 指向真正执行的步骤。Phase 5.4 沿用这些边界，在同一个步骤提交事务中附加产物和引用。 [原事务入口](../../backend/app/workflows/persistence.py) · [步骤证据](../../backend/app/workflows/checkpoint.py) · [来源验证](../../backend/app/workflows/recovery.py)
- `ArtifactSlot` 由服务端执行器注册，声明安全键名、格式和可见性。注册目录把声明纳入工作流定义摘要，成功步骤必须完整提交声明的产物集合。`ArtifactDraft` 是候选文本，`ArtifactReference` 提供 UUID、证据版本和摘要，`ArtifactMetadata` 是下载投影。既有 v1、v2 定义和执行器修订沿用原摘要。普通 Agent Task 的 `TaskCheckpoint.artifact_ref` / `artifact_digest` 仍由原任务契约解释。 [类型](../../backend/app/artifacts/types.py) · [注册目录](../../backend/app/workflows/catalog.py) · [原任务 Checkpoint](../../backend/app/db/task_schema_v1.py)
- 首版两种类型为规范 JSON 对象或数组，以及 UTF-8 Markdown。键名限小写英文字母、数字及连字符，扩展名和 MIME 由服务端格式映射。单件上限 64 KiB，每步最多 4 件，每个 Task 全代次共最多 12 件和 256 KiB。成功步骤输出继续走原 Schema 与 32 KiB 上限。 [登记及限制](../../backend/app/artifacts/service.py)

## MySQL、加密与事务

`task_artifacts` 保存加密文本、格式、可见性、大小、登记时间和内容摘要。两条组合外键以 `(tenant_id, task_id, run_id, generation)` 加 `step_execution_id` 或 `event_seq` 锚定生产步骤与成功事件。`(tenant_id, task_id, step_execution_id, artifact_key)` 唯一。步骤表的 `artifact_refs` 可空，旧数据无需回填。迁移在空表且步骤无引用时允许降级，有产物或引用时停止降级。 [表定义](../../backend/app/db/task_artifact.py) · [迁移](../../backend/alembic/versions/0011_task_artifacts.py) · [迁移测试](../../backend/tests/test_task_schema_mysql.py)

`ArtifactService` 在既有 Task/Run 锁内验证当前代次、运行状态、停止意图、租约、截止和生产步骤，校验声明、大小、规范 JSON 和可识别的凭据文本。`CredentialVault` 使用独立 AES-GCM 认证域，把租户、所有者、Task、Run、代次、生产步骤和产物 UUID 纳入认证数据。版本化 HMAC 同时覆盖该身份、事件序号、类型、可见性、大小、时间和明文。UUID 按原始步骤执行 ID 与键生成。同一受控生产步骤重复登记相同批次会得到同一引用，冲突批次被拒绝。 [登记与核验](../../backend/app/artifacts/service.py) · [加密域](../../backend/app/services/credentials.py)

Worker 先通过当前身份、租约、资源和截止的事务围栏，再保存产物、引用、输出密文、签名 Checkpoint 和成功事件。产物引用进入 `workflow-step-output-v2` 摘要域，无产物步骤沿用 `workflow-step-output-v1`。`WorkflowRunner` 在事务确认后才把已提交产物交给直接后继的受控执行器。候选、密文和凭据封装在服务端，步骤只接收已验证的数据和引用。`task.step_succeeded` 与 `task.step_reused` 沿用现有事件类型和游标，事件正文只传步骤状态和来源。 [Runner](../../backend/app/workflows/execution.py) · [Worker 事务边界](../../backend/app/workflows/durable.py) · [步骤事务](../../backend/app/workflows/persistence.py)

## 恢复与生命周期

恢复请求与后继 Worker 领取时均验证前缀。对每个产物步骤，恢复按原始身份验证定义、执行器修订、实际输入、输出 Schema、提交事件、签名引用和产物 AES-GCM/HMAC。新代次保存同一组产物引用以及原始 `source_step_id`，步骤自己的输出仍按新身份加密。产物 UUID、内容、成功事件及生产代次继续指向原始提交。缺失、密文损坏、引用变更、授权撤销和 Phase 5.3 的原有安全条件都会阻断相应恢复。 [前缀验证](../../backend/app/workflows/recovery.py) · [事务恢复测试](../../backend/tests/test_workflow_artifacts.py)

`storage_dry_run` 在采样 Run 范围内统计产物 `protected` 和 `protected_bytes`。所有已提交产物都按证据保留，包括任务过期、后继代次引用和人工核对关联的产物。扫描仅聚合元数据。删除策略需先建立能够验证所有引用和核对状态的独立契约。 [生命周期检查](../../backend/app/tasks/inspection.py)

## API、任务详情与示例

| 路径 | 成功响应 |
| --- | --- |
| `GET /api/v1/tasks/{task_id}/artifacts` | `{ "items": [...] }`，仅含可交付元数据 |
| `GET /api/v1/tasks/{task_id}/artifacts/{artifact_id}` | 单项元数据，含原始步骤、Run 和生产代次 |
| `GET /api/v1/tasks/{task_id}/artifacts/{artifact_id}/download` | 固定 MIME 的附件，带 `no-store` 和 `nosniff` |

读取逐次核对任务归属、活跃成员身份、当前 Agent/模型权限及使用过的知识能力版本。仅已成功任务的最终代次所引用的 `deliverable` 可读取。未完成任务的列表为空，已知产物 ID 也不能提前下载。`internal` 和 `evidence` 留在执行侧。证据核验失败返回 409，权限不可用时返回通用 401 或 404。任务详情显示文件名、类型、字节数、原始生产步骤及代次，并使用现有认证客户端下载。 [API](../../backend/app/api/tasks.py) · [读取授权](../../backend/app/artifacts/access.py) · [任务详情](../../frontend/src/views/TaskDetailView.vue)

在任务中心选择 `prepare-analyze-validate` v3，提交一个主题。流程依次执行 `prepare`、`analyze`、`structured`、`report`。`structured` 提交 `analysis.json` 和内部 `working-notes.json`，步骤输出仅传报告标题。`report` 从已提交的 JSON 读取分析正文，生成 `report.md`，并复用原有任务结果投影。测试在结构化步骤提交后杀死 Worker，经人工恢复和 Redis 重投完成报告。下载的 JSON 来源为第 1 次执行，Markdown 来源为第 2 次执行，整个任务仅消耗一次模型尝试。 [受控工作流目录](../../backend/app/workflows/catalog.py) · [SIGKILL 与下载测试](../../backend/tests/test_workflow_artifacts.py) · [Chromium 下载](../../frontend/tests/workflow-recovery-browser.mjs)

## 自动化验收

| 检查 | 结果 |
| --- | --- |
| M1 MySQL、加密与迁移 | 28 项通过。真实外键测试验证关联成功事件必须先落库，再插入同事务的产物。 |
| M2 步骤提交与恢复 | 91 项通过，2 项依赖 Redis 的用例留到联合回归。覆盖引用签名、提交回滚、全部步骤已提交时恢复，以及缺失、损坏或入队后篡改。 |
| M3 集成与浏览器 | 首批 MySQL、Redis、Worker SIGKILL、Chromium 与 Phase 5.3 恢复对照共 43 项通过。补验知识撤权、任务累计字节、复合外键与迁移等共 42 项通过。批次之间含重叠用例。 |
| 后端全量 | 1,110 项通过，0 失败、错误与跳过，耗时 218.45 秒。13 条警告均为 ARQ 调用 Redis `close()` 的弃用提示。首轮只有尚未写入的本报告链接检查失败，补齐后以完整工作树重跑通过。 |
| 固定 nanobot 影响面 | 417 项通过。`verify_upstreams.py --check-install` 核验三份参考快照、安装路径及版本。 |
| Harness | 420 样本、84 组通过。与 Phase 5.3 逐样本比较，模型请求数、工具执行数、停止原因、回答等价、事件配对及资源释放一致。 [实测归档](../baselines/phase2.json) |
| 前端 | 45 项协议测试与 60 项单元测试通过。TypeScript、生产构建与 Prettier 校验通过。Chromium 验证恢复后两种格式的来源代次、附件名和内容。 |
| 代码与数据库 | Ruff、依赖一致性检查、单一 Alembic 迁移头、空库往返、历史数据兼容、`alembic check`、文档链接和 Git 差异检查通过。 |

### 复验命令

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" .venv/bin/python -m pytest -q -ra --tb=short
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-phase54-harness.json
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/python scripts/verify_upstreams.py --check-install
.venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/ruff check backend scripts
git diff --check
```

复验新增故障实验时，对后端命令追加 `backend/tests/test_workflow_artifacts.py -k sigkill_preserves_committed_artifact`。Phase 5.3 的两 Agent Step 恢复与完整重跑对照继续由 `test_sigkill_recovery_vs_restart_control` 验证。nanobot 原生采用 Phase 5.2 的固定影响面命令。 [nanobot 原生命令](Phase_5_2_Durable_Workflow_Integration.md#复跑命令)

## 已知限制与 Phase 5.5 接入契约

- 仅支持受控文本产物，后继步骤读取直接前驱已经提交的产物。证据可见性用于内部记录，当前写入边界限步骤成功事务。
- 数据库存储及读验证面向限量小文本。部署需保留数据库、凭据加密主密钥及签名密钥。授权受当前资源配置约束，变更已使用的知识版本可能使历史交付物不可下载。测试在隔离 MySQL、Redis 和受控模型环境运行。
- Phase 5.5 应发布自己的固定工作流版本和执行器修订，通过 `ArtifactSlot` 声明结构化结果、证据清单和 Markdown 简报。上游准备独立的 `StepPayload` Schema，产物内容按各业务 Schema 在受控执行器中校验后提交。来源定位、引用事实核验与结论状态由研究工作流负责。继续复用现有知识准入、步骤提交、任务预算、恢复和交付 API。

## 文件清单

### 新增（8）

- `backend/alembic/versions/0011_task_artifacts.py`
- `backend/app/artifacts/__init__.py`
- `backend/app/artifacts/access.py`
- `backend/app/artifacts/service.py`
- `backend/app/artifacts/types.py`
- `backend/app/db/task_artifact.py`
- `backend/tests/test_workflow_artifacts.py`
- `docs/phase5/Phase_5_4_Artifact_Management.md`

### 修改（25）

- `backend/alembic/env.py`
- `backend/app/api/tasks.py`
- `backend/app/db/async_engine.py`
- `backend/app/db/task_workflow.py`
- `backend/app/services/credentials.py`
- `backend/app/tasks/inspection.py`
- `backend/app/workflows/catalog.py`
- `backend/app/workflows/checkpoint.py`
- `backend/app/workflows/durable.py`
- `backend/app/workflows/execution.py`
- `backend/app/workflows/persistence.py`
- `backend/app/workflows/recovery.py`
- `backend/tests/test_database_schema.py`
- `backend/tests/test_task_recovery.py`
- `backend/tests/test_task_schema_mysql.py`
- `backend/tests/test_workflow_views.py`
- `docs/architecture/AgentCore_Redesign_Roadmap.md`
- `docs/baselines/phase2.json`
- `docs/database.md`
- `docs/project-status.md`
- `docs/user-guide.md`
- `frontend/src/api/tasks.ts`
- `frontend/src/types/index.ts`
- `frontend/src/views/TaskDetailView.vue`
- `frontend/tests/workflow-recovery-browser.mjs`

删除文件 0 个。nanobot 固定快照和运行补丁的改动文件数为 0。
