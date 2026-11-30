# Phase 4.2 统一工具治理与安全执行边界

2026-11-29 · 审查起点 `173e1e7` · nanobot-ai `0.4.1`

## 1. 实施前源码审查

| 已有实现 | 实际缺口及本阶段处理 |
| --- | --- |
| JSON 和 POST SSE 共用 `prepare_chat`。Runtime 前核对 JWT、活跃成员、写权限、会话和 Agent/模型归属，MySQL 保存用户可见消息。 | 关闭 `HARNESS.enabled` 曾使用普通 Registry 和原生 Goal，跳过命令、工具、子 Agent 准入以及队列、执行、清理期限。本阶段移除裸组装分支。 |
| `ToolGovernance` 已通过工具执行、动态注册和模型尝试接缝拦截。MCP 按原始标识、只读声明、Agent 选择和运行会话验证。 | `RunContext` 原先缺少 Task ID 和执行代次。本阶段绑定这些字段，并拒绝缺失所有者的请求、混入执行回调的聊天及缺失围栏的任务。 |
| 任务路径已有活跃身份复核、配置指纹、版本化输入、快照物化、租约、工具回执和受限重试。 | 复用既有实现。将知识快照绑定到 Agent 并冻结工具映射。保留 v1 的仅模型策略、v2 指纹算法、提交/重试状态机、回执和事件合同。 |
| nanobot 已提供 Registry 执行/注册、子 Agent 分配前 guard 和 Provider 实际尝试拦截。Langfuse 已支持脱敏与失败隔离。 | 复用原有接缝。旧消融与观测夹具曾引用裸组装，现统一使用强制准入。 |

[项目现状](../project-status.md) · [Phase 4.1 审查](../architecture/AgentCore_Redesign_Roadmap.md) · [聊天服务](../../backend/app/services/chat.py) · [任务执行请求](../../backend/app/tasks/service.py) · [治理](../../backend/app/harness/governance.py)

## 2. 安全治理架构与职责

```text
JSON / SSE  → prepare_chat → 已授权的会话、Agent 和模型 → RunRequest
Task/retry → TaskRepository → Relay/ARQ → Worker 领取、重验输入和能力指纹
                                         → RunRequest + model_admission + ToolLedger

RunRequest → ConfiguredNanobotRuntime → RunController / RunContext
           → NanobotRuntimeAdapter → nanobot Runner / ToolRegistry.execute_prepared
           → ToolGovernance → 聊天受管工具 / 任务 ToolLedger 后的内置只读工具
```

- **鉴权与归属。** 聊天按请求身份、会话及资源归属准入。任务以 MySQL 中的任务所有者运行，重试重验身份、配置和执行证据。Worker 领取后以 Task、Run、代次、Worker、租约、截止和停止意图围栏保护调用及写入。 [聊天](../../backend/app/services/chat.py) · [任务权限与指纹](../../backend/app/tasks/service.py) · [重试](../../backend/app/tasks/recovery.py) · [仓储](../../backend/app/tasks/repository.py)
- **可信运行上下文。** `RunRequest` 冻结后传递。上下文复制身份、租户、资源、会话、Run、任务代次和策略。Runtime 在组装、目录写入之前验证身份和执行类型，Adapter 核对请求与 Controller，Controller 核对作用域归属。任务快照核对租户、Agent 和原始能力映射。 [请求](../../backend/app/runtime/types.py) · [上下文](../../backend/app/harness/context.py) · [Controller](../../backend/app/harness/controller.py) · [Runtime](../../backend/app/runtime/configured.py) · [任务知识](../../backend/app/tasks/knowledge.py)
- **强制安全控制。** 三条入口共用同一个工具拦截器。native 命令在启动 MCP、恢复原生历史或调用模型前拒绝。工具需要当前 Controller、根 scope 和匹配的 native 会话。MCP 装配、重连和执行均核对授权与身份。发布 Skill 可提供上下文，权限来自当前运行选择。子 Agent 还受原生分配前 guard 约束。 [Adapter](../../backend/app/runtime/adapters/nanobot.py) · [治理](../../backend/app/harness/governance.py) · [能力选择](../../backend/app/harness/managers.py) · [Skill 发布](../../backend/app/harness/skills.py)
- **系统可靠性保护。** 单运行锁、队列/执行/清理期限、模型与工具次数、原生迭代上限、清理失败隔离始终生效。显式配置的总 Token 预算独立生效。持久任务叠加租约、回执、受控重试和事件持久化。 [预算](../../backend/app/harness/budget.py) · [清理](../../backend/app/harness/resources.py) · [任务监督](../../backend/app/tasks/supervision.py) · [工具账本](../../backend/app/tasks/tool_executions.py)
- **可选执行优化。** 保留 `HARNESS.enabled` 及公开配置的 `enabled` 字段，用于循环检测和上下文调优。关闭后 SDK 使用原生窗口及工具文本限制，`denied_tools`、`disabled_skills`、硬上限和截止时间继续生效。Langfuse 独立开关，复用 Provider 回调与执行 Span 和白名单过滤。 [配置](../../backend/app/harness/context.py) · [公开配置](../../backend/app/api/harness.py) · [导出过滤](../../backend/app/observability/privacy.py)

