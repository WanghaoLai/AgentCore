# Task 3.3 · 任务提交、可靠投递与独立 Worker

沿用 [Task 3.2 数据契约](phase3-task3.2.md) 与迁移 `0006_durable_tasks`。本阶段打开从 HTTP 提交到独立 Worker 落库的链路，复用现有 Harness、Runtime Adapter 和 nanobot RunStream。Durable 试运行只执行模型，接入现有 Harness 预算。受管 MCP、Skill、工具注册、原生命令与子 Agent 均不向该路径开放。

## 提交与查询

- `POST /api/v1/tasks` 接收 `agent_id`、最长 20,000 字符的 `message`，要求 Bearer 鉴权、写权限与 `Idempotency-Key`。提交后返回 HTTP 202 和 `Location`，其中包含 Task 的查询地址。同一租户和用户以同一键重试等价请求时返回同一个 Task，键与不同输入组合时返回 409。
- `GET /api/v1/tasks/{task_id}` 提供归属校验后的状态、当前代次、Run 摘要及最后事件序号。任务对应的受保护会话可从 `GET /api/v1/sessions/{session_id}/messages` 读取最终回答。旧聊天列表只列聊天会话，旧发送与物理删除入口拒绝任务会话。
- Task、首代 Run、会话、消息、初始事件和 outbox 同事务提交。请求正文以绑定租户、用户、Task 和用途的 AES-GCM 保存，会话只存脱敏消息。配置引用、版本和摘要供 Worker 重验，Redis 只传协议版本、租户、Task 和代次。

## 投递与执行

- 独立 Relay 用 MySQL 行锁领取到期待投递记录，释放锁后调用 ARQ。发送失败保留原传输 ID 并退避。Relay 在 enqueue 之后退出时，认领过期后沿用同一传输 ID。收到 Redis 确认但 MySQL 仍显示排队时，核查到期后换传输序号再次投递。对已经领取或关闭的记录，迟到确认通过认领令牌失效。
- Redis job 采用经过验证的 JSON，使用专用队列名和有限 TTL。ARQ 的业务重试及结果存储关闭，MySQL 的代次和状态决定能否执行。独立 Worker 每个进程只领取一条并发任务，可部署多进程竞争领取。
- Worker 在接触模型前检查成员资格、Agent、模型、凭据和配置摘要，提交外部调用边界后才消费 RunStream。原生会话与工作区按 Run 隔离。结束后，Task / Run 终态、事件、用量与助手消息同一事务落库。
- 初始租约覆盖整个有界执行和清理窗口。Relay 可在 Redis 不可用时收尾过期排队，或把失去执行租约的 Run 移到 `needs_review`。每个 Task 首版只有一次执行尝试。增量事件回放留到 Task 3.4，运行中控制与心跳留到 Task 3.5，安全恢复和工具凭据留到 Task 3.6–3.7。

## 本地运行

安装 [固定依赖](../backend/requirements-local.lock)，准备迁移后的 MySQL 和专用 Redis。验证版本为 Python 3.13.12、ARQ 0.28.0、redis-py 5.3.1 和 Redis Server 7.4.12。生产环境可通过 `TASK_REDIS_URL` 配置私有连接地址，通过 `TASK_QUEUE_NAME` 使同一部署的 Relay 与 Worker 使用同一个队列。多进程、跨主机运行时，API 和 Worker 必须共享签名密钥、凭据加密密钥及模型凭据配置。首次在本机使用自动生成的密钥时，先启动 API 让密钥写入磁盘。 [ARQ 队列文档](https://arq-docs.helpmanual.io/) · [Redis 7.4.12 发布](https://github.com/redis/redis/releases/tag/7.4.12)

```sh
./start.sh --with-tasks
```

一键模式会在 API 启动后另外启动 Relay 和 Worker，日志分别写入 `.local/dev/task-relay.log` 与 `.local/dev/task-worker.log`。分开运行时，在相同的环境配置下启用 `DURABLE_TASKS_ENABLED=true`，正常启动 API，并于两个进程运行下面的模块。

```sh
PYTHONPATH=backend .venv/bin/python -m app.tasks.dispatch
PYTHONPATH=backend .venv/bin/python -m app.tasks.worker
```

## 验收

真实 Redis 测试仅启动并停止测试拥有的子进程，使用临时 Unix socket 和随机 MySQL 库。设置 `AGENTCORE_REDIS_SERVER` 为可执行文件的绝对路径，也可将 `redis-server` 加入 PATH。

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 \
  .venv/bin/python -m pytest -q backend/tests/test_task_submission_mysql.py \
  backend/tests/test_task_delivery_integration.py backend/tests/test_dev_launcher.py
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
```

| 验收项 | 证据 |
| --- | --- |
| 提交 | 并发重复 POST 产生一条 Task 和一对消息。数据库提交应答丢失后，用同一键找回结果。跨用户、跨租户和只读角色受限。 |
| 投递 | Redis 不可用和重启丢队列时仍从 MySQL 恢复排队。真实子进程在 enqueue 前后收到 SIGKILL 后，认领过期可重投。 |
| Worker | 两个 ARQ Worker 消费重复消息时只执行一次固定版 SDK，模型侧工具列表为空。真实 Worker 子进程在 Redis 离线时启动，Redis 恢复后执行并响应 SIGTERM。成员撤权、过期排队、过期租约及非法队列数据均有测试。 |
| 输出 | 校验原始输入密文、脱敏消息、事件顺序、用量及 outbox 关闭。API 启动恢复保留待执行的任务助手消息。 |

### 实测结果

- 完整后端回归 **806 项通过、零跳过**，耗时 65.57 秒。真实 Redis/MySQL/启动器专项 23 项通过，使用固定版 nanobot 和受控模型响应。
- 前端 **75 项通过**。生产构建、类型检查、Prettier、Ruff、依赖完整性和三份上游源码指纹均通过。Alembic 唯一迁移头为 `0006_durable_tasks`。
- 按仓库要求重跑 [Phase 2 基线](baselines/phase2.json)。420 个样本与 84 个分组的非耗时指标与上一版一致。
- ARQ 0.28.0 在 Worker 关闭路径调用 redis-py 的 `close()`，测试记录了 3 条弃用警告。 [ARQ 关闭实现](https://github.com/python-arq/arq/blob/v0.28.0/arq/worker.py#L868-L878)
