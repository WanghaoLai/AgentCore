# Phase 4.3 数据生命周期管理与验收

2026-11-30 · 审查起点 `176543a` · 固定 nanobot-ai `0.4.1` · 迁移头 `0007_session_lifecycle`

## 1. 实施前审查与范围

原会话删除事务只删除 MySQL 的 Session 和 Message。nanobot 原生会话存在独立 SQLite 中，数据库中还存有原生消息、会话历史和运行检查点。原生 Session ID 与平台会话以 `agentcore:<session-id>` 关联。原启动恢复批量结算聊天 `streaming` 消息，只在单 API Worker 启动假设下安全。多进程时可能先结算仍在运行的消息，随后错误地认为会话空闲。

本阶段复用已授权的资源查询、Session 行锁、Runtime 与原生 SQLite 删除入口，增补跨进程文件锁、删除意图、故障补偿和前端重试。按用户本轮编号，人工核对属于 Phase 4.4。持久任务的状态机、重试、回执和原生组装继续使用原实现。 [项目现状](../project-status.md) · [Phase 4.1 审查](../architecture/AgentCore_Redesign_Roadmap.md) · [Phase 4.2 验收](Phase_4_2_Unified_Security_Governance.md)

## 2. 数据资源与归属

| 资源 | 实际位置与归属 | 生命周期 |
| --- | --- | --- |
| 聊天 Session、Message | MySQL `sessions` 和 `messages`，当前租户会话所有者访问，Agent/Model 归属仍按现有规则核验。 | 空闲时可请求删除。意图提交后关闭聊天、消息和编辑入口。原生清理成功后同一 SQL 事务删除二者并结算审计。 |
| 原生聊天历史 | `runtimes/private-v1/<scope>/sessions/<workspace-id>/sessions.sqlite3`，scope 由租户、Agent、用户派生。与 WAL 组成当前原生历史。 | 以 `agentcore:<session-id>` 精确清理当前识别的原生库；已归属的原生消息、历史和原生检查点由 SDK 的外键关系处理。其他会话保持。 |
| Workspace、Long-term Memory、运行 spill | 当前聊天 scope 共用 `workspace/`，含 `memory/MEMORY.md`、`memory/history.jsonl`、原生工作区状态、工具外置结果和物化 Skill。 | 保留同一 scope 的共享数据。单会话删除无法追溯已合入长期 Memory 的信息，也无法根据名称认领无会话索引的 spill。 |
| MCP 与发布 Skill | 租户级能力目录、发布 Skill、单独的知识源目录由现有治理维护。聊天用的工作区副本与租户发布文件有各自归属。 | 单会话删除与租户资源发布状态无关，均保留。 |
| Durable Task、Run、Checkpoint、Event、Outbox、ToolExecution | MySQL 任务、代次及作用域保护。Task 通过带模式的外键持有专用 durable Session；任务检查点和工具结果用于判断恢复。 | 通用会话删除拒绝所有 durable Session。Dry Run 只读分类，应用保留数据库记录。 |
| Durable 本地运行目录 | `runtimes/durable-v1/<run-scope>/`，在私有 scope 上附加 Task ID 与 Run ID。知识目录由 `TaskKnowledge.materialize` 写入该 Run 的 `knowledge-*.json`。原生 Workspace、SQLite、临时结果随 Run 分域。 | 归属通过 MySQL 已知 Task/Run 推导。活动、未结算、安全恢复和引用数据均受保护。保留期只影响查看分类。 |
| 删除审计、暂存数据 | MySQL `session_deletions` 按原 Session ID、租户、操作者和 Agent 保存，独立于业务行。文件暂存使用固定命名和受控权限。 | 审计保留请求、尝试次数、最近尝试时间、固定错误和完成时间。真实删除成功前移除可验证的旧文件，进程中断由同一请求补偿。 |

