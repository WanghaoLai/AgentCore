# Phase 4.5 安全与可靠性最终验收

2026-11-30。审查起点 `84d9587`，起点工作区干净。验收范围为 Phase 0～4.4 及本轮修复，在本地可信环境使用隔离测试库、独立 Redis、受控模型、本地 OTLP 接收器和 Chromium。 [架构审查与路线图](../architecture/AgentCore_Redesign_Roadmap.md) · [统一治理](Phase_4_2_Unified_Security_Governance.md) · [数据生命周期](Phase_4_3_Data_Lifecycle_Management.md) · [人工核对](Phase_4_4_Task_Review_Management.md)

## 版本核查

| 项目 | 实测或源码证据 |
| --- | --- |
| 执行内核 | Python 实际从 `references/nanobot/nanobot/__init__.py` 导入 nanobot-ai `0.4.1`。相对 `0341a21` 有 10 个集成补丁文件，本轮无 SDK 改动。三份参考树清单通过核验，nanobot 清单记录 2468 个跟踪文件。 |
| 运行依赖 | 实测 FastAPI `0.124.4`、SQLAlchemy `2.0.58`、asyncmy `0.2.18`、Alembic `1.20.1`、Langfuse `4.18.0`、ARQ `0.28.0`、redis-py `5.3.1`。本机 Redis 服务端 `7.4.12`，Node `24.15.0`，npm `11.12.1`。`pip check` 通过。依赖清单未改动。 |
| 数据库 | 源码只有一个迁移头 `0008_task_review`。本机业务库只读核查仍在 `0007_session_lifecycle`。全量测试在独立 `agentcore_test_*` 库完成空库往返、旧会话与凭据升级、带已有 Run 的 0007 升级、元数据一致性和审计记录降级保护。业务库仍待部署升级。 |

[固定快照清单](../upstream-versions.json) · [补丁记录](../upstream-patches.md) · [本地依赖锁](../../backend/requirements-local.lock) · [迁移手册](../database.md) · [MySQL 迁移验收](../../backend/tests/test_task_schema_mysql.py)

## 问题清单和处置

| 级别 | 本轮证据与影响 | 处置 |
| --- | --- | --- |
| P0 | 在上述本地范围内未发现已证实的跨租户执行、丢失运行事实、跳过治理等阻塞。 | 原负向用例、并发与故障回归持续执行。 |
| P1 | 聊天在工作区排队、模型返回后或下一次模型尝试前可以继续沿用请求建立时的成员权限。任务领取后只有执行代次、租约等围栏，后续模型和新回执没有重新核验活跃写权限。核对关闭、重试和删除等待业务行锁时可能沿用事务早期的身份快照。 | 在既有准入点复查当前写权限。SQL 锁定读取按 Task → Run → 身份或 Session → 删除意图 → 身份顺序进行。模型和工具的新准入受控，已开始的工具回执仍可在原围栏内结算。跨模块用例覆盖停用、降权、排队、实际工具、后继模型及锁竞争。 |
| P2 | `retry_available` 为详情提示，判断范围小于实际证据验证，POST 仍可能返回 409。任务 SSE 轮询和权限复查的生产负载成本未测；配置、MCP 能力和 Skill 在已启动运行中使用既有快照。 | 保留实际安全校验。将生产负载和运行中能力撤回机制纳入后续范围。 |
| P2 | 本机业务库仍在 0007，当前应用启用数据库时要求 0008。 | 隔离库验收覆盖迁移。业务库部署另按备份和停写流程执行。 |
| P3 | `frontend/legacy.html` 是无当前 Vue 入口的候选。`/assets/chat.js` 仍有后端静态挂载和 HTTP 测试；当前流协议文件有 Vue 消费。`cancelTask` 被前端契约测试使用，`REVIEW_FAILURE` 保留状态机和仓储分支供验收场景使用，暂无默认 Worker 生产调用。 | 保留兼容路径及验收证据。清理前需确认外部 URL 和代码消费者。 |
| P3 | Langfuse 重复范围的有效交集为 `>=4.18.0,<4.19`，开发清单继承后重复写了 httpx。PyMySQL 与 asyncmy 分别服务旧迁移和异步运行。SDK CLI、插件及动态装配依赖尚无卸载验证。 | 本轮保留依赖和旧结构。冻结的 `task_schema_v1.py` 仍供迁移，旧 SQL 仍做历史兼容与 checksum 检查。 |

对缓存成员对象，当前读取同时刷新 ORM 实例。请求未通过权限复核时拒绝写入和新操作。鉴权查询失败会关闭新执行准入。SQL 事务只保护数据库决策点，外部调用与数据库提交之间无原子协议，已经发出的请求仍可能完成。

[鉴权](../../backend/app/auth.py) · [聊天](../../backend/app/services/chat.py) · [治理](../../backend/app/harness/governance.py) · [任务围栏](../../backend/app/tasks/repository.py) · [删除意图](../../backend/app/services/session_lifecycle.py) · [历史迁移](../../backend/alembic/versions/0001_initial.py) · [旧 HTTP 兼容测试](../../frontend/tests/e2e-client.mjs)

