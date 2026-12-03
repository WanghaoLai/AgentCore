# MySQL 数据库设计

当前版本要求 `0010_step_checkpoint`。0010 扩展现有工作流元数据与步骤表，新增恢复协议版本、步骤摘要、事件锚点和来源。历史记录保留原有语义。 [Phase 5.3 迁移与验收](phase5/Phase_5_3_Step_Checkpoint_and_Recovery.md) 0009 为持久任务新增工作流配置、步骤记录和预算预留三张表，沿用原任务和租约。0008 为持久任务新增人工核对决定表。0007 新增独立的会话删除意图与审计表。0006 增加持久化任务数据契约，包括六张任务表和会话执行模式。0003–0005 的模型凭据和消息安全错误码继续有效。 [Phase 5.2 迁移与验收](phase5/Phase_5_2_Durable_Workflow_Integration.md) · [Phase 4.4 验收](phase4/Phase_4_4_Task_Review_Management.md) · [Task 3.2 验收](phase3-task3.2.md) · [模型配置](model-configuration.md) · [Phase 2 迁移记录](phase2-convergence.md)


当前使用 MySQL（最低 8.0.16）、SQLAlchemy 2.x、asyncmy 与 Alembic。连接现有 `agentcore` 数据库，不自动创建或重置业务库。安装和完整操作见 [Phase 1 文档](phase1.md)。

## 连接与迁移

根目录 `.env` 保存 DB_HOST、DB_PORT、DB_USER、DB_PASSWORD、DB_DATABASE，已被 Git 忽略。API 使用异步 Engine/AsyncSession，连接为 UTC，开启严格模式与外键检查；启动验证连接，关闭释放连接池。未配置数据库时平台业务接口返回 503，健康接口仍可访问。

```sh
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini current
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini check
```

`0001_initial` 核对旧结构及 checksum 后接入已有库，也支持初始化空库。`0002_frontend_fields` 增加前端展示字段，`0003_model_credentials` 增加个人凭据及归属，`0004_harness_stop_reasons` 和 `0005_loop_stop_reason` 扩展消息错误码 CHECK。`0006_durable_tasks` 给旧会话设置默认执行模式 `chat`，保留已有消息和凭据。`0007_session_lifecycle` 保存会话删除意图、尝试计数和最终状态。`0008_task_review` 追加记录已受理的人工关闭和安全重试。`0009_task_workflow` 保存工作流运行事实，存在相关记录时拒绝降级。`0010_step_checkpoint` 在原表保留步骤证据和来源外键，有恢复协议的记录存在时拒绝降级。当前共有 20 张业务表，`schema_migrations` 和 `alembic_version` 记录迁移版本。

升级前停止业务写入、备份数据库与凭据加密主密钥，并在随机测试库验证还原。备份不得提交 Git。启用数据库后，应用启动要求迁移到当前版本。0004/0005 发现对应停止记录时拒绝降级，0006 发现 durable 会话或任务记录时拒绝删除新增结构。0008 已存在核对记录时拒绝降级。

