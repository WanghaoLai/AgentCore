# Phase 1：本地基础平台

本阶段使用 FastAPI、SQLAlchemy 2.x 异步 ORM、asyncmy、Alembic、JWT、Argon2id，以及 Vue 3 / TypeScript / Element Plus。适用范围是单进程、本地可信开发环境。租户字段与后端归属校验已经接入，不代表生产级多租户安全隔离。

## 安装与启动

以下命令在项目根目录执行，建议 Python 3.13、Node.js 22.13 或更新的兼容版本：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements-local.lock
.venv/bin/python -m pip install --no-deps -e references/nanobot
.venv/bin/python scripts/verify_upstreams.py
```

`requirements-local.lock` 记录本次实际验证环境的完整依赖，包括开发测试工具；`requirements.txt` 保留直接运行依赖的兼容范围。SDK 必须安装仓库内的源码，不能假定 PyPI 同版本含有相同 API。参考项目指纹见 `upstream-versions.json`；这里记录的是本仓库收录快照，不能伪称为已知的上游提交。

将 `.env.example` 复制为 `.env`，填写本机已有的 `agentcore` 数据库连接。已有 `.env` 不要覆盖。为模型增加环境变量，例如 `OPENAI_API_KEY`，凭据值只存在本地环境配置中。

```sh
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini check
PYTHONPATH=backend .venv/bin/python -m app.bootstrap --generate-password
npm ci --prefix frontend
npm run build --prefix frontend
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

访问 `http://127.0.0.1:8000/app/`。首次管理员默认邮箱为 `developer@agentcore.local`，生成密码保存在 `.local/bootstrap-admin.txt`，权限为 0600。也可以使用 `--email` 和交互式输入密码。初始化工具在存在用户时拒绝覆盖；没有公共注册接口或固定默认密码。

前端开发可以另启 `npm run dev --prefix frontend`，访问 `http://127.0.0.1:5173/app/`。默认使用真实 API；`VITE_DATA_MODE=demo` 才启用演示模式，登录页也保留独立演示入口。不要在 `VITE_*` 中放密钥。

完成上述首次安装及初始化后，日常开发运行 `./start.sh` 即可同时启动前后端；停止运行 `./stop.sh` 或按 Ctrl+C。详见 [一键启动说明](development.md)。

## 首次使用

1. 登录后，在“模型配置”中添加模型。支持 OpenAI、Anthropic、DeepSeek、Qwen/dashscope、OpenRouter、Ollama 和 OpenAI Compatible/custom。
2. 凭据填写 `env:OPENAI_API_KEY` 等环境变量引用。Phase 1 尚未接入外部 secret 服务，`secret:` 引用会被拒绝。custom 必须提供服务地址；本地 Ollama 可以不提供凭据。修改环境变量后重启后端。
3. 创建 Agent 并关联模型，保存提示词；新建会话后发送消息。
4. 刷新页面可通过 HttpOnly Cookie 恢复登录，再从 MySQL 读取会话与可见消息。访问令牌不写入 localStorage/sessionStorage。

管理员可通过 OpenAPI 的 `/api/v1/users` 创建 member/viewer/admin 用户；创建 admin 需要 owner。当前没有用户管理页面、密码邮件或公开注册功能。

## 模块与职责

- `app/auth.py`：Argon2id 密码、签名/过期/签发方/受众校验、数据库身份与角色检查。
- `app/api/platform.py`：登录、个人资料、模型、Agent、会话及历史 API。
- `app/services/resources.py`：资源归属、公开 DTO、事务辅助逻辑。
- `app/services/chat.py`：会话锁、消息序号、可见消息状态与启动恢复。
- `app/runtime/configured.py`：读取已经授权的配置快照，构造项目专用配置并调用原生 SDK。
- `app/runtime/adapters/nanobot.py`：将真实 SDK 事件转换为 AgentCore 标准事件。

数据库只保存平台用户、配置、归属和过滤后的 user/assistant 消息。模型上下文、工具历史、压缩与记忆由 nanobot 原生存储管理，数据库消息不会作为另一套上下文回灌模型。

SDK 没有 `system_prompt` 构造参数。本实现把 Agent 提示词写入 SDK 支持的 `SOUL.md` 引导文件；模型、服务商、温度和 token 上限通过其真实配置字段传入。`top_p` 当前不在本 SDK 的生成参数中，平台接口不接收此参数。

每个 Agent 的运行数据位于 `.local/runtimes/<tenant UUID>/<agent UUID>/`。`config.json` 只保存 `${ENV_NAME}` 引用；工作目录是其中的 `workspace/`，会话保存在工作目录之外，符合 SDK 约束。平台串行执行原生运行并在退出时等待 SDK handle 和 bot 清理。

## API 与权限

