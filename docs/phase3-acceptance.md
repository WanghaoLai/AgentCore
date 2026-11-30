# Phase 3 · 持久化任务运行时验收

逐项对照原始需求，以及使用浏览器、API、模拟模型和隔离故障注入的人工步骤见 [Phase 3 完成审查与人工验证](phase3-review-manual.md)。

验收日期 2026-11-29。发布范围包含 Vue 任务中心、MySQL 持久任务、Redis/ARQ 投递、独立 Relay 和 Worker、事件回放、生命周期、Checkpoint、工具执行凭据与 Langfuse 追踪。持久任务当前开放所选内置知识库的只读工具，效果类操作使用隔离模拟下游验证。验收使用本机 OTLP HTTP 和受控模型服务。

## 启动与复验

MySQL 迁移头为 `0006_durable_tasks`。API、Relay、Worker 使用同一数据库、签名和加密密钥、Harness 配置与内置知识库目录。Redis 使用专用实例，Relay、Worker 对齐端点与队列名。本地开发可用 `./start.sh --with-tasks` 同时启动四个进程。独立进程命令见 [开发指南](development.md) 和 [Task 3.3 投递](phase3-task3.3.md)。

```bash
.venv/bin/python scripts/task_runtime_faults.py
.venv/bin/python scripts/task_runtime_faults.py --full --output .local/phase3-acceptance.json
```

脚本使用由测试生成的 `agentcore_test_*` MySQL 数据库、专用 Redis Unix socket 和本机 Chromium。用 `--redis-server` 或 `AGENTCORE_REDIS_SERVER` 指定已有 Redis 测试可执行文件，浏览器路径可通过 `PLAYWRIGHT_BROWSERS_PATH` 指定。窄范围运行选择所有 `test_task_*.py`。全量运行再覆盖原有聊天、Phase 1.5 可观测性和 Phase 2 Harness，并检查前端单元测试、构建、格式、上游快照与迁移头。脚本将跳过用例视为验收失败，JSON 可选输出仅含汇总计数。

## 验收矩阵

| 范围 | 故障演练与合格标准 |
| --- | --- |
| MySQL 迁移与状态 | 空库和含历史记录的 `0005` 升级。校验租户外键、唯一约束、状态转换、事务回滚和旧会话数据。 [Task 3.2](phase3-task3.2.md) |
| 提交与投递 | 提交确认丢失、同代重复消息、Relay 投递前后被杀、独立 Worker 重连 Redis。幂等提交只生成一个 Task，当前代次最多一个 Worker 获得准入。 [Task 3.3](phase3-task3.3.md) |
| SSE 与任务中心 | 真实浏览器经过断线、刷新和重新登录后继续查看任务。游标按字符串传输，最终内容与提交好的会话消息一致。覆盖登录、取消、重试与跨用户拒绝。 [Task 3.4](phase3-task3.4.md) · [Task 3.8](phase3-task3.8.md) |
| 租约与截止 | 慢模型取消、心跳事务失败、Worker `SIGTERM` 和 `SIGKILL`、清理卡住。过期 Worker 的后续准入和持久化写入被拒绝。 [Task 3.5](phase3-task3.5.md) |
| Checkpoint 与恢复 | 调用准入前中断生成有界后继。SDK SQLite 已写入、平台最终事务未提交时保持人工核对。覆盖本地状态缺失和损坏以及配置变化。 [Task 3.6](phase3-task3.6.md) |
| 工具效果 | 工具前置凭据、未知效果、稳定幂等键及 MCP 原生重连。下游收到请求后被杀，效果只保留一次，旧 Run 不能结算或被盲目重跑。 [Task 3.7](phase3-task3.7.md) |
| Langfuse | 本机 OTLP 验证 Task、Run、Agent、Generation、Tool 与凭据关联。模型已完成而 MySQL 回滚时各自保留正确状态，导出失败后任务仍可成功。 [Task 3.8](phase3-task3.8.md) |
| 排空与 Redis 重建 | 暂停新提交和手动重试，已有任务仍能执行、取消和查看。停止 Redis，确认 Outbox 报错，启动后完成投递，再用空 Redis 恢复丢失的已投递地址。等待实际退避窗口，全程无需编辑 Outbox。 |

## 查看运行状态

```bash
PYTHONPATH=backend .venv/bin/python -m app.tasks.inspection
```