[会话模型](../../backend/app/db/schema.py) · [删除审计](../../backend/app/db/session_lifecycle.py) · [运行存储映射](../../backend/app/runtime/storage.py) · [任务表](../../backend/app/db/task_schema_v1.py) · [知识快照](../../backend/app/tasks/knowledge.py) · [原生 SQLite](../../references/nanobot/nanobot/session/sqlite_store.py)

## 3. 删除、并发与补偿

1. DELETE 校验当前有效写权限、租户和会话所有者。事务按 Session 行锁顺序检查执行模式与未完成的回复。交叉租户和他人会话返回 404，活动或 durable 会话返回 409。通过后提交 `pending` 意图，再执行文件清理。
2. 同一 Chat Session 在准备事务提交前获取会话文件锁。开始原生执行前取得工作区文件锁，核对当前 Run 的 `streaming` 回复、用户作用域和无删除意图。两条聊天入口共用此围栏。启动时只结算已失去会话锁的聊天。SQLite 读写许可延续到 Runtime 关闭；无法确认关闭时，进程在退出前持有工作区锁。原生切换标记残留期间，拒绝同一工作区的新执行，直至删除重试完成。
3. 文件清理在 SQL 事务外运行。按描述符逐层打开目录，拒绝符号链接、硬链接文件、非普通文件、意外命名和不一致的工作区标识。原 SQLite 与 WAL 按受限范围复制到私有工作区，在持锁时调用 SDK `SqliteSessionStore.delete` 精确删除目标键。对副本执行 SQLite checkpoint、压缩和完整性检查，通过带目录描述符的重命名切换，避免将 SQLite 写入可替换的原路径。备份和临时路径按固定文件规则回收。
4. 原生历史确实缺失也可结算。完成后在 SQL 事务删除目标消息和 Session、写 `completed` 审计。文件失败将意图置 `failed` 并保留数据封锁。文件切换中断后通过同一 Session 的暂存标记继续。文件已完成但数据库提交失败时，意图保持 `pending`，重复请求再次确认原生结果后完成 SQL 结算。若 HTTP 任务被取消，清理线程保留工作区锁直至实际 I/O 停止。
5. 完成或重复删除已完成会话返回 204。等待或可重试失败返回 202、固定状态和状态资源地址。所有者可查询 `GET /api/v1/sessions/{id}/deletion`，重试沿用 DELETE。前端显示「等待清理」或「清理失败」，保留重试操作并隐藏会话内容。审计和查询响应不返回文件系统路径。

[生命周期服务](../../backend/app/services/session_lifecycle.py) · [文件切换与锁](../../backend/app/runtime/lifecycle_storage.py) · [聊天执行与恢复](../../backend/app/services/chat.py) · [会话 API](../../backend/app/api/platform.py) · [会话界面](../../frontend/src/views/SessionsView.vue)

## 4. 任务保留策略与 Dry Run

`TASK_STORAGE_RETENTION_DAYS` 默认 30 天，仅用于只读报告。以 MySQL UTC 时间和 Task 结束时间计算，最多检查按创建时间排序的 500 个已登记 Run，并返回 `truncated`。Task/Run 未终结、处于 `needs_review` 或中断、Outbox 未关闭、有 started/unknown 工具回执或 Checkpoint 有 Artifact 引用时归入保护。其余按未满保留期、目录存在、目录缺失及路径不安全计数。输出也汇总会话清理状态。未登记目录不纳入删除候选；过期目录统计表示保留期观测，不授予清除权限。现阶段没有自动过期清理。 [检查入口](../../backend/app/tasks/inspection.py) · [设置](../../.env.example)

```sh
PYTHONPATH=backend .venv/bin/python -m app.tasks.inspection --storage-dry-run
```

## 5. 修改文件

