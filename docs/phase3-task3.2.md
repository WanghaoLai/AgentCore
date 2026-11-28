# Task 3.2 · 持久化任务数据与状态契约

实现依据 [Task 3.1 审查与设计](phase3-task3.1.md)。本阶段交付 MySQL 数据模型、Alembic 迁移、纯状态机和异步事务仓储。任务提交 API、Redis 投递、Worker 执行及对话消息投影将在 Task 3.3 接通。

## 数据与事务

- `0006_durable_tasks` 新增 `tasks`、`task_runs`、`task_events`、`task_checkpoints`、`task_outbox`、`tool_executions`。旧会话的 `execution_mode` 默认为 `chat`。复合外键校验 Task 的租户、会话拥有者、Agent 与 `durable` 会话属性。子表校验 Run 归属和执行代次。Checkpoint 只能引用同一 Run 的事件。提交键在同租户同用户内唯一。
- `TaskRepository.create()` 接收已经过授权的提交、加密输入和配置引用，在调用方事务内建立 Task、第一代 Run、首个事件与 outbox。仓储方法执行 flush，由调用方提交或回滚。后续提交服务可用同一事务添加会话及聊天消息。
- `claim()` 先锁住 Task，再锁住 Run，使用 MySQL UTC 时间核对截止和代次。成功时提交持有者、租约与领取事件，并关闭 outbox。旧代次、重复消息和过期排队返回空结果。完成和取消通过同一行锁决定提交顺序，失败事务会回滚状态、事件和序号。
- `transition()` 校验当前状态组合、停止意图和 Worker 租约。运行截止后应用超时转换，先写入的停止意图保留。中断可进入 `needs_review`。未决工具凭据阻止成功提交，关闭待核对任务后仍可从原 Run 查询中断原因。
- `mark_external_start()` 是外部调用前的持久化边界，需先成功提交。当前 `retry_before_external()` 只允许在旧 Run 未进入该边界、没有工具凭据、没有停止意图且仍有代次和时间额度时创建新 Run。同一前驱的重复重试返回同一个后继。后续恢复策略将接入实际运行边界及工具凭据。
- 应用启动要求 Alembic 版本为 `0006_durable_tasks`。旧初始结构、SQL 与校验和继续由原冻结文件维护。迁移发现 durable 会话或任务数据时拒绝降级。验证使用随机临时库。

## 验收命令

```sh
.venv/bin/python -m pytest -q backend/tests/test_task_state.py backend/tests/test_database_schema.py
AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q backend/tests/test_task_schema_mysql.py
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/python scripts/verify_upstreams.py
```

| 验收范围 | 覆盖内容 |
| --- | --- |
| 状态契约 | 穷举 Task、Run、动作组合。检查首次停止意图、非法中断原因与终态转换。 |
| 真实 MySQL 迁移 | 空库迁移、含旧消息与密文凭据的 0005 升级、部分 DDL 后恢复、空库升降级、数据保护和 Alembic 元数据一致性。 |
| 真实 MySQL 事务 | 两个 Worker 领取竞争、取消与完成竞争、提交和结果回滚、队列截止、租约过期、事件序号、重复重试、跨租户约束和未知工具结果。 |
| 平台回归 | 现有真实 HTTP/SSE、MySQL、浏览器、SDK 和本机 OTLP 用例，前端测试、构建与格式检查，以及固定上游指纹。 |

## 实测结果

- 2026-11-28 完整后端回归 794 项通过、零跳过，耗时 62.20 秒。包含 13 项状态测试和 8 项真实 MySQL 专项。
- 前端 30 项 Node 测试、45 项 Vitest 测试通过。类型检查、生产构建和格式检查均通过。
- Alembic 唯一迁移头为 `0006_durable_tasks`。临时库的 `alembic check`、三份上游源码指纹和变更文件的 Ruff 检查均通过。
- 按现有验收要求重新生成 Phase 2 基线。420 个样本、84 个分组的非耗时指标均与上一版一致。 [Phase 2 基线](baselines/phase2.json)