该命令读取配置库的全局聚合值，适合由运维身份在服务环境中运行。MySQL 不可读或迁移不符时命令退出失败。Redis 单独报告可达性和队列地址数，MySQL 统计仍可在 Redis 故障期间读取。命令输出中的 `local_settings` 来自该命令自己的环境。

| 指标 | 判读 |
| --- | --- |
| `tasks`、`drained` | 关注 `queued`、`running`、`cancelling`。这三类任务和活动 Outbox 都空时 `drained=true`。待核对的任务单独计数。 |
| `oldest_queued_seconds`、`oldest_open_outbox_seconds` | 与排队期限、投递退避一起检查。当积压增长时核对 Relay 是否循环扫描、Worker 和 Redis 是否可达。 |
| `outbox_with_redis_error`、`expired_outbox_claims` | 记录尚未关闭的 Redis 错误和过期 Relay 领取数。恢复后观察它们下降。 |
| `expired_run_leases`、`overdue_queued_runs`、`overdue_active_runs` | 用于检查 Relay 是否有机会处理已过期工作。长期非零时检查 MySQL 和 Relay 日志。 |
| `tasks.needs_review`、`unknown_tool_executions` | 每次排空都核对这些记录。未知工具凭据是持久审计计数，取消和排空仍会保留它。 |
| `redis.queued_addresses` | 当前 Redis 队列中的任务地址。MySQL 的 Task 和 Run 决定业务结果。 |

## Redis 队列丢失

1. 检查 MySQL 可用性和当前迁移头，记录一次运行状态。检查 Relay 与 Worker 使用同一个 Redis 端点和队列名。
2. 恢复 Redis。若端点改变，先暂停新提交并切换 Relay 和 Worker 的共同配置。使用一套有效队列地址，保留原 MySQL Outbox、任务和凭据。
3. Relay 按 `available_at` 重新扫描 `pending` 与 `enqueued`，并接管领取过期的 `claimed`。投递正常时按配置及退避等待下一次检查，最长退避 600 秒。超过排队期限的工作由状态机终结。检查队列错误计数、队列年龄和 MySQL 终态。
4. 核对 `needs_review` 和未知工具凭据。仅通过现有安全重试接口处理符合条件的任务。独立任务取消记录停止意图，外部效果仍按其持久凭据对账。

## 停机排空与回滚

1. 在各 API 实例启用 `DURABLE_TASKS_ENABLED=true` 和 `TASK_SUBMISSIONS_PAUSED=true`，使 API 重新载入配置。确认任务列表返回 `submissions_paused=true`。新任务和手动重试返回带 `task_submissions_paused` 的 503，已接受请求的幂等重放仍可读取原记录。查询、取消、SSE 和已接受工作的有界恢复继续运行。
2. 保持 Relay 与 Worker 运行，重复查看状态至 `drained=true`，核对仍处于 `needs_review` 的记录及任何未决工具效果。计划取消时使用当前 generation 和 Run ID。开发启动器的 `./stop.sh` 会停止同组进程，安排在排空后。
3. 停止领取工作并保存迁移版本、队列协议、MySQL 备份和所需的运行数据目录。优先回滚到兼容 `0006_durable_tasks` 的版本，在隔离副本验证旧版本的启动、读取与历史记录。回滚版本没有暂停开关时，在入口维持新提交与手动重试的限制，直至验证完成。
4. 使用 `0005` 的版本需要独立的兼容数据库副本。迁移 `0006` 的降级会删除持久化任务表，保存 Phase 3 数据和审计记录后再在隔离环境验证降级与恢复。重新上线兼容版本时，先核对迁移和 Redis 配置，再启动 Relay、Worker，最后恢复任务入口。

## 验收记录

| 检查 | 结果 |
| --- | --- |
| Phase 3 专项演练 | 87 项通过，零失败、零跳过。 |
| 全量后端回归 | 863 项通过，零失败、零跳过。启用了 MySQL、专用 Redis、独立 Worker 进程、Chromium 和本机 OTLP。 |
| 前端 | 42 项流协议测试与 53 项单元测试通过，生产构建和格式检查通过。 |
| Phase 2 功能基线 | 420 个样本及 84 组功能指标与上一版一致。 |
| 部署输入 | 三份上游源码快照核验通过，Alembic 迁移头为 `0006_durable_tasks`。 |

测试 Worker 关闭时产生 6 条 ARQ 调用 Redis 客户端弃用接口的提示。