## 跨模块安全与可靠性矩阵

| 边界 | 实际验证与预期 |
| --- | --- |
| JSON、POST SSE、持久任务、重试 | Harness 开关两种状态下的实际工具准入、拒绝前零调用、模型重试与任务能力指纹。新增 JSON/SSE 真实 SDK 测试在取得工作区锁前、第一次模型后执行工具前、下一次模型前撤销成员权限，确认只结算失败且不发起后续调用。 |
| 权限与锁 | 在 Task 或 Session 行锁上阻塞已通过初步 JWT 校验的请求，提交降权后放锁，关闭、重试和删除均返回 403，无审计行、额外 Outbox 或删除意图。沿用同租户其他用户、跨租户和过期 SSE 拒绝证据。 |
| 已准入工具、租约与旧代次 | 已知回执可在撤权后按原围栏结算，同一个 Worker 的新回执和模型被拒。真实租约过期后进入 `needs_review`，恢复写权限不能跳过原安全重试条件。旧代次被围栏阻止，未知效果仍保留。 |
| 核对、消息、续读及存储 | CLOSE/RETRY 竞争、重复提交、已写未提交的故障回滚沿用 Phase 4.4 测试。新增联合流程验证核对关闭、按游标续读一条关闭事件、Outbox 不增、Dry Run 仍保护运行目录。 |
| 会话与故障恢复 | 并发删除、JSON/SSE 及恢复句柄竞争、共享 Memory/Workspace 和其他会话、路径越界、文件/数据库故障及补偿。持久任务数据保留，删除意图独立于会话，补偿可重复。 |
| 投递、观测与迁移 | 独立 Redis 重复、丢失和故障重取，Worker 进程中断、过期租约、回执与结果提交故障，真实 OTLP 事件过滤及 Chromium 续读。MySQL 迁移保留旧数据与审计记录。 |

[新增联合测试](../../backend/tests/test_phase4_acceptance_mysql.py) · [工具与故障注入](../../backend/tests/test_task_tool_executions.py) · [恢复与代次](../../backend/tests/test_task_recovery.py) · [核对回滚](../../backend/tests/test_task_review_mysql.py) · [会话生命周期](../../backend/tests/test_session_lifecycle_mysql.py) · [投递故障](../../backend/tests/test_task_delivery_integration.py) · [OTLP](../../backend/tests/test_task_observability.py) · [浏览器](../../backend/tests/test_task_center.py)

## Phase 5 可复用的接口契约

| 模块 | 当前契约与约束 |
| --- | --- |
| Runtime | `AgentRuntime.run()`、`stream()` 使用 `RunRequest`，产出 `RunResult` 或 `RunEvent`。平台聊天构造 `chat_admission`，持久任务只携带 Worker 提供的 `model_admission`、`tool_execution` 等围栏；作用域和代次由服务器绑定。模型文本及工具事件均按既有公开合同处理。 [接口](../../backend/app/runtime/base.py) · [类型](../../backend/app/runtime/types.py) |
| Harness | `RunController` 管理一个运行作用域和资源。`ToolGovernance` 接在固定 SDK registry、模型和原生子任务准入点。预算、清理和硬性限制始终生效，`enabled` 仅影响可选执行优化；新步执行应继续通过同一治理。 [Controller](../../backend/app/harness/controller.py) · [治理](../../backend/app/harness/governance.py) |
| Task Runtime | `RunTarget(tenant_id, task_id, generation)` 寻址，`TaskRepository.claim/transition/retry` 属于调用方 MySQL 事务。模型和新工具以 `check_external_admission(..., for_new_work=True)` 校验代次、Worker、租约、期限、状态和当前身份。Outbox 只投递执行地址，领取后重查 MySQL；重复投递受 SQL 约束。 [仓储](../../backend/app/tasks/repository.py) · [投递](../../backend/app/tasks/dispatch.py) · [监督](../../backend/app/tasks/supervision.py) |
| Checkpoint | `input_ready`、`external_start_possible`、`tool_boundary`、`result_committed` 是现有事实锚点，绑定代次、事件序号、配置摘要和版本。安全重试验证历史锚点及完整事件序列，创建新 Run，任何新增步骤或制品引用须定义独立且向后兼容的恢复契约。 [仓储](../../backend/app/tasks/repository.py) · [快照](../../backend/app/tasks/knowledge.py) |
| Tool Ledger | `ToolLedger.execute()` 在工具实际调用前持久化 `started`，可结算 `succeeded`、`failed_known_no_effect` 或 `unknown`；撤销权限仅阻止新准入，已经准入的结果按原 Run 围栏结算。当前 Durable 工作负载只允许已审核内置只读工具。存在 `OperationIdentity` 低层接口，使用它不能代替外部效果证据。 [账本](../../backend/app/tasks/tool_executions.py) |
| Review | `close_task_review()` 和 `TaskRecovery.request_retry()` 使用 Task 与源 Run 的精确地址以及当前身份。关闭只结算 Task；安全重试经原证据验证新建代次。人工决定、对应状态和事件在同一事务内提交，记录按 Run 唯一。 [核对服务](../../backend/app/tasks/service.py) · [重试](../../backend/app/tasks/recovery.py) |
| Storage | `runtime_parts()` 纯派生，`runtime_location()` 会物化路径与原生会话。`ChatStorage` 提供可信路径和跨进程文件锁；业务层协调删除意图。`storage_dry_run()` 只报告保留，不变更目录或 DB。当前仅有有限的运行路径、旧可见历史恢复及知识快照。 [路径](../../backend/app/runtime/storage.py) · [锁和清理](../../backend/app/runtime/lifecycle_storage.py) · [保留](../../backend/app/tasks/inspection.py) |
| Observability | `Observability` / `RunTrace` 关联 Run、Task/代次和静态元数据，通过现有 OTLP 出口与白名单过滤。观测失败隔离，观测数据不能用作状态提交、权限或恢复凭证。 [导出](../../backend/app/observability/service.py) · [脱敏](../../backend/app/observability/privacy.py) |

