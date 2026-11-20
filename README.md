# AgentCore

以 nanobot 原生 SDK 为 Runtime 的本地 AI Agent 平台，包含 FastAPI、MySQL / asyncmy / SQLAlchemy / Alembic、JWT / Argon2id / RBAC 和 Vue 3 工作台。

当前 Phase 1 已接入认证、模型/Agent 配置、会话与可见消息持久化、POST SSE、取消清理及前端刷新恢复。Phase 1.5 已增加可配置的 Langfuse 执行观测、内容过滤及受控基线。适用范围为单 worker、本地可信开发环境。

完成依赖安装、MySQL 配置和迁移后，一键启动开发环境：

```sh
./start.sh
```

访问 `http://127.0.0.1:5173/app/`。在启动终端按 Ctrl+C，或另开终端执行 `./stop.sh`，即可停止前后端。macOS 也可双击 `start.command` / `stop.command`。端口、热重载和日志说明见 [启动脚本](docs/development.md)。

- [安装、初始化管理员与 Phase 1 验收](docs/phase1.md)
- [页面配置个人 API Key 与模型](docs/model-configuration.md)
- [前端开发](docs/frontend.md)
- [数据库设计](docs/database.md)
- [SSE 协议](docs/streaming.md)
- [Phase 1.5：Langfuse 配置、隐私边界与执行基线](docs/observability.md)
- [Phase 2：当前开放范围验收、对照实验与能力边界](docs/phase2-acceptance.md)

参考源码快照记录在 [upstream-versions.json](docs/upstream-versions.json)，可用 `python scripts/verify_upstreams.py` 验证。参考项目许可证与版权声明保留在原目录。
