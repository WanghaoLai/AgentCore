# MySQL 数据库设计

数据库：`agentcore`。首版包含图片建议的 8 张业务表和 1 张技术版本表 `schema_migrations`，不建立任务调度、审计、评测或独立运行记录表。

## 连接与初始化

运行时使用 SQLAlchemy 2 + PyMySQL。复制项目根目录 `.env.example` 为 `.env` 并填入连接信息；`.env` 已被 Git 忽略。配置优先级为进程环境变量、`backend/.env`、项目根目录 `.env`。支持 `DB_*` 和对应的 `MYSQL_*` 名称，建议使用模板中的 `DB_*`。

```sh
python -m pip install -r backend/requirements-dev.txt
PYTHONPATH=backend python -m app.db.migrate --apply
PYTHONPATH=backend python -m app.db.migrate --verify
```

目标必须为已存在的 `agentcore` 数据库，MySQL 版本不低于 8.0.16。初始化工具先核对库名、版本和空库状态，持有数据库级命名锁，再创建表、验证约束并写入角色定义和版本校验和。已初始化的库再次执行只验证，不修改数据。未知非空库、结构漂移、校验和不符均拒绝执行。

完整 SQL 位于 `backend/migrations/0001_initial.sql`，从模型生成，可通过 `--export-sql` 重新导出。优先使用上述命令，以获得目标检查、并发锁和结构校验。手工 SQL 只适用于同一个空库，不能当作增量升级脚本执行。

MySQL DDL 会隐式提交，创建途中失败不能靠事务回滚。工具不会自动删除已经创建的表；遇到失败应先检查现有结构。本版本只提供首次建表与验证，后续结构升级应新增显式迁移，不覆盖已有表或直接修改线上结构。

FastAPI 启动时会验证连接、建立连接池与 `app.state.db_sessions`，关闭时释放连接池；启动不会自动建表。`GET /health/db` 检查数据库连接，成功返回 `{"status":"ok","database":"agentcore"}`，失败返回脱敏的 503。现有 `/health` 保持原行为。

没有配置 `DB_USER`，或设置 `DB_ENABLED=false` 时数据库功能关闭，原有聊天接口仍可使用。启用并配置连接后，连接失败会阻止服务启动。同步数据库操作通过 FastAPI 同步依赖或工作线程执行，避免在异步 SSE 路径中阻塞事件循环。`app.db.engine.get_db` 提供会话依赖；业务服务显式提交事务，失败回滚并关闭会话。