| 类别 | 修改与新增 |
| --- | --- |
| SQL 与迁移 | 新增 `backend/alembic/versions/0007_session_lifecycle.py`、`backend/app/db/session_lifecycle.py`。修改 `backend/alembic/env.py` 和 `backend/app/db/async_engine.py`。 |
| Runtime、平台与检查 | 新增 `backend/app/runtime/lifecycle_storage.py`、`backend/app/services/session_lifecycle.py`。修改 `backend/app/runtime/storage.py`、`backend/app/services/chat.py`、`backend/app/services/resources.py`、`backend/app/api/platform.py`、`backend/app/main.py`、`backend/app/settings.py`、`backend/app/tasks/inspection.py`。 |
| 前端 | 修改 `frontend/src/api/index.ts`、`frontend/src/stores/workspace.ts`、`frontend/src/types/index.ts` 和 `frontend/src/views/SessionsView.vue`。 |
| 后端测试 | 新增 `backend/tests/test_session_lifecycle.py`、`backend/tests/test_session_lifecycle_mysql.py`。修改同目录 `test_database_schema.py`、`test_phase4_source_audit.py`、`test_platform_mysql.py`、`test_task_schema_mysql.py`、`test_task_submission_mysql.py`。 |
| 前端测试、配置和文档 | 修改 `frontend/tests/unit/workspace.test.ts`、`.env.example`；修改 `docs/` 下 `database.md`、`development.md`、`user-guide.md`、`phase2-source-audit.md`、`phase4-task4.1.md`、`baselines/phase2.json`，新增本报告。 |
| SDK 和删除文件 | 共 33 个交付文件（7 个新增）。SDK 源码、原补丁、依赖及危险工具限制保持。无已跟踪文件删除。 |

## 6. 验收结果

| 检查 | 结果 |
| --- | --- |
| 安全与文件 | 9 项原生 SQLite／文件专项通过。覆盖精确删除、重复删除、其他会话和共享数据保留、链接与并发替换、进程在重命名边界退出、WAL 和请求取消后的锁所有权。 |
| MySQL 专项 | 11 项通过，涵盖删除 API、活动 JSON/SSE、重启恢复、提交失败、任务 Dry Run 及迁移兼容。 |
| 后端全量 | 962 项通过，零失败、零跳过，启用真实 MySQL、独立 Redis、Chromium、受控模型和本机 OTLP。6 条 ARQ Redis 关闭接口弃用提示仍在。 |
| 前端 | 42 项 Node 协议和 59 项 Vitest 通过，类型检查、生产构建和 Prettier 通过。 |
| nanobot 和 Harness | 417 项原生回归通过，三份上游指纹和安装核验通过。420 个 Harness 样本和 84 个分组全部通过，各分组模型请求数、工具执行数和停止原因与 Phase 4.2 基线一致。 |
| 源码与迁移 | 文档链接、Ruff、差异检查与 Alembic 元数据核对通过，迁移头为 `0007_session_lifecycle`。 |

回归使用随机 MySQL 测试库、独立 Redis、Chromium、本机受控模型和 OTLP。

```sh
.venv/bin/python scripts/verify_upstreams.py --check-install
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q -ra
.venv/bin/python scripts/harness_experiments.py --output .local/harness-experiments.json
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/ruff check backend scripts
git diff --check
```

## 7. 运行边界与剩余风险

- API 进程须共享同一可信本地 `DATA_DIR`、MySQL 与可靠 POSIX `flock` 语义。升级前先排空并停止旧版写入进程，再备份与执行迁移；旧版进程未使用此文件锁。多主机、同 UID 恶意程序及远端文件系统隔离未验收。本轮迁移验证仅使用临时库。
- 当前自动清理只支持已知的 0.4.1 SQLite v6 布局和状态已知的 sidecar，单输入文件上限 128 MiB。旧 JSONL、独立备份、无法证明归属的数据和持久任务的本地目录继续保留。遇不安全布局时返回可重试失败，管理员应先核对存储状态。
- SQL 逻辑删除、文件切换和辅助文件回收不代表存储介质、MySQL binlog、系统备份、导出件或远端模型/追踪数据的物理擦除。已合入共享记忆的历史保留。清理无周期调度，挂起意图由授权所有者重试。
- 不包含 Phase 4.4 的人工核对、Phase 5 工作流或 Artifact Manager。