## 3. 工具执行与安全检查矩阵

| 路径 | 实际准入与执行 | 拒绝和副作用 |
| --- | --- | --- |
| JSON 聊天 | `ChatRun.run → Nanobot.run → Runner → ToolRegistry.execute_prepared`。原生 `MessageTool` 限当前会话、频道和 chat ID，禁止媒体；MCP 限已选只读能力。 | 注册过但未授权的工具返回 `policy_denied`，工具函数零调用。命令以 `command_not_available` 结算消息，HTTP 保持现有 502 通用错误。 |
| SSE 聊天 | 同一 `prepare_chat` 和 Runtime，`Nanobot.run_streamed` 内的工具仍由同一 Registry 准入。 | 执行拒绝投影为 `harness.decision` 的 `blocked/policy`，命令使用 `run.failed/command_not_available`。断连进入取消和有界清理。 |
| Registry 直调、受限视图与重连 | `execute` 与 Runner 复用 `execute_prepared`。SDK 校验参数及已准备对象是否仍在 Registry。受限视图保留拦截器，重连重走 MCP 注册过滤。 | 撤销或替换对象、能力不匹配、缺失上下文、策略异常都关闭准入，未注册工具走原生查找失败。 |
| Goal、命令和 Subagent | 平台只注册 Goal 命令的分类，拒绝实际命令。工具白名单挡住 `SubagentTool`，`spawn/run_inline` 另受分配前 guard 约束。 | 真实 SDK 验证子任务、会话及后台资源零分配。子作用域尝试使用原生 MessageTool 时，发送回调零调用。 |
| 持久任务 | Worker 领取后重验授权、指纹并提交外部准入边界。v2 只装配冻结的内置 `search/get_document`。每次实际工具调用前，ToolLedger 事务核验围栏并记回执。 | native 工具、HTTPS MCP、提示、资源均排除。未授权调用无实际执行和回执，已准入调用继续记录成功、已知无效果或未知结果。 |
| 任务重试 | `TaskRecovery.request_retry → TaskRepository.retry` 验证归属、代次、指纹、检查点与回执。后继代次仍经过正常 Worker 领取与准入。 | 他人和跨租户读取/写入返回 404，只读角色重试返回 403，配置变化或证据不足时返回 409。旧回执保留。 |

[原生 Registry](../../references/nanobot/nanobot/agent/tools/registry.py) · [Runner 调度](../../references/nanobot/nanobot/agent/tools/execution.py) · [子任务分配](../../references/nanobot/nanobot/agent/subagent.py) · [任务 Worker](../../backend/app/tasks/worker.py) · [重试 API](../../backend/app/api/tasks.py)

## 4. 修改清单与 nanobot 补丁

| 类别 | 本阶段文件 |
| --- | --- |
| Runtime 和 Harness | `backend/app/runtime/configured.py`、`types.py`、`adapters/nanobot.py`；`backend/app/harness/context.py`、`controller.py`、`governance.py`；`backend/app/tasks/knowledge.py`；`backend/app/api/harness.py`。 |
| 运行与检查 | `scripts/dev.py`、`scripts/verify_upstreams.py`、`scripts/harness_experiments.py`、`scripts/observability_baseline.py`。 |
| 前端 | `frontend/src/views/CapabilitiesView.vue`、`frontend/tests/platform-browser.mjs`。 |
| 回归测试 | `backend/tests/` 下的 `test_budget_controller.py`、`test_context_governance.py`、`test_dev_launcher.py`、`test_harness_context.py`、`test_harness_hooks.py`、`test_harness_progress.py`、`test_lifespan.py`、`test_mcp_governance.py`、`test_observability.py`、`test_phase2_acceptance.py`、`test_phase2_source_audit.py`、`test_phase4_source_audit.py`、`test_platform_boundaries.py`、`test_platform_mysql.py`、`test_skill_manager.py`、`test_task_tool_executions.py`、`test_tool_governance.py`。 |
| 配置与文档 | `.env.example`、`docs/development.md`、`docs/user-guide.md`、`docs/phase2-source-audit.md`、`docs/phase4-task4.1.md`、`docs/baselines/phase2.json`，以及新增本报告。旧审查文档刷新源码链接行号。 |
| 删除、迁移与依赖 | 无文件删除、无迁移、无新增依赖。迁移头保持 `0006_durable_tasks`。 |

