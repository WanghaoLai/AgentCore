# Task 3.6 · Checkpoint 与安全恢复

## MySQL 持久化边界

复用迁移 `0006_durable_tasks` 中的 `task_checkpoints`。每条记录通过外键绑定同一个租户、Task、Run、代次和任务事件序号。Checkpoint v1 存储配置摘要，`ordinal` 使用所锚定的事件序号。任务详情仅展示每个 Run 的 `kind`、`schema_version`、`event_id` 和 `created_at`。

| Checkpoint | 同事务写入的内容 | 锚定事件 |
| --- | --- | --- |
| `input_ready` | 加密输入对应的 Run、投递 Outbox 和初始消息，或新代次的 Run、Outbox 和恢复后的消息状态 | `task.submitted` / `task.retry_queued` |
| `external_start_possible` | 有效 Worker 设置准入标记后提交，再进入 SDK；该代次的重复准入请求被拒绝 | `task.claimed` |
| `result_committed` | Task、Run 终态、最终会话消息和会话更新时间 | `task.succeeded` |

## 纳入自动恢复的条件

1. Relay 发现已领取的 Run 租约过期。锁定 Task 和当前 Run 后，将该 Run 标记为 `interrupted`，并记录 `task.needs_review`。
2. 仅有一个受支持的 `input_ready` Checkpoint，且作用域、配置摘要和事件锚点有效。当前代次的事件必须只含入队、领取及中断。出现外部准入标记、附加 Checkpoint、工具执行凭据、取消或超时意图时保留 `needs_review`。
3. 使用同一套 Worker 输入解析验证当前写权限、Agent、模型配置、模型凭据、Harness 配置和原始密文。检查 Run 及 Task 截止时间和剩余代次。新提交默认最多两代，`TASK_MAX_RUNS` 可设为 1 至 5，配置随提交写入 MySQL。
4. 验证通过后，在记录旧 Run 中断的事务中创建新 Run、`input_ready`、`task.retry_queued` 和 Outbox。同时将原会话里的同一条助手消息恢复为流式状态。旧 Run 留在历史中。Redis 送达后，Worker 领取新代次，并在准入前重新核验配置和权限。此时输入已不兼容，后继 Run 进入 `needs_review`，原因是 `checkpoint_unavailable`。

旧任务仍可读取和执行。旧代次缺少有效 `input_ready` 时，Relay 保留中断供核对。当前自动恢复入口是租约过期扫描。收到退出信号后的 Worker 主动中断走既有 `needs_review` 流程。

## nanobot 原生行为

固定版 nanobot 自行持久化 SQLite Checkpoint 和会话。会话落盘时，AgentCore 订阅 SDK 的 `runtime.on_session_turn_persisted()`，按当前会话与执行代次记录可选的 `task.native_turn_persisted` 观测事件。该事件可早于文本缓冲提交，数据仅包含平台状态。写入观测事件失败时，Worker 仍按最终结果的 MySQL 事务判断成功。

越过外部准入边界后，Worker 可能已经发出模型请求或产生结果。SQLite 文件完好、缺失或损坏均保留相同的人工核对状态。此前已经写入 SQLite 的最终结果也遵循这条规则。平台自动恢复只使用可验证的原始输入，在新 Run 的独立目录中启动 SDK，每次执行分别保存本地会话。

## 故障注入与验收

| 场景 | 预期 |
| --- | --- |
| 领取后、外部准入前杀死真实 Worker 子进程 | 并发 Relay 只创建一个后继 Run。旧消息无法领取。真实 Redis 与 ARQ 投递后模型调用一次，保留旧目录且仅更新原助手消息。 |
| 固定版 SDK 写入 SQLite `final_response` Checkpoint 后杀死 Worker | SQLite 保留 Checkpoint，MySQL 记录 `needs_review`，没有后继代次。 |
| SQLite 会话最终结果写入后、MySQL 结果提交前杀死 Worker | 原生事件可回放，平台成功事件、结果 Checkpoint 和最终消息一起回滚。 |
| SQLite 文件缺失或损坏 | 保持和同一故障边界下相同的恢复决策。 |
| Checkpoint 缺失、版本或锚点错误、摘要不符、输入损坏或配置变更 | 旧 Run 中断后保留 `needs_review`。 |
| 截止时间、代次上限、取消意图或冗余外部准入证据 | 保留 `needs_review`。 |
| 后继已排队但未开始时模型变更 | Worker 在准入前中断后继 Run。 |
| 创建后继时 MySQL 事务中断 | 保留可重新扫描的旧租约，后续一次扫描提交中断与后继。 |
| 准入事务回滚或提交 ACK 丢失后重复请求 | 回滚撤销标记与 Checkpoint；已提交准入拒绝同代次重复请求。 |
| 前端收到跨代次或原生会话落盘事件 | 继续读取至任务终态，按 SSE 事件 ID 去重及重连。 |

在已配置测试 MySQL、专用 Redis 和本地 Playwright 浏览器的环境执行以下命令。

```bash
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
```

测试用模型 Provider 是确定性夹具。Agent Loop、RunStream、会话与 SQLite 使用仓库中固定的 nanobot 实现。开发环境与部署方法见 [开发指南](development.md)。

本次全量验证启用了 MySQL、Redis 与 Chromium，后端 840 项全部通过。前端 87 项通过，生产构建和格式检查通过。Phase 2 的 420 个样本与 84 组功能指标与原基线一致，三份上游源码指纹核验通过。ARQ 在 Test Worker 关闭时产生 4 条上游 Redis 客户端弃用提示。