## 关系与隔离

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
```

业务实体 ID 使用应用生成的 UUID，保存为 `CHAR(36) CHARACTER SET ascii COLLATE ascii_bin`，兼容现有 SSE 的 UUID 字符串。`roles` 用稳定的 `code` 作主键，`memberships` 用 `(tenant_id, user_id)` 作联合主键。

所有业务表使用 InnoDB、`utf8mb4_unicode_ci` 和 `DATETIME(6)`。连接会话设为 UTC、严格模式且开启外键检查；时间字段统一解释为 UTC。8 张业务表均有 `created_at`、`updated_at`。创建时间由数据库填入，更新时间由 `ON UPDATE CURRENT_TIMESTAMP(6)` 维护。

`agents → model_configs`、`sessions → agents/memberships`、`messages → sessions` 使用包含 `tenant_id` 的复合外键。被引用端都有匹配的主键或唯一键，因此数据库可拒绝跨租户关联。外键使用 `RESTRICT`，避免误删用户、Agent 或会话时级联清空历史。业务停用、成员退出和会话归档使用状态字段。

外键确保引用存在且租户一致；用户是否登录、成员是否有效、角色是否有权限、租户或 Agent 是否启用，仍由业务服务验证。首版一个成员在每个租户只有一个角色；允许用户加入多个租户，不限制租户拥有多个所有者。

## 表与字段

以下表默认都有前述时间字段；除 `roles`、`memberships` 外，都有 UUID 主键 `id`。

| 表 | 主要字段 | 约束和索引 |
| --- | --- | --- |
| `users` | `email`、`display_name`、可空 `password_hash`、`status`、`last_login_at` | 邮箱全局唯一且不区分大小写；状态 `active/disabled`；只允许保存密码哈希，初始化不创建账号 |
| `roles` | `code`、`name`、`description` | 全局角色字典，初始化 `owner/admin/member/viewer`；角色定义不等于已实现权限校验 |
| `tenants` | `slug`、`name`、`status` | `slug` 全局唯一；状态 `active/suspended` |
| `memberships` | `tenant_id`、`user_id`、`role_code`、`status` | 联合主键防止重复入租；角色、租户和用户外键；`(user_id,status)` 支持列出用户所属租户；状态 `active/inactive` |
| `model_configs` | `tenant_id`、`name`、`provider`、`model`、`base_url`、`credential_ref`、`temperature`、`top_p`、`max_tokens`、`is_enabled` | 租户内名称唯一；温度 0–2、top_p 0–1、max_tokens 正数；凭据引用仅允许 `env:` 或 `secret:` 前缀 |
| `agents` | `tenant_id`、`name`、`description`、`runtime`、`model_config_id`、`system_prompt`、`is_enabled` | 租户内名称唯一；runtime 默认 `nanobot`；模型配置可空，代表沿用运行时默认配置；内部 prompt 不能作为聊天消息返回 |
| `sessions` | `tenant_id`、`user_id`、`agent_id`、`title`、`status`、`next_message_sequence`、`last_message_at` | 会话拥有者必须属于对应租户；状态 `active/archived`；拥有者、状态、最后消息时间的组合索引支持会话列表 |
| `messages` | `tenant_id`、`session_id`、`run_id`、`sequence`、`role`、`content`、`status`、token 统计、`stop_reason`、`error_code`、`finished_at` | 用户可见消息，详见下文；`content` 使用 LONGTEXT 支持长回复与完整 Unicode |
| `schema_migrations` | `version`、`checksum`、`applied_at` | 技术表；记录 `0001_initial` 和定义的 SHA-256 校验和 |

`model_configs` 不提供 API key、工具凭据或任意参数 JSON 字段，避免把秘密混入配置。实际值保存在环境变量或外部密钥服务，表中示例为 `env:MODEL_API_KEY` 或 `secret:provider/team-a`。`secret:` 仅为引用约定，本次未增加密钥服务解析器；`base_url` 也不应包含密码或访问令牌。

## 与 SSE 消息的对应关系

`sessions.id` 对应 SSE 的 `session_id`，`messages.run_id` 对应 SSE 的 `run_id`。同一次运行的用户消息和 assistant 消息共享运行 ID，无需单独创建 runs 表。

- `role` 只允许 `user/assistant`，拒绝 `system`、`tool` 等内部消息角色。
- `(tenant_id,session_id,sequence)` 唯一且序号为正数，用于稳定排序；`(tenant_id,session_id,run_id,role)` 唯一，防止同次运行重复写入同类消息。
- `status` 允许 `streaming/completed/failed/cancelled`；用户消息必须为 `completed`。
- `streaming` 必须没有 `finished_at`；其余状态必须写入结束时间。
- token 数非负且可空；有 `total_tokens` 时，不能小于已知输入与输出 token 之和。
- `error_code` 只允许终止失败/取消时的 `agent_execution_failed/client_disconnected/server_shutdown`，不保存原始异常信息。
- `content` 只写入经过现有运行时过滤的可见文本，不保存推理、工具参数/结果、内部 metadata 或原始 SDK 消息。数据库约束限制字段和状态，文本脱敏仍由应用负责。

后续聊天落库时，应在事务内锁定对应 `sessions` 行，分配并推进 `next_message_sequence`，插入消息，同时更新 `last_message_at`。不能用未加锁的 `MAX(sequence)+1`。assistant 的流式状态在正常完成、运行失败或客户端取消时应转为相应终止状态，并填入 `finished_at`；没有必要为每个 token 单独插一条消息。

本次完成表结构、连接层和建表验证；没有给现有匿名聊天接口自动绑定虚构用户或默认租户，也没有增加注册登录、权限管理或聊天写库逻辑。接入业务持久化前，需要明确请求身份与租户上下文，并检查会话访问权限。nanobot 的内部会话数据仍按其既有方式管理。

## 测试

```sh
# 完整后端测试，包含真实 MySQL 约束测试和 SSE HTTP 测试
AGENTCORE_MYSQL_TEST=1 python -m pytest -q
npm test --prefix frontend
python -m ruff check backend/app backend/tests
python -m ruff format --check backend/app backend/tests
```

真实数据库测试使用自动生成的 `agentcore_test_<UUID>` 临时库并在结束后清理；需有创建/删除测试库的权限，不清空或修改 `agentcore` 业务数据。未设置测试开关时，这部分测试明确跳过；常规单元测试不依赖 MySQL。实际建表后还应执行 `--verify` 校验目标库。

设计依据：[MySQL 复合外键与唯一键要求](https://dev.mysql.com/doc/refman/8.4/en/create-table-foreign-keys.html)、[MySQL CHECK 约束](https://dev.mysql.com/doc/refman/8.4/en/create-table-check-constraints.html)、[SQLAlchemy MySQL 方言](https://docs.sqlalchemy.org/en/20/dialects/mysql.html)。
