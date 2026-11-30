# 一键启动前后端

适用 macOS / Linux 本地开发。前端使用 Vite，后端使用项目 `.venv` 中的 Uvicorn。所有服务仅绑定 `127.0.0.1`。

## 首次准备

先按 [Phase 1 文档](phase1.md) 安装 Python/前端依赖、配置 `.env`、启动 MySQL、执行 Alembic 迁移并初始化管理员。脚本不会安装依赖、修改 `.env`、启动 MySQL、建表、迁移或重置账号。

要求项目根目录 `.venv/bin/python` 可用、Python 依赖完整、Node.js 22.13+、npm 及 `frontend/node_modules` 已安装。

`.env.example` 与本地 `.env` 同步配置项和说明；已有数据库连接、凭据及功能开关保留本地值，模板中的凭据留空，不把真实值反向复制到 Git。新增模板项使用示例默认值补齐，配置变更须重启才生效。`LANGFUSE_TRACING_ENVIRONMENT` 是 Langfuse SDK 的部署标签，由后端启动时加载到环境；它与平台的 `OBSERVABILITY_ENABLED` 开关分别控制标签和观测启用。模板解析及安全默认值可通过 `.venv/bin/python -m pytest -q backend/tests/test_env_example.py` 检查。

## 日常使用

项目根目录执行：

```sh
./start.sh
```

- 前端：`http://127.0.0.1:5173/app/`
- 后端 API 文档：`http://127.0.0.1:8000/docs`
- 默认真实 API 模式，前端代理自动指向本次启动的后端。
- 前端自带热更新；后端默认单进程，添加 `--reload` 可开启代码热重载。
- 终端保持运行；按 Ctrl+C 同时停止前后端。关闭终端前建议主动停止。

从其他目录也可以通过脚本的绝对路径启动，脚本会自动定位工程目录。macOS 可双击根目录的 `start.command`，它会在终端运行相同脚本；双击 `stop.command` 可停止这一实例。

另开终端停止：

```sh
./stop.sh
```

停止操作幂等，只清理本项目启动器创建的服务进程组。停止脚本通过当前实例标识发送停止请求，不按端口杀进程，也不根据残留 PID 文件发送信号。未使用启动器启动的服务需要在其原终端自行停止。

## 端口与热重载

```sh
./start.sh --backend-port 8001 --frontend-port 5174 --reload
```

前后端端口不能相同。端口被占用时脚本明确报错，不抢占已有服务或让 Vite 静默选择其他端口。修改后端端口时会同时设置前端代理目标；启动器固定本次前端为 API 模式，不修改任何环境文件。

后端代码热重载会重启 Runtime，正在执行的对话可能中断。MySQL 仍是单 worker 的本地开发模式。

## 日志与失败处理

- 后端日志：`.local/dev/backend.log`
- 前端日志：`.local/dev/frontend.log`
- 日志追加保存，权限为 0600，整个 `.local/` 被 Git 忽略。
- 每个服务最多等待 45 秒启动，前端就绪后额外验证 `/health` 代理。
- 启动中失败或某个服务异常退出时，启动器清理本次启动的其他服务，返回非零退出码。
- 停止时先关闭应用进程，再关闭由启动器启动的 Redis。每个阶段先发送 SIGTERM 并等待最多 10 秒，必要时清理仍留在本次进程组的子进程。
- 重复启动由文件锁拦截；正常退出后清除实例状态。

可另开终端查看日志：

```sh
tail -f .local/dev/backend.log .local/dev/frontend.log
```

启动器在后端健康检查通过后启动前端。两端都打不开时，先查看 `.local/dev/backend.log`。`Database connection failed` 时检查本地 MySQL、`.env` 和数据库账号权限。`Database migration required` 时，从仓库根目录执行 `.venv/bin/alembic -c backend/alembic.ini current` 核对当前版本。低于日志中要求的版本时，先按数据库文档备份，再运行 `.venv/bin/alembic -c backend/alembic.ini upgrade head` 和 `.venv/bin/alembic -c backend/alembic.ini check`，最后重新启动。 [数据库迁移与备份](database.md)

进程被 `kill -9`、系统断电等情况无法执行退出清理，残留端口会在下次启动时被检测到；需要自行确认原服务状态，脚本不会盲目终止占用者。

## 验证

```sh
bash -n start.sh stop.sh start.command stop.command
.venv/bin/python -m pytest backend/tests/test_dev_launcher.py -q
```

测试覆盖真实子进程清理、启动失败回收、异常退出联动、重复启动、残留停止请求、端口冲突以及从其他工作目录调用。另使用备用端口验证真实 FastAPI、Vite 页面与 API 代理启动，再通过停止脚本确认端口释放。

## 验证

```sh
.venv/bin/python -m pytest backend/tests/test_dev_launcher.py -q
bash -n start.sh stop.sh start.command stop.command
```

专项测试 11 项通过，覆盖代理目标、重复启动、端口占用、残留/损坏控制文件、子进程异常退出、启动失败清理和跨工作目录入口。实际服务已验证数据库健康、Vite 页面、代理、停止脚本，以及启用热重载时 Ctrl+C 释放进程和端口。

