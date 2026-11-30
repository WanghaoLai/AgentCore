# Phase 4.4 异常任务人工核对

实施基准 `508a011`。工作分支实施前的 HEAD 为 `49d777d`，该提交新增独立实验。执行内核为固定的 nanobot-ai `0.4.1`，新增迁移头 `0008_task_review`。 [Phase 4.3 验收](Phase_4_3_Data_Lifecycle_Management.md) · [Phase 4.2 验收](Phase_4_2_Unified_Security_Governance.md)

## 源码审查与实施范围

| 已有实现 | 审查结果与增量改动 |
| --- | --- |
| `decide_transition()` 与 `TaskRepository.transition()` | `CLOSE` 已存在，按停止意图结算 Task 并生成 `task.review_closed`。没有 API 调用入口。本阶段接入已有分支。 |
| `project_action()` | 中断或执行失败已结算 Assistant Message。该函数要求消息仍处于 `streaming`，关闭采用状态转换入口并保留原消息和原 Run。 |
| `TaskRepository.retry()` 与 `TaskRecovery` | 已验证代次、期限、预算、输入与配置指纹、工具回执、Checkpoint 和事件顺序。对首次成功的显式重试追加记录，避免在源 Run 插入影响校验的额外事件。 |
| `ToolLedger` 与详情查询 | 详情已提供 Run、Checkpoint、公开工具收据和停止意图。复用同一受鉴权查询提供核对决定历史。 |
| SSE 与 Phase 4.3 存储检查 | SSE 已识别关闭事件并依据 Task 终态收尾。Dry Run 已保护活动工作、未决回执及制品引用，本阶段将人工关闭记录纳入保留检查。 |

[任务状态机](../../backend/app/tasks/state.py) · [任务仓储](../../backend/app/tasks/repository.py) · [任务服务](../../backend/app/tasks/service.py) · [安全恢复](../../backend/app/tasks/recovery.py) · [工具回执](../../backend/app/tasks/tool_executions.py)

## 状态转换与事务

| 操作 | 准入与串行方式 | 同一事务内的结果 |
| --- | --- | --- |
| 首次关闭 | 当前登录人具备写权限且为同租户任务所有者。先锁 Task，再核对并锁定当前 Run ID 和代次。Task 必须是 `needs_review`。 | Task 变为 `failed`，有取消意图则为 `cancelled`，有超时意图则为 `timed_out`。写入唯一关闭决定和已有 `task.review_closed` 事件。原 Run、Assistant Message、Checkpoint、工具回执和 Outbox 保持原记录。 |
| 重复关闭 | 相同授权和当前地址，已存在该源 Run 的关闭记录。 | 返回首次关闭结果。 |
| 首次显式安全重试 | 按相同 Task → Run 顺序加锁，走原安全检查。展示可重试仅为界面提示，POST 重新校验。 | 创建下一代 Run 及原有 Outbox、输入 Checkpoint 和 `task.retry_queued`，重新打开失败的 Assistant Message，并追加一条源 Run 人工重试决定。 |
| 重复安全重试 | 沿用已有后继查询，仍验证调用人和源 Run。 | 返回已有后继地址及其当前状态。历史决定保留提交时的 `queued`；既有自动或老版本重试保持空人工记录。 |
| 自动恢复 | Relay 继续走原恢复判断。 | 达到原条件时生成后继 Run，人工历史仅记录显式操作。 |

关闭和重试争用同一个 Task 行锁。先完成关闭时，后到的重试无法通过状态机。先创建后继时，后到的关闭因源代次已旧而返回 `409`。任一事务提交失败，各写入随同回滚。关闭路径由数据库请求直接完成，不启动模型、工具或 Worker。核对关闭只记录结束处理的决定，外部效果仍可能未知，回执中的 `unknown` 继续保留。成功受理重试也不改变该任务的总期限或代次数上限。

`storage_dry_run()` 将已关闭核对的任务所有运行代次都归为 `protected`。因此即使 Run 终态为 `failed` 且已经超过保留期，目录仍会保留。持久任务的 Session 删除保护沿用 Phase 4.3。 [存储检查](../../backend/app/tasks/inspection.py) · [Phase 4.3 验收](Phase_4_3_Data_Lifecycle_Management.md)

## 数据库和 API

- `task_reviews` 以租户、Task ID、源 Run ID、源代次构成主键，复合外键指向同一 Run。每个源 Run 一条决定，记录操作者 `actor_user_id`、`decision`、`result_status` 和 UTC `created_at`。数据库检查合法决定与结果组合。迁移在旧库新增空表，有审计记录时拒绝降级。
- `POST /api/v1/tasks/{task_id}/review/close` 使用 `{generation, run_id}`，成功为 `200`，返回 `task_id`、`session_id`、`generation`、`run_id`、`status`。旧代次、错误 Run 或不可关闭状态返回 `409`。无写权限为 `403`，在具备写权限时读取他人或跨租户任务为 `404`。
- `GET /api/v1/tasks/{task_id}` 新增 `close_review_available` 和按源代次排序的 `reviews`。现有任务详情授权仍生效。SSE 只发布原有公开状态事件，游标续读可获得 `task.review_closed`，终态游标已排空时返回 `204`。
- 任务详情展示关闭确认、当前 Run 的失败与工具证据、决定时间、操作者和核对历史。API 和历史没有自由文本输入，也不包含工具输入、凭证或模型内容。

