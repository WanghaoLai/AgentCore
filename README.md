# AgentCore

以 nanobot 原生 SDK 为 Runtime 的本地 AI Agent 平台，包含 FastAPI、MySQL / asyncmy / SQLAlchemy / Alembic、JWT / Argon2id / RBAC 和 Vue 3 工作台。

AgentCore 支持流式对话、Harness 治理和 Langfuse 观测。企业知识研究 Agent 使用授权的只读 MCP 检索与读取资料，逐条核验引用原文和读取回执，提交证据清单、结构化结论和 Markdown 报告。MySQL、Redis 与既有 Worker 提供后台执行、SSE 回放及可核验的步骤级恢复。

完成依赖安装、MySQL 配置和迁移后，一键启动开发环境：

```sh
./start.sh
```

访问 `http://127.0.0.1:5173/app/`。在启动终端按 Ctrl+C，或另开终端执行 `./stop.sh`，即可停止前后端。macOS 也可双击 `start.command` / `stop.command`。端口、热重载和日志说明见 [启动脚本](docs/development.md)。

配置专用 Redis 并在 `.env` 设置 `DURABLE_TASKS_ENABLED=true` 后，`./start.sh` 会一起启动任务服务。使用项目专用 Unix 套接字时，启动器也会按需启动本地 Redis。 [本地启动配置](docs/development.md#持久化任务进程) · [Phase 3 验收与运行手册](docs/phase3-acceptance.md)

## 演示企业知识研究

配置一个支持工具调用的模型和已启用 Agent，将 `.env` 中的 `DURABLE_TASKS_ENABLED` 与 `TASK_WORKFLOWS_ENABLED` 设为 `true`。使用本地开发操作身份，将 24 篇合成文档绑定到目标租户和 Agent。

```sh
PYTHONPATH=backend .venv/bin/python -m business_mcp.enterprise_demo \
  --tenant "$TENANT_UUID" --agent "$AGENT_UUID"
./start.sh
```

在任务中心新建「企业知识研究 · v1」，选择已绑定知识源的 Agent。可输入下方示例主题。任务成功后，在详情页下载 `evidence.json`、`analysis.json` 和 `report.md`。报告列明已核验引用及限制，结论与引用之间的语义充分性由人工判断。 [真实模型报告示例](docs/phase5/examples/enterprise-research/report.md) · [演示步骤、故障恢复及验收证据](docs/phase5/Phase_5_5_Knowledge_Research_Workflow.md)

> 比较 Atlas v1.4 正式批量导入规范和旧培训记录的每批行数上限，并列出原文依据。可分别搜索「正式接口限制」和「培训讲义」。

## 工程文档

- [安装、初始化管理员与 Phase 1 验收](docs/phase1.md)
- [页面配置个人 API Key 与模型](docs/model-configuration.md)
- [前端开发](docs/frontend.md)
- [数据库设计](docs/database.md)
- [SSE 协议](docs/streaming.md)
- [Phase 1.5：Langfuse 配置、隐私边界与执行基线](docs/observability.md)
- [Phase 2：当前开放范围验收、对照实验与能力边界](docs/phase2-acceptance.md)
- [Phase 4：权限审批源码审查与设计](docs/phase4-task4.1.md)

参考源码快照记录在 [upstream-versions.json](docs/upstream-versions.json)，可用 `python scripts/verify_upstreams.py` 验证。参考项目许可证与版权声明保留在原目录。
