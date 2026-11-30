# Task 3.5 · 取消、执行截止与租约心跳

沿用 [Task 3.2 数据契约](phase3-task3.2.md)、[Task 3.3 异步执行链路](phase3-task3.3.md) 和 [Task 3.4 持久事件](phase3-task3.4.md)。数据库迁移头继续为 `0006_durable_tasks`。

## 取消接口

`POST /api/v1/tasks/{task_id}/cancel` 接受 Bearer 鉴权与以下 JSON。执行 ID 和代次来自任务详情。

```json
{"generation": 1, "run_id": "当前 Run 的 UUID"}
```

| 调用时状态 | 结果 |
| --- | --- |
| 排队且截止尚未到达 | 同事务结束 Task 与 Run，关闭 outbox，并写入 `task.cancelled`。返回 200。 |
| 运行中 | 持久化 `cancelling` 和首个停止原因，返回 202。如已达到截止，则记录超时意图。 |
| 停止处理中 | 保留已记录的停止原因，返回 202。 |
| 已终结或待核对 | 返回当前状态，保留已有结果与事件。 |
| 目标已换代 | 返回 409，客户端可刷新详情。 |

只读成员的取消返回 403。对于可写身份，任务归属不符返回 404。运行/取消竞争在 Task 行锁内裁定。排队截止优先于晚到的取消。Worker 确认本地清理后才结束运行中的取消或超时，助手消息与事件同事务提交。前端获得独立的 `cancelTask` HTTP 封装，事件订阅继续独立运行。 [SSE 协议](streaming.md)

## 监督与失联

- `TASK_HEARTBEAT_S=5` 是心跳和控制轮询间隔，`TASK_LEASE_S=45` 是租约窗口。租约需大于两个心跳间隔。运行截止取平台 Run 时限和 Harness 执行时限中较短者，并受 Task 总截止约束。
- 心跳用 MySQL UTC 和当前 Task/Run 行锁核对租户、代次、Worker、状态与旧租约。已过期的租约不可续活。控制循环独立于 SDK 事件读取，原生模型的每次调用和 fallback 还会在现有 Harness interceptor 内执行 MySQL 准入核对。未获确认时封闭本地新调用与事件写入入口。 [MySQL 锁定读](https://dev.mysql.com/doc/refman/8.0/en/innodb-locking-reads.html)
- 停止通过关闭 nanobot RunStream 的既有路径完成。确认清理后，Task 进入 `cancelled` 或 `timed_out`。清理无法确认时进入 `needs_review`，并隔离该 Worker 以防其接新执行。已发送的模型或外部请求可能已生效，本地停止保留这一事实边界。 [Python Task 取消](https://docs.python.org/3.13/library/asyncio-task.html#task-cancellation)
- Relay 继续扫描排队截止和执行租约，也可记录仍有归属的 Run 的超时意图。进程失联由租约过期归类为 `needs_review`。SIGTERM 下本地完成清理时会记录 `worker_shutdown`，SIGKILL 则由 Relay 写入 `lease_expired`。待确认结果交给 Task 3.6 的恢复策略。

## 验收

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 \
  .venv/bin/python -m pytest -q backend/tests/test_task_lifecycle_integration.py
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
```

测试使用随机临时 MySQL 数据库和 Redis 进程。`AGENTCORE_REDIS_SERVER` 可指定 Redis 可执行文件。信号测试只控制自身创建的 Worker 子进程。

| 验收项 | 覆盖 |
| --- | --- |
| API 与状态机 | 同租户他人、跨租户、只读角色、旧代次与错误 Run ID。排队取消、重复取消、截止优先、已有终态。 |
| SDK 与截止 | 固定版 nanobot 实际运行慢模型。无输出时续租，显式取消与运行截止均关闭 RunStream。Relay 记录截止后等待本地清理确认。 |
| 并发与失联 | 注入数据库操作异常与无响应。验证执行停止、仍为 running 的过期租约不可续活、晚到模型准入及事件/终态写入被拒绝。 |
| 进程与清理 | 实际 SIGTERM 和 SIGKILL、失联扫描、清理卡住、隔离 Worker、保留首个停止意图。 |

### 实测结果

- 完整后端回归 **822 项通过、零跳过**，耗时 80.44 秒。生命周期、环境配置、MySQL 迁移与 Chromium 事件专项 **26 项通过**。
- 前端 **86 项通过**，其中 40 项 Node 流协议测试、46 项 Vitest 测试。生产构建、类型检查、Prettier、Ruff 和三份固定上游指纹均通过。
- 重跑 [Phase 2 基线](baselines/phase2.json)，420 个样本与 84 个分组的非耗时指标与上一版一致。全量回归记录了 3 条 ARQ 关闭 Redis 客户端时的上游弃用警告。