## Harness 配置与阶段复验

`HARNESS.enabled` 默认关闭可选循环检测和上下文调优。工具准入、拒绝清单、调用上限、截止时间及清理隔离在两种配置下均生效。服务端配置修改后重启。MCP/Skill 由有权限的角色在“能力与技能”登记、发布和选择，下次运行按授权装配。升级前若曾通过 `enabled=false` 一并停用所选能力，请在能力目录解除选择或停用相应服务与 Skill。 [Phase 4.2 验收](phase4/Phase_4_2_Unified_Security_Governance.md)

Task 2.12 的验收迁移头为 `0005_loop_stop_reason`，当前项目使用 `0008_task_review`。运行清理超时后，Worker 按所有权隔离并拒绝新准入。API 启动仅恢复已失去进程所有权的聊天，持久任务由 Relay 按 MySQL 租约、Checkpoint 和工具凭据处理。

阶段复验必须启用 MySQL 与浏览器测试开关，避免默认 skip 冒充完整验收；脚本、命令、证据与未测试的远端能力统一见上述报告。观测仍复用 [Langfuse 启动配置](observability.md)，不添加第二套 Tracer 或自动远端发布。

## 会话删除和存储检查

升级到 `0007_session_lifecycle` 前，先排空并停止旧版 API、Relay 和 Worker，再按数据库运行手册备份与迁移。同一部署的 API 进程须共享可信本地数据目录和 MySQL。删除未完成时，所有者可从会话历史重试清理。`PYTHONPATH=backend .venv/bin/python -m app.tasks.inspection --storage-dry-run` 仅报告存储保留状态。 [Phase 4.3 验收](phase4/Phase_4_3_Data_Lifecycle_Management.md)

## 持久化任务进程

在 `.env` 中设置 `DURABLE_TASKS_ENABLED=true` 后，`./start.sh` 和 `start.command` 会一起启动 FastAPI、Vite、Relay 和 Worker。仍可用 `--with-tasks` 或 `--without-tasks` 覆盖单次启动。任务模式需要已迁移到 `0008_task_review` 的 MySQL。 [Phase 4.4 验收](phase4/Phase_4_4_Task_Review_Management.md)

本地只需安装一次 `redis-server`。将 `.env` 的 `TASK_REDIS_URL` 设为项目专用的 Unix 套接字，例如 `unix:///绝对路径/AgentCore/.local/dev/redis/redis.sock`。启动器会先尝试复用该套接字上的 Redis，找不到时使用 `.local/dev/redis/redis-server` 或 `PATH` 上的 `redis-server` 启动，等待 PING 成功后再启动应用。由启动器启动的 Redis 只监听该套接字，使用 `.local/dev/redis/` 保存队列，日志在 `.local/dev/redis.log`。`./stop.sh` 会在应用进程退出后停止本次启动的 Redis。

如果 `TASK_REDIS_URL` 指向另外的 Redis 服务，由该服务的管理方式负责启动和停止。启动器复用已经运行的项目 Redis 时，该进程也由原管理方式负责停止。

部署或单独调试时，三类进程可独立运行。使用同一个数据库、队列名和环境配置，Redis 断开时 API 仍能持久提交。任务请求、独立启动方式和故障注入见 [Task 3.3 验收记录](phase3-task3.3.md)。

任务 Worker 默认每 5 秒检查控制意图并续租，租约窗口默认 45 秒。调整参数后，API、Relay 和 Worker 使用同一份配置重新启动。诊断 `needs_review` 时，可从任务详情查看停止意图、最后心跳、当前阶段和 Run 原因。 [Task 3.5 生命周期与验收](phase3-task3.5.md)

Relay 使用与 API、Worker 一致的 `AUTH_SECRET`、`CREDENTIAL_ENCRYPTION_KEY` 和 Harness 配置来验证恢复输入。单机开发可共用数据目录中的密钥文件。新任务的 `TASK_MAX_RUNS` 默认是 2，设为 1 可关闭自动创建后继 Run。租约过期且证据证明外部调用尚未准入时，Relay 可在新代次重新排队。任务详情会列出各 Run 的 Checkpoint。 [Task 3.6 Checkpoint 与恢复](phase3-task3.6.md)

新版任务可使用 Agent 已选中的内置知识库 `search`、`get_document`，API、Relay 和 Worker 需读取同一租户 MCP 配置及目录内容。中断后的凭据可从任务详情和 SSE 查询，满足只读重试约束时可调用 `POST /api/v1/tasks/{task_id}/retry`。 [Task 3.7 工具凭据与验收](phase3-task3.7.md)

启用持久化任务后，从侧栏进入任务中心。执行详情可查看各次 Run、工具凭据和 Langfuse Trace ID。浏览器刷新或重新登录后可继续查看同一个任务。 [Task 3.8 操作与验收](phase3-task3.8.md)

进行故障演练、排空、Redis 队列重建以及应用回滚时，参照 [Phase 3 验收与运行手册](phase3-acceptance.md)。暂停新任务使用 `TASK_SUBMISSIONS_PAUSED=true`。已有任务的 Worker 执行、查看和取消继续可用。
