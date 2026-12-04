# AgentCore 项目现状

本文记录 2026 年 11 月 30 日 Phase 4.5 的核查结果。验收前源码基准为 `84d9587`，FastAPI 应用声明版本为 `0.1.0`。 [Phase 4 最终验收](phase4/Phase_4_5_Final_Acceptance.md)

Phase 5.2 已将受控顺序工作流接入现有 Worker。工作流步骤与加密输出按事务提交，模型与工具在实际调用前使用持久任务级预算。受控 v2 流程包含两个隔离的 Agent Step，可在任务中心查看步骤及累计预算。 [Phase 5.2 契约与验收](phase5/Phase_5_2_Durable_Workflow_Integration.md)

Phase 5.3 为新工作流启用版本化步骤 Checkpoint。符合条件的中断任务可经人工申请在新代次复用已验证的连续前缀，沿用原任务预算与截止。 [Phase 5.3 契约与验收](phase5/Phase_5_3_Step_Checkpoint_and_Recovery.md)

Phase 5.4 为受控工作流提供加密 JSON 和 Markdown 产物。产物与步骤成功证据一并提交，安全恢复引用原始记录。任务成功后，仍有资源权限的任务所有者可在详情页下载交付物。 [Phase 5.4 契约与验收](phase5/Phase_5_4_Artifact_Management.md)

Phase 5.5 实现企业知识研究工作流。单个受管 Agent Step 通过授权 MCP 形成研究提案，确定性步骤复核原文、能力版本与成功文档读取回执，交付证据、分析和报告。使用 24 篇合成文档复现实务关联、冲突与缺证据场景。后续 Phase 6 聚焦真实案例评测、可复现部署及求职交付。 [Phase 5 最终验收](phase5/Phase_5_5_Knowledge_Research_Workflow.md)

AgentCore 是以 nanobot 为执行内核的 Agent 管理与任务运行平台，面向本地可信开发环境。平台提供用户与租户管理、模型与 Agent 配置、流式对话工作台、Harness 执行治理、MCP 和 Skill 管理、持久任务中心及 Langfuse 可观测性。

## 技术栈与架构分工

| 层级       | 当前实现                                                                                                                                                                                                                                                                                                                                                                                                          |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 前端       | Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router。默认使用 API 模式，也提供独立的演示模式。 [前端依赖](../frontend/package.json) · [API 模式](../frontend/src/api/http.ts)                                                                                                                                                                                                                                |
| 后端       | FastAPI 0.124.4、SQLAlchemy Async 2.0.58、asyncmy 0.2.18、MySQL 和 Alembic。后端提供平台 API、会话与任务接口，也可提供构建后的前端页面。 [后端入口](../backend/app/main.py) · [本地依赖锁](../backend/requirements-local.lock)                                                                                                                                                                                    |
| Agent 执行 | 当前 Python 环境实际导入仓库内的 nanobot 0.4.1。平台通过 `AgentRuntime.run()` 和 `stream()` 接入 nanobot，统一请求、结果和事件。相对仓库初始快照 `0341a21`，10 个 nanobot Python 文件有集成补丁，涉及模型尝试、工具和子 Agent 准入、MCP 标识及上下文边界。 [SDK 版本](../references/nanobot/pyproject.toml) · [Runtime 接口](../backend/app/runtime/base.py) · [运行时组装](../backend/app/runtime/configured.py) |
| 任务与观测 | MySQL 保存任务及执行状态，Redis 与 ARQ 负责投递，Langfuse 4.18.0 接收经过过滤的执行观测。 [投递](../backend/app/tasks/dispatch.py) · [观测](../backend/app/observability/service.py)                                                                                                                                                                                                                              |

## 执行链路

```text
普通聊天
Vue 工作台 → FastAPI 聊天接口 → 身份、会话及模型检查
→ Session/Workspace 准入、当前写权限 → Runtime 与 Harness → nanobot SDK
→ JSON 或 POST SSE 响应，业务消息写入 MySQL

持久任务
任务中心 → Task API → MySQL 事务保存任务、执行记录与 Outbox
→ Relay 投递到 Redis/ARQ → Worker 获取 MySQL 执行租约
→ 当前写权限、代次与租约围栏 → Runtime 与 Harness → nanobot SDK
→ 写入进度、工具回执及结果，前端通过独立 SSE 读取事件
```