**nanobot SDK 零改动。** 复用 Registry 执行/注册、子 Agent 创建前 guard、Provider 尝试拦截，以及原生 MCP 身份和结果外置补丁。原 10 个补丁文件保持，nanobot 指纹仍为 `fc4d31d4d36f89087f3dcb9a100fcd1d30bbd1d9712f0e6e35962d62a22f07aa`。开发启动器新增真实导入路径、版本、关键适配接口与源码指纹核验。 [上游补丁](../upstream-patches.md) · [指纹](../upstream-versions.json) · [验证器](../../scripts/verify_upstreams.py)

## 5. 验收报告

| 验收项 | 实测结果 |
| --- | --- |
| 三条入口、权限及重试 | MySQL 专项 14 项通过。覆盖优化开关两态、JSON/SSE/Task、所有者和租户、写权限、只读回执与知识配置变更。三条入口被拒工具函数调用为零。 [三条入口/重试](../../backend/tests/test_task_tool_executions.py) · [聊天能力与权限](../../backend/tests/test_platform_mysql.py) |
| 可信上下文与失败关闭 | 旧代码在新增的 7 项红灯用例中暴露身份、任务围栏和执行代次缺口。回归覆盖缺失或不匹配的上下文、外部 Agent 快照、策略错误、期限和清理隔离、子任务零分配。 [上下文](../../backend/tests/test_harness_context.py) · [负向治理](../../backend/tests/test_tool_governance.py) · [限额](../../backend/tests/test_budget_controller.py) |
| Harness 对照 | 420 样本、84 分组全部断言通过。旧裸基线的 JSON/流式跨目标两组各执行 1 次，更新后为 0；其余 82 组的模型请求数、工具执行数和停止原因保持一致。完整档在重复失败场景为 8 次模型请求、5 次工具执行，以 `loop_detected` 停止。旧结果保存在 `173e1e7`。 [实验基线](../baselines/phase2.json) · [断言](../../backend/tests/test_phase2_acceptance.py) |
| 后端全量及任务集成 | 945 项通过，零失败、零跳过。启用 MySQL、独立 Redis、Chromium，涵盖任务投递、重复调用、租约、故障恢复及原有聊天。6 条警告来自 ARQ 使用 Redis 客户端已弃用的关闭接口。 |
| 原生核心 | nanobot 14 组、417 项通过，覆盖 Registry、Runner、MCP 和 Subagent。 |
| Langfuse 本机 OTLP | 开启优化 21 个场景、58 个 wire Span，关闭优化 16 个场景、34 个 wire Span。检查无重复工具 Span 或 Generation、拒绝零执行 Span、敏感 canary 未出现在导出。 [观测基线](../../scripts/observability_baseline.py) · [wire 回归](../../backend/tests/test_harness_observability.py) |
| 前端与静态检查 | 42 项 Node 协议、58 项 Vitest 通过；生产构建、类型、格式检查通过。三份 vendored 指纹及 SDK 预检通过。 |

复验使用随机 MySQL 测试库、独立 Redis、Chromium、受控模型与本机 OTLP。在仓库根目录执行。

```sh
.venv/bin/python scripts/verify_upstreams.py --check-install
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q -ra
.venv/bin/python scripts/harness_experiments.py --output .local/harness-experiments.json
.venv/bin/python scripts/observability_baseline.py --harness --wire --output .local/phase42-wire.json
.venv/bin/python scripts/observability_baseline.py --wire --output .local/phase42-wire-tuning-off.json
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/ruff check backend scripts
git diff --check
```

## 6. 配置迁移与剩余风险

- 已保存的聊天 MCP/Skill 在两种优化设置下都按授权装配。此前依赖关闭 Harness 停用全部能力的部署，可通过能力目录停用服务、Skill 或解除 Agent 选择。旧任务指纹算法保持，身份、配置或能力变更时沿用现有保护。 [开发说明](../development.md)
- 受管远端聊天 MCP 的实际只读语义依赖受信任服务声明，平台验证登记、身份和所选能力。聊天在运行准备时冻结能力，任务在领取和重试时重新核对。实时跨进程撤权、远端 Langfuse 入库、生产租户隔离和真实跨主机负载仍待验证。
- 部分受限原生工具名仍可出现在聊天 SDK Schema，实际执行由 Registry 准入控制。Python 扩展安装、裸 SDK 实验和模型连接探测属于可信本地使用边界。平台当前保持原生网关、Cron/Trigger 和子 Agent 关闭。
- 核对关闭、会话清理及工作流属于后续阶段。当前安全重试开启经校验的新代次，未知工具结果仍进入现有核对分支。