[迁移 0008](../../backend/alembic/versions/0008_task_review.py) · [表定义](../../backend/app/db/task_review.py) · [任务 API](../../backend/app/api/tasks.py) · [任务详情](../../frontend/src/views/TaskDetailView.vue) · [SSE 回放](../../backend/app/tasks/events.py)

## 文件清单

| 变更 | 文件 |
| --- | --- |
| 新增 | `backend/alembic/versions/0008_task_review.py`、`backend/app/db/task_review.py`、`backend/tests/test_task_review_mysql.py`、本文。 |
| 后端修改 | `backend/alembic/env.py`、`backend/app/api/tasks.py`、`backend/app/db/async_engine.py`、`backend/app/tasks/inspection.py`、`backend/app/tasks/recovery.py`、`backend/app/tasks/service.py`。 |
| 前端修改 | `frontend/src/api/tasks.ts`、`frontend/src/stores/tasks.ts`、`frontend/src/types/index.ts`、`frontend/src/views/TaskDetailView.vue`。 |
| 测试修改 | `backend/tests/test_database_schema.py`、`backend/tests/test_task_center.py`、`backend/tests/test_task_schema_mysql.py`、`backend/tests/test_task_tool_executions.py`、`backend/tests/test_phase4_source_audit.py`、`frontend/tests/task-browser.mjs`、`frontend/tests/unit/tasks.test.ts`。 |
| 文档与基线修改 | `docs/database.md`、`docs/development.md`、`docs/user-guide.md`、`docs/phase4-task4.1.md`、`docs/baselines/phase2.json`。 |
| 删除 | 无。 |

## 自动化验收

| 项目 | 验收标准 |
| --- | --- |
| MySQL 并发与幂等 | 两种操作各赢一次，另一请求被拒。重复关闭与重复重试各保留一次人工决定。 |
| 数据库故障注入 | 审计、状态、事件和必要的 Outbox 变更在提交前故障时全部回滚。再次调用成功。 |
| 权限与恢复证据 | 拒绝旧代次、地址不符、同租户其他所有者、跨租户及无写权限请求。未知回执、取消、超时和配置变化继续受到原条件约束。 |
| SSE 与保留规则 | 按上次 ID 只读取一条关闭事件，可用同一终态 ID 确认排空。已关闭的失败 Run 仍受 Dry Run 和 Session 删除保护。 |
| 迁移 | 空库往返、带已有 Run 的 `0007` 升级、重复升级、`alembic check`、复合外键和有记录时的降级拒绝。 |
| 前端 | 在真实 Chromium 确认关闭、取消确认、显示历史并刷新重读。单元测试验证提交当前代次并刷新状态。 |

[MySQL 核对集成](../../backend/tests/test_task_review_mysql.py) · [MySQL 迁移验收](../../backend/tests/test_task_schema_mysql.py) · [配置指纹和回执回归](../../backend/tests/test_task_tool_executions.py) · [真实浏览器验收](../../frontend/tests/task-browser.mjs) · [Harness 样本基线](../baselines/phase2.json)

**阶段验收通过。** 启用真实 MySQL、私有 Redis 与 Chromium 的全量回归通过 978 项，无失败或跳过。日志有 6 条 ARQ Redis `close()` 弃用警告。独立验证通过 49 项数据库与安全恢复测试、417 项固定 nanobot 原生测试和 102 项前端测试。前端类型检查、构建、Prettier 和后端 Ruff 校验通过。Harness 复跑 420 个样本和 84 个分组，42 组普通入口与 42 组流式入口的模型请求数、实际工具执行数与停止原因分布和上一版一致。固定上游快照核验通过，nanobot 补丁无变更。

## 已知限制

- 人工历史只记录成功受理的决定，拒绝的请求、历史版本及自动恢复没有人工记录。权限仍限现有任务所有权和写角色。表的追加约束由应用写入口和唯一主键共同维持，拥有特权的数据库操作者仍可变更记录。
- 原安全重试从已有可信边界创建新 Run。读工具和模型可能再次执行。人工关闭保留未知效果与原始执行事实，外部核对和回滚需各自在外部服务完成。
- 已关闭核对的关联运行资源保持受保护状态。清理检查仍是只读，保护解除及留存到期处置未进入本阶段。
- 迁移与元数据校验在隔离 MySQL 库执行，业务库的部署操作单独进行。