**普通聊天跟随 HTTP 请求生命周期。** `POST /api/v1/chat` 返回完整结果，`POST /api/v1/chat/stream` 返回标准化 SSE 事件。流式响应包含文本增量、工具状态、Harness 进度和终止事件，并处理心跳、客户端断开及资源清理。 [聊天服务](../backend/app/services/chat.py) · [SSE 传输](../backend/app/api/streaming.py) · [事件类型](../backend/app/runtime/types.py)

**持久任务跟随数据库中的任务状态和执行租约。** 任务提交返回 202，由后台 Worker 运行。前端独立读取进度，通过 `Last-Event-ID` 续读已提交事件。关闭页面只会断开观察连接。用户主动取消、租约失效和截止时间由后台处理。普通聊天和持久任务分别使用对应的会话执行模式。 [任务 API](../backend/app/api/tasks.py) · [Worker](../backend/app/tasks/worker.py) · [事件读取](../backend/app/tasks/events.py)

## 功能模块

### 账户、模型与 Agent

使用 JWT 认证和 Argon2id 密码哈希。后端校验租户成员状态、角色及资源归属，在执行准入、任务控制和会话删除边界读取当前权限。支持个人模型配置、模型列表发现、连接测试和 Agent 配置管理。模型 API Key 使用 AES-GCM 加密，并绑定租户、所有者和凭据记录。每次运行解析一个已启用且有权访问的模型配置。 [鉴权](../backend/app/auth.py) · [凭据](../backend/app/services/credentials.py) · [模型 API](../backend/app/api/models.py) · [运行配置解析](../backend/app/services/runtime_config.py)

### 会话与消息

MySQL 保存业务会话、用户可见消息和状态。nanobot 在本地保存原生上下文。运行目录按租户、Agent 和用户划分，持久任务再按任务和 Runtime Execution 隔离。活跃会话的原生历史缺失时，可从已授权的可见消息限量恢复。普通会话删除先提交意图，再在工作区锁下清理受支持的原生历史，最后结算 MySQL 会话与消息。失败可以重试。共享长期 Memory、Workspace 和持久任务资源独立保留。当前源码迁移头为 `0011_task_artifacts`，本阶段在独立测试库验证迁移。 [存储映射](../backend/app/runtime/storage.py) · [会话删除](../backend/app/services/session_lifecycle.py) · [迁移](../backend/alembic/versions/0011_task_artifacts.py)

### Harness 执行治理

Harness 管理运行生命周期，支持排队与执行期限、模型尝试上限、工具调用上限、可选 Token 预算和重复调用检测。`HARNESS.enabled` 控制可选调优，工具授权和硬性限制始终生效。平台在实际模型与新工具调用前复核权限。治理路径限制原生命令及工具范围，并在分配子 Agent 资源前拒绝创建。清理超时且无法确认释放时隔离 Runtime。 [治理规则](../backend/app/harness/governance.py) · [预算](../backend/app/harness/budget.py) · [循环检测](../backend/app/harness/loops.py) · [Runtime](../backend/app/runtime/configured.py)

### MCP、Skill 与知识

工作空间管理提供租户级能力目录，支持按 Agent 选择能力及通过版本校验防止配置覆盖。自定义 Skill 可在界面编辑、保存草稿和发布。能力目录及 Skill 发布文件存于本地。普通聊天按授权装配能力。持久任务的工具范围限定为经过审计的内置只读知识工具，执行时校验配置指纹并物化本次使用的知识目录。内置知识服务使用 JSON 文档。 [能力 API](../backend/app/api/harness.py) · [目录存储](../backend/app/harness/managers.py) · [Skill 发布](../backend/app/harness/skills.py) · [任务知识](../backend/app/tasks/knowledge.py) · [知识服务](../backend/business_mcp/knowledge_server.py)

### 持久任务

任务中心支持幂等提交、执行代次、租约心跳、超时、取消、工具回执、检查点、事件续读和受限重试。MySQL 持久化任务、执行记录、事件、检查点、Outbox 和工具执行记录。Redis 提供任务投递。