| 接口 | 用途 | 权限 |
|---|---|---|
| POST `/auth/login` | 登录，返回令牌与当前用户 | 无需登录 |
| GET `/auth/session` | 刷新恢复身份与内存令牌 | 有效登录 |
| POST `/auth/logout` | 删除浏览器登录 Cookie | 清理本地登录 |
| GET/PATCH `/users/me` | 个人信息 | 当前用户 |
| POST `/users/me/password` | 校验原密码并更换密码 | 当前用户 |
| GET/POST `/users` | 查看/创建本租户用户 | owner/admin；admin 创建需 owner |
| PATCH `/memberships/{user_id}` | 成员角色/启用状态 | owner/admin；管理 admin 需 owner；禁止修改本人/owner |
| GET `/agents`、`/model-configs` | 配置列表 | 当前租户成员 |
| POST/PATCH/DELETE 配置接口 | 配置管理 | owner/admin |
| GET `/sessions`、`/sessions/{id}/messages` | 本人的会话与历史 | 本人 |
| POST/PATCH/DELETE 会话接口 | 创建、改名、归档、收藏、删除 | owner/admin/member，且归属本人 |
| POST `/chat`、`/chat/stream` | 真实 Agent 执行 | owner/admin/member，且归属本人 |

以上路径统一带 `/api/v1` 前缀。viewer 只读。客户端提交的角色和租户不被作为权限来源；每次请求重新验证用户、租户、成员关系的启用状态。配置 PATCH 接口使用完整编辑表单，与现有前端一致；会话 PATCH 支持部分字段。

有会话 ID 时必须校验归属；没有会话 ID 时必须给出 `agent_id`，由服务端创建会话。会话不能切换 Agent；禁用配置后禁止新运行，历史仍可读取。正在运行的会话不能重复启动、归档或删除；被引用的 Agent/模型删除返回 409。

JWT 浏览器 Cookie 为 HttpOnly、SameSite=Strict，HTTPS 时使用 Secure。Cookie 只用于 GET 恢复；所有需要身份的写请求必须携带 Bearer Header，避免 Cookie 自动携带导致写操作跨站请求。退出删除 Cookie 并清空前端内存；已签发的 Bearer 令牌在退出或更换密码后到期前仍有效，当前未实现令牌黑名单或刷新令牌体系。

## 流式持久化

短事务锁定会话，分配连续的两条消息序号，保存用户消息与 streaming 助手占位，再释放事务执行 SDK。SDK 完成且资源清理后，保存最终文本与用量，然后发送 `run.completed`。错误保存 failed；客户端断连保存 cancelled；进程异常退出留下的 streaming 记录在单进程下一次启动时标为 failed/server_shutdown。

增量输出不逐字写库；取消时保存已经过滤的部分内容。工具事件只传安全名称、平台调用 ID 与状态，不存工具参数/结果，也不向前端发送推理、原始内部消息或异常文本。精确凭据过滤覆盖已知值与跨分片情况，不是任意未知敏感信息的自动识别系统。

## 数据迁移

- `0001_initial`：新空库建表，或严格校验已有的 8 张业务表、旧版本表、约束、角色和 checksum 后接入 Alembic。
- `0002_frontend_fields`：添加 Agent 的 category/icon 与会话 starred。
- 旧的 `schema_migrations` 和冻结的 `initial_schema.py` 保留作历史基线，不参与后续增量变更。
- 旧的 `python -m app.db.migrate` 仅用于旧基线初始化/核对。升级后使用 Alembic，不能用旧工具核对新版本。

迁移不在服务启动时自动执行，不盲目 stamp、不重置已有库。MySQL DDL 隐式提交，升级前应备份；部分 DDL 失败需要核对现场后处理。初始迁移拒绝降级删除所有业务表。

## 验证

```sh
AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q
.venv/bin/ruff check backend/app backend/tests backend/alembic scripts
.venv/bin/ruff format --check backend/app backend/tests backend/alembic scripts
npm test --prefix frontend
npm run build --prefix frontend
npm run format:check --prefix frontend
# 可选：安装匹配的浏览器并执行完整 Vue → API → MySQL → SDK 验收
PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" npx --prefix frontend playwright install chromium --only-shell
PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 .venv/bin/python -m pytest backend/tests/test_platform_mysql.py -q
```

MySQL 测试只创建、删除随机 `agentcore_test_<UUID>` 测试库，不重置 agentcore。未设置开关时会跳过需要数据库的测试。真实 SDK 测试通过本地受控 OpenAI Compatible HTTP 端点执行真实 SDK、配置解析、流式处理及原生会话续聊；它验证接口和集成行为，不代表外部模型账号、网络及效果已经验收。

## 当前边界

仅支持本地单 worker；多 worker 启动恢复与运行互斥尚无分布式协调。文件系统按 Agent 分目录，不能宣称操作系统级沙箱或生产级租户隔离。Shell、CLI Apps、文件、Web、图像工具及 MCP 在平台生成配置中默认关闭；SDK 原生的部分会话/运行辅助工具仍由其装配。没有新增调度器、任务系统或多 Agent 编排。SDK 默认会记录完整用户文本和回复，平台运行器关闭 nanobot 的默认日志输出，避免原始内容及凭据写入控制台。

平台消息与 SDK 会话属于两个存储，无法使用一个 MySQL 事务同时提交。进程崩溃或最终数据库写入失败可能需要人工核对；下一次启动会恢复悬挂状态。删除平台会话不会自动擦除 SDK 原生历史，当前未实现完整数据销毁或保留策略。