## 代码修改

变更限于鉴权、两类运行准入和现有删除/核对入口。修改 `backend/app/auth.py`、`harness/governance.py`、`runtime/configured.py`、`runtime/types.py`、`services/chat.py`、`services/session_lifecycle.py`、`tasks/repository.py`、`tasks/recovery.py`、`tasks/service.py`、`tasks/supervision.py`、`tasks/tool_executions.py`。新增联合测试，更新文档链接检查、项目状态、架构进度、基线和报告。本轮无删除、前端功能改动或新迁移。

## 自动化验收命令

**Phase 4 验收通过。** 在上述本地运行边界内没有未解决的已知 P0/P1 代码阻塞。后端全量 989 项通过，失败、错误、跳过均为 0，耗时 144.41 秒。6 条警告均为 ARQ 调用 Redis `close()` 的既有弃用提示。业务库只读查询另有 MySQL SQL mode 弃用提示，依赖检查另有本机 pip 缓存目录不可写提示。

```sh
.venv/bin/python scripts/verify_upstreams.py --check-install
PIP_DISABLE_PIP_VERSION_CHECK=1 .venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini current

AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q -ra --tb=short backend/tests/test_phase4_acceptance_mysql.py
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" \
  .venv/bin/python -m pytest -q -ra --tb=short
PYTHONPATH="$PWD/references/nanobot/tests" TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" \
  .venv/bin/python -m pytest -q -ra --tb=short -o asyncio_default_fixture_loop_scope=function \
  references/nanobot/tests/tools/{test_tool_registry,test_mcp_tool,test_mcp_probe,test_mcp_proxy,test_mcp_schema_integration}.py \
  references/nanobot/tests/agent/{test_runner_tool_execution,test_loop_session_policy,test_subagent,test_subagent_control,test_subagent_lifecycle,test_subagent_consolidator_contract,test_mcp_connection,test_mcp_reconnect_crash,test_mcp_transient_retry}.py
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-p45-harness.json
.venv/bin/python scripts/observability_baseline.py --harness --wire --output /private/tmp/agentcore-p45-wire-on.json
.venv/bin/python scripts/observability_baseline.py --wire --output /private/tmp/agentcore-p45-wire-off.json
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/ruff check backend scripts
git diff --check
```

专项联合测试 10 项通过。首轮专项有 4 项失败和 2 项按 `-k` 排除。失败来自 SSE 的 JSON 空白断言和 ORM 行锁监听器使用了仅部分模型提供的表名属性。改为解析 JSON 并使用实际表映射后复验通过。

固定 nanobot 原生套件 417 项通过，前端协议 42 项和组件单测 60 项通过。`vue-tsc`、生产构建、前端格式、Ruff、`pip check`、上游快照、迁移头和差异检查均通过。Harness 420 个样本、84 组全部通过，逐样本按策略、场景和入口分组核对模型请求、工具和停止原因，分布与 Phase 4.4 归档一致。OTLP 线测启用和关闭可选优化均通过，本地接收器分别收到 58 个 span（16 批）和 34 个 span（13 批），上下文清理断言通过。

## 已知限制与后续 Backlog

- 独立数据库事务与实际模型、MCP 网络请求之间存在时间窗口。当前复核成员、租户和账号状态，已经发出或准入的操作可能完成。实时撤销已固定的能力、模型或 Skill 配置，及取消任意已发请求，未验证。
- 安全重试从严格验证的既有边界创建新代次。人工关闭只能结束核对，无权确认外部效果，不会更改历史回执。后续步骤及 Artifact 恢复、不确定效果人工确认和证据保留解除均需独立契约。
- 依赖同一可信本地目录和可靠 POSIX 锁。共享长期记忆、未知文件布局、备份或远端历史无同步清除承诺。已关闭核对的相关目录继续受保护。
- 远端模型质量、第三方 MCP 的实际行为、远端 Langfuse 入库和留存、多主机文件系统、吞吐及生产租户隔离均未验收。原生回归使用既有 417 项影响面，未运行 vendored SDK 的其余套件。