检查点记录可确认的执行边界。满足重试条件时，系统创建新 Run。无法确认工具结果或特定中断时，任务进入 `needs_review`。具备写权限的任务所有者可以关闭核对或申请安全重试。人工决定与实际状态变更同事务保存，详情可查看历史。关闭后未知回执和相关运行目录继续受保护，Dry Run 仅报告保留状态。 [任务状态机](../backend/app/tasks/state.py) · [重试条件](../backend/app/tasks/repository.py) · [工具回执](../backend/app/tasks/tool_executions.py) · [核对闭环](phase4/Phase_4_4_Task_Review_Management.md) · [保留检查](../backend/app/tasks/inspection.py)

### 工作台与观测

前端提供登录、工作台、概览、会话、Agent、模型、能力管理、任务列表与详情、个人设置页面。任务详情展示执行代次、状态、事件与 Trace ID。

Langfuse 观测关联 Run、Session、Task 和执行代次，记录模型和工具耗时、Token、Harness 决策及停止原因。OpenAI 兼容路径复用 nanobot 原生 Generation，Anthropic 路径使用 SDK 的调用统计回调，平台记录运行级观测。日常观测按字段白名单导出，输入输出正文为空。用户和模型标识转换为 HMAC 别名，导出异常时业务继续执行。 [前端路由](../frontend/src/router/index.ts) · [任务详情](../frontend/src/views/TaskDetailView.vue) · [观测服务](../backend/app/observability/service.py) · [导出过滤](../backend/app/observability/privacy.py)

## 运行配置与边界

- **功能开关。** 源码默认 `OBSERVABILITY_ENABLED=false`、`DURABLE_TASKS_ENABLED=false`、`TASK_WORKFLOWS_ENABLED=false`，Harness 的可选调优默认关闭。聊天与任务始终有统一治理，持久任务额外受只读能力和数据围栏限制。 [应用配置](../backend/app/settings.py) · [Harness 默认值](../backend/app/harness/context.py) · [运行组装](../backend/app/runtime/configured.py)
- **服务组成。** 启动脚本管理前端与 API 进程。启用持久任务时，可联动启动 Relay、Worker 及符合本地启动条件的 Redis。任务就绪涉及 MySQL 迁移、Redis 连接、Relay 和 Worker。项目有独立的任务检查入口。 [启动器](../scripts/dev.py) · [任务检查](../backend/app/tasks/inspection.py)
- **并发与存储。** 每个 Runtime 实例使用一把执行锁，ARQ Worker 配置为一次运行一个作业。普通聊天启动恢复以跨进程会话文件锁判断运行占用。同一部署需要共享可信本地目录和可靠 POSIX 锁。任务 SSE 按连接轮询 MySQL。 [Runtime 准入](../backend/app/runtime/configured.py) · [Worker](../backend/app/tasks/worker.py) · [聊天恢复](../backend/app/services/chat.py) · [任务事件](../backend/app/tasks/events.py)
- **SDK 能力覆盖。** nanobot 原生包含多渠道网关、Cron、触发器、模型预设和回退及子 Agent。当前平台运行配置暴露受控的模型与工具子集，其中模型配置为单模型解析，子 Agent 在治理路径中被拦截。 [原生网关](../references/nanobot/nanobot/cli/gateway_runtime.py) · [模型预设与回退](../references/nanobot/nanobot/providers/factory.py) · [平台模型解析](../backend/app/services/runtime_config.py)

## 验证基线

420 个受控 Harness 实验样本和 84 个分组通过复验，模型请求数、实际工具执行数和停止原因与上一版一致。实验使用固定 nanobot 快照和受控模型。 [实验脚本](../scripts/harness_experiments.py) · [当前基线](baselines/phase2.json)

Phase 4 联合验收通过。后端 989 项、固定 nanobot 原生回归 417 项、前端 102 项通过，采用隔离 MySQL、独立 Redis、受控模型、本地 OTLP 和 Chromium。真实业务回答质量、远端服务和生产负载尚无本阶段验证基线。 [测试命令、故障注入及 Phase 5 接口契约](phase4/Phase_4_5_Final_Acceptance.md)