冻结的 `app/db/initial_schema.py`、旧 SQL 与 `app/db/migrate.py` 只描述初始版本。升级后运行 `alembic check` 核对当前 ORM。迁移由命名锁串行执行。MySQL DDL 会隐式提交。0006 能续接已创建的表并补齐索引。发现现有列名、约束归属或索引定义与迁移不符时，应检查现场再继续。 [MySQL DDL 隐式提交](https://dev.mysql.com/doc/refman/8.0/en/implicit-commit.html)

## 表与关系

```mermaid
erDiagram
    users ||--o{ memberships : joins
    tenants ||--o{ memberships : contains
    roles ||--o{ memberships : grants
    tenants ||--o{ model_configs : configures
    tenants ||--o{ agents : owns
    model_configs o|--o{ agents : selects
    memberships ||--o{ sessions : owns
    agents ||--o{ sessions : serves
    sessions ||--o{ messages : contains
    sessions ||--o| tasks : owns
    tasks ||--|{ task_runs : attempts
    task_runs ||--o{ task_events : emits
    task_events ||--o{ task_checkpoints : anchors
    task_runs ||--|| task_outbox : dispatches
    task_runs ||--o{ tool_executions : records
    task_runs ||--o| task_reviews : reviewed_by
```

| 表 | 主要字段与用途 |
| --- | --- |
| users | email、display_name、password_hash、status、last_login_at；邮箱全局唯一，密码使用 Argon2id |
| roles | owner/admin/member/viewer 全局角色字典 |
| tenants | slug、name、status；平台空间信息 |
| memberships | tenant_id/user_id 联合主键、role_code、status；用户与空间的角色关系 |
| model_configs | name、provider、model、base_url、credential_ref、temperature、top_p、max_tokens、is_enabled；只存凭据引用 |
| agents | name、description、category、icon、runtime、model_config_id、system_prompt、is_enabled |
| sessions | user_id、tenant_id、agent_id、title、status、execution_mode、starred、next_message_sequence、last_message_at |
| messages | session_id、tenant_id、run_id、sequence、role、content、status、token 统计、error_code、finished_at |
| tasks | 请求归属、加密输入、配置引用、状态、总截止、当前代次与事件游标 |
| task_runs | 单次执行代次、前序 Run、领取归属、租约、截止与结束原因 |
| task_events | 每 Task 单调序号、所属 Run、类型、版本与公开状态数据 |
| task_checkpoints | 关联同一 Run 的已持久化事件、配置摘要与可选私有制品引用 |
| task_outbox | 每代一条，保存投递序号、投递状态与 Relay 领取字段 |
| tool_executions | 单次调用凭据、效果状态、可选下游操作键及操作认领引用 |
| session_deletions | 会话删除意图、尝试计数与完成状态 |
| task_reviews | 源 Run 的租户、任务与代次，操作者、决定、结果状态与记录时间 |

实体 ID 使用 UUID CHAR(36)/ascii_bin；角色以 code 为主键。业务表使用 InnoDB、utf8mb4_unicode_ci、DATETIME(6)，时间解释为 UTC。MySQL 未提供 INSERT RETURNING，异步 ORM 在 awaited flush 中主动读取服务器默认字段，避免序列化时隐式 IO。

Agent 与模型、会话与 Agent/成员、消息与会话使用包含 tenant_id 的复合外键。外键使用 RESTRICT，平台服务检查归属、成员状态和角色。会话仅允许本人访问，配置管理限 owner/admin。这些是本地平台的应用层检查，不代表生产级隔离。

`model_config_id` 可空，用于保存尚未配置完成的 Agent；执行和新建会话要求关联有效模型。`top_p` 保留在原结构中，但当前 SDK 生成参数尚未支持，API 不接收它。credential_ref 的数据库旧约束容许 env:/secret:，当前应用仅解析 env:，外部密钥服务留待后续实现。

## 消息持久化与 SDK 边界

MySQL 保存平台会话归属与过滤后的用户可见消息。nanobot 原生存储继续保存模型上下文、内部历史、压缩状态和记忆。前端读取 MySQL 历史，不把这份历史再次作为模型输入。

短事务内锁住会话行，再通过当前读检查活跃消息，分配两条连续序号并推进 next_message_sequence。不能使用未加锁的 MAX(sequence)+1。事务提交后调用 Runtime；完成、失败和取消各自更新助手消息终态，不逐 token 写库。

- role 仅 user/assistant；不保存 system、tool、reasoning 或原始 SDK metadata。
- `(tenant_id,session_id,sequence)` 唯一且序号为正。
- `(tenant_id,session_id,run_id,role)` 唯一，避免同次运行重复写入。
- status 为 streaming/completed/failed/cancelled；用户消息必须 completed。
- streaming 没有 finished_at，终态必须有 finished_at。
- token 数非负；total_tokens 不小于已知输入输出之和。
- error_code 仅 agent_execution_failed、client_disconnected、server_shutdown，不保存原始异常。

聊天 API 启动时仅把聊天会话遗留的 streaming 标记为 failed/server_shutdown。持久化任务使用 Relay 检测过期排队与执行租约。双存储没有跨系统事务，进程异常可能导致 SDK 历史与可见消息需要人工核对。删除平台会话不自动擦除 SDK 原生存储。

## 验证

```sh
AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q
```

测试只创建、删除随机 `agentcore_test_<UUID>` 临时库，不清空 agentcore。覆盖外键、状态检查、迁移接入、异步入口、认证与权限、CRUD、流式落库、取消与恢复，以及真实 SDK/受控模型续聊。
