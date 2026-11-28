# Task 3.4 · 持久化事件与 SSE 重连

基于 [Task 3.2 状态契约](phase3-task3.2.md) 和 [Task 3.3 异步执行链路](phase3-task3.3.md)。沿用 MySQL 迁移 `0006_durable_tasks`。

## 写入与追尾

- Worker 消费现有 nanobot RunStream，在写入 MySQL 前再次过滤已知密钥，包括横跨增量的密钥。短增量最多等待约 200 毫秒便尝试提交，等待下一个 SDK 事件期间也可以刷入。事件正文只保存脱敏文本，SQL 写入前按 Task 和 Run 校验代次、归属、状态、执行截止及租约。
- 任务生命周期继续使用已有事务事件。客户端只有在任务成功状态和最终助手消息提交后才会收到成功终态。实时增量用于逐步显示，成功后的完整回答以会话消息为准。
- SSE 在每个短数据库事务里读取一致的任务游标和事件页，关闭数据库会话后才发给客户端。历史回放和实时追尾使用同一游标，无需 Redis 发布订阅。断开 HTTP 流只释放读侧。活跃订阅会重复校验成员、用户和租户状态，并受 JWT 有效期及连接时长限制。
- 浏览器客户端按十进制 ID 去重，自动重连只发送 GET。服务端发现裁剪过的前缀会返回 410，本阶段提供检测及客户端错误契约。旧聊天仍使用其原有的 POST 流协议。 [SSE 请求与响应格式](streaming.md)

## 验收

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  .venv/bin/python -m pytest -q backend/tests/test_task_events.py \
  backend/tests/test_task_delivery_integration.py backend/tests/test_stream_api.py \
  backend/tests/test_stream_e2e.py
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
```

Redis 测试使用 `AGENTCORE_REDIS_SERVER` 指定的可执行文件，或 PATH 中的 `redis-server`。测试进程使用自己的临时 socket 和数据库。

| 验收 | 观察结果 |
| --- | --- |
| 浏览器断线与恢复 | 真 Chromium 在首段文本后断开，Worker 仍运行。重连读取断开期间提交的文本，再收到后续实时文本。最后一帧提交后可读取最终助手消息。 |
| 持久化与提交顺序 | 真 MySQL 验证分页内外的连续序号、过期或非当前执行者写入拒绝。用事务闸门暂停终态提交，读侧只见已提交进度。 |
| 隔离与隐私 | 跨租户与同租户他人请求返回 404，撤销成员后关闭订阅。测试覆盖过期 JWT、空闲心跳、已释放数据库连接，以及分片凭据、推理和工具参数的过滤。 |
| 客户端协议 | Node 测试覆盖逐字节 UTF-8、自动重连和去重、超出 JavaScript 安全整数的游标、无效或已裁剪游标、认证失败、退避中止。 |

### 实测结果

- 完整后端回归 **810 项通过、零跳过**，耗时 70.25 秒。事件、真实 Redis/MySQL 与旧 SSE 专项 30 项通过，包含真实 Chromium 断线重连。
- 前端 **85 项通过**，其中 40 项 Node 流协议测试、45 项 Vitest 测试。生产构建、类型检查、Prettier、Ruff 和固定上游源码指纹均通过。
- 重跑 [Phase 2 基线](baselines/phase2.json)，420 个样本、84 个分组的非耗时指标与上一版一致。全量回归保留 ARQ 关闭 Redis 客户端时产生的 3 条上游弃用警告。
