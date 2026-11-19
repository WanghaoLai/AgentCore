# Task 2.3：Lifecycle Hooks 生命周期扩展

状态：**已实现，自动化验证结果见第 7 节，待用户审查**。本任务由用户“继续完成 Task 2.3”授权进入；依赖 [Task 2.2](phase2-task2.2.md) 的上下文和资源所有权，依据 [Phase 2 设计](phase2-harness-design.md)。不实现 Task 2.4 的工具准入或 Task 2.5 的预算。

## 1. 开发前确认

实际源码依据为 [固定版本清单](upstream-versions.json) 与 [源码审查](phase2-source-audit.md)；三个参考项目保持原样。本任务直接复用 nanobot 的 `AgentHook`、`CompositeHook` 和每次 SDK 调用的 `hooks` 参数，没有创建第二套 Hook 注册表、事件总线或 Agent Loop。

已核对的原生行为：

- [AgentHook / CompositeHook](../references/nanobot/nanobot/agent/hook.py) 默认隔离普通异常；只有 `reraise=True` 的 Hook 异常向上传播。
- [build_agent_turn_hook](../references/nanobot/nanobot/agent/turn_hooks.py) 先添加原生进度 Hook，再装配已注册工厂、已注册实例、turn 工厂和 SDK turn hooks。工厂构造异常会被记录并跳过，关键检查不能仅寄托于该路径。
- [AgentRunner](../references/nanobot/nanobot/agent/runner.py) 区分正常 `after_run`、失败 `on_error` 和最终 `on_finally`。取消通常只到 `on_finally(stop_reason="cancelled")`；可恢复工具错误并不等于整个 run 失败。
- [原生工具执行器](../references/nanobot/nanobot/agent/tools/execution.py) 的 `before_execute_tool` 在实际执行前，抛出的强制检查异常能中止该路径。但 Registry 直接调用、命令、真实子 Agent 等入口仍有各自路径，不能由此宣称统一治理已完成。
- ephemeral 默认跳过额外 Hook；只有显式开启 `run_extra_hooks_for_ephemeral` 才接入。平台 Adapter 当前不开放 ephemeral 参数，命令提前分流和后台任务仍不能假定会经过 Runner。
- Phase 1.5 已有 [ToolObservationHook](../backend/app/observability/hooks.py) 和 Provider 观测，不应再创建相同的工具 Span、Generation 或 token/cost 统计。

本次目标：增加有界、无正文的生命周期事实；将观测与上下文强制检查分离；使必要检查构造失败在 SDK 调用前终止；保留现有 HTTP/SSE、会话和资源清理行为。

## 2. 文件和实施范围

本次无删除文件，无依赖、数据库迁移或参考项目源码补丁。

| 文件 | 本次修改 |
| --- | --- |
| [harness/hooks.py](../backend/app/harness/hooks.py)（新增） | 原生观测 Hook、上下文检查 Hook、每次调用前的构造与验证 |
| [harness/controller.py](../backend/app/harness/controller.py) | 生命周期枚举、有界记录和不可变快照；短锁保护 |
| [harness/__init__.py](../backend/app/harness/__init__.py) | 导出已消费的生命周期类型；不提前导入 SDK Hook |
| [runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py) | 在已绑定上下文内，为同步和流式调用装配原生 Hook 列表 |
| [.env.example](../.env.example) | 更新现有开关说明，无新配置项 |
| [test_harness_hooks.py](../backend/tests/test_harness_hooks.py)（新增） | 真实 Runner、CompositeHook、工具调度、取消与失败场景 |
| [test_harness_context.py](../backend/tests/test_harness_context.py) | 同步/流式真实 SDK 验证增加生命周期断言；测试替身接受 SDK 已有 hooks 参数 |
| [conftest.py](../backend/tests/conftest.py) | 运输层 SDK fixture 复用真实 AgentHook 类型及 reraise 语义 |
| [test_phase2_source_audit.py](../backend/tests/test_phase2_source_audit.py) | 新文档链接验证，继续校验源码锚点 |
| 本记录、Task 2.1 两份文档及 Task 2.2 状态注记 | 当前实现状态、来源行号、测试与剩余边界 |

开发前重点风险：观测异常阻断业务、强制检查被 CompositeHook 吞掉、关键工厂失败后裸执行、流式 Task 身份串扰、取消时重复 finally、过早决定根终态和重复 Langfuse 埋点。下述测试按这些风险验收。

## 3. 装配与异常语义

仍使用服务端 `HARNESS='{"enabled":true}'`，默认关闭，修改后重启；Python 调用显式传 `HarnessConfig(enabled=True)`。不新增请求字段或客户端可控 Hook 名称。关闭时不创建 Harness Hook 或生命周期记录。

```mermaid
flowchart TD
    A[Configured Runtime 创建并启动 controller] --> B[Adapter 在当前 Task 绑定 run]
    B --> C[尝试构造原有 ToolObservationHook]
    C --> D[prepare_run_hooks 预构造并验证上下文检查]
    D --> E[尝试构造生命周期观测 Hook]
    E --> F[SDK run 或 run_streamed 的 hooks 参数]
    F --> G[原生 CompositeHook 和 Runner]
    G --> H[原有 Adapter 记录结果及错误]
    H --> I[资源 owner 关闭 bot 后 finish]
    D -->|必要检查缺失或构造失败| J[安全异常与 setup_failed 不调用 SDK]
```

关键检查直接在 Adapter 进入 SDK 前构造，不通过原生“失败后跳过”的 factory 注册路径。每次调用使用新对象，避免跨 run 复用 `_finalized` 和警告状态；检查预构造及回调仍在 Task 2.2 的词法绑定范围内。流式 SDK 后台 Task 继承该上下文，Adapter 对外 yield 时不持有绑定。

交给 SDK 的平台 Hook 顺序是：已有 ToolObservationHook（有有效 Trace 时）、LifecycleObservationHook、ExecutionContextHook。SDK 内部的捕获/流式等 Hook 保持原生顺序，因此 `tool.started` 仍可能早于执行检查；它不能作为工具真实执行的证明。

| 类别 | 构造失败 | 回调失败 | 是否决定根终态 |
| --- | --- | --- | --- |
| 原有工具观测 | 固定文本告警，继续业务；有 controller 时记一次观测失败 | 由原生 CompositeHook 隔离普通异常 | 否 |
| LifecycleObservationHook | 固定文本告警，保留必要检查继续运行 | 捕获普通异常并计数，每个实例最多告警一次；不输出异常正文 | 否 |
| ExecutionContextHook | SDK 前抛出固定文本 HookPreparationError，记录 setup_failed | `reraise=True`，固定文本 HookContextError 向上传播 | 只记录停止原因；不执行 finish |

不捕获并吞掉 `CancelledError` 等 BaseException。必要检查异常仍由现有 Adapter/Configured Runtime 收尾；已有取消或首个失败原因不会被后续异常覆盖。没有新增用户审批、重试、清理循环或 Span。

## 4. 生命周期事实与数据边界

`RunSnapshot.lifecycle` 是内部不可变 `LifecycleSnapshot`，不加入公开 RunResult、REST 或 SSE DTO。字段为：

- `records`：最多最近 **128** 条不可变记录，每条仅有单 run 内递增 sequence、固定 phase、平台 scope_id、可选 iteration。
- `counts`：固定 LifecyclePhase 的累计次数；记录淘汰后计数保留。枚举最多 12 种，不按工具名称或外部 ID 建立无界字典。
- `dropped`：累计记录数减去保留条数，明确表明历史被截断。
- `observer_failures`：可选观测构造或本观测回调失败次数；不是工具/Provider 失败数。

| 原生回调 | phase |
| --- | --- |
| before_run / before_iteration | before_run / before_iteration |
| before_model_request | model_request |
| before_execute_tools / before_execute_tool | before_tools / tool_attempt |
| after_execute_tool / on_execute_tool_error | tool_success / tool_error |
| after_iteration / after_run | after_iteration / after_run |
| on_error | run_error |
| on_finally | finally；若原生 stop_reason 为 cancelled，先记 run_cancelled |

短锁保护 sequence、计数与快照；写入要求当前绑定归属同一 controller。原生并发工具 Task 共享根 controller，但其他根 run 的记录不会混入。手动激活 child scope 时保留 scope 标记；真实 SubagentManager 自动传播仍未接入。

不保留消息、prompt、参数、工具对象/名称、结果、异常正文、provider call ID、API Key 或 Trace 实例。不读取流式 token 或修改 finalize_content；不复制 usage/cost。`model_request` 是 Runner 的**逻辑请求检查点计数**，不是物理请求数；retry、fallback 和摘要模型调用继续由原有 Provider 观测计量。

`tool_attempt` 表示已经进入原生单工具回调，可能随后被检查中止；`tool_success/tool_error` 表示原生回调事实，不意味着外部事务已提交或回滚。没有把这些计数包装成预算或账单。

`on_finally` 每个 Hook 实例幂等，采用无 await 的短临界区，取消时无需额外异步资源。生命周期结束不等于资源已释放；它不调用 controller.finish，也不改变成功/失败优先级。owner 完成终态后拒绝新增事实，迟到回调不能重新打开已完成 run。

## 5. 强制检查的实际边界

ExecutionContextHook 在 SDK 调用前验证构造绑定，并在 before_run、before_iteration、before_model_request、before_execute_tools、before_execute_tool 检查：

1. 当前 controller 与该 Hook 的 controller 是同一个对象。
2. 当前 RunContext 与构造时对象一致。
3. controller 仍是 running。
4. 提供原生迭代上下文时，session_key 等于现有 `agentcore:<platform session_id>`。

这能使当前受管 Runner 在上下文缺失、身份不一致或记录停止后，于下一个已接入检查点拒绝继续；测试验证模型调用前、工具批次前和单工具执行前均可中止。它不主动取消已经在执行的模型/工具任务，也不提供原子并发准入。

**这不是统一工具授权或预算控制**。Registry 直接调用、MCP/插件动态注册、真实子 Agent、自建 Runner、命令提前分流、Dream/后台任务、ephemeral 跳过额外 Hook、Provider 物理重试/摘要及清理总期限等边界，继续按 Task 2.4/2.5 等任务处理。当前默认不开放 MCP 或新能力。不得以 Hook 已接入为由宣称这些旁路已修复。

## 6. 验收与代码审查

验收采用真实固定版本 AgentRunner、CompositeHook、AgentRunSpec、ToolRegistry/工具执行器及两种原生上下文；模型使用本地可控 Provider，无外部模型消费。

新增测试覆盖：

- 正常工具、ToolResult.error 和工具异常三种真实回调顺序；工具错误可恢复并最终成功。
- 原生并发工具与交错根 run 的记录隔离、有序计数和 scope 一致性。
- 普通观测回调失败、观测构造抛错/返回无效对象，业务仍成功且不泄露错误正文。
- 必要检查构造抛错/无效对象，同步和流式均不进入 SDK，bot 仍被关闭、锁被释放。
- 丢失绑定、错误原生 session、模型返回后停止、批次检查通过后在单工具前停止，均验证实际调用次数而非仅检查配置。
- Task 取消、重复 on_finally、次要 finally 异常、主检查异常保留；Hook 不抢占 owner 的终态职责。
- 超过 128 条记录后的保留/淘汰/累计计数、不可变快照和终态冻结。
- 原生 ephemeral 默认跳过与显式 opt-in 行为，明确扩展边界。
- 既有真实 SDK 同步/流式跨 Task 测试，增加每次运行开始/逻辑模型请求/finally 各一次的断言。
- 既有 Phase 1.5 真实 OTLP baseline 同时在 Harness 关闭和开启时运行，校验模型/工具 Span 数、隐私及上下文释放；本任务没有第二套埋点。

代码审查已确认：无原生源码修改；无重复 Loop/Hook bus；必要检查预构造且 reraise 已验证；没有让观测 Hook 修改根终态；无跨对外 yield 的绑定；记录有界且不持有 SDK payload；没有新增无消费的配置或扩展占位文件。工具/模型检查点的覆盖限制在第 5 节明确保留。

## 7. 实际验证结果

2026-11-19 本机实际执行，最终全部通过：

| 验证 | 实际结果 |
| --- | --- |
| 后端完整回归（启用 MySQL 与浏览器测试） | **332 passed，0 skipped**，18.85 秒 |
| 本任务 Hook 专项 | 新增 **22** 个用例，包含参数组合；已纳入完整回归 |
| 前端 Node 流解析 / Vitest | **23 + 40 passed**，无跳过 |
| 前端 vue-tsc + Vite build | 通过 |
| 后端及 scripts Ruff lint | 通过 |
| 本次相关 9 个 Python 文件 Ruff format check | 通过 |
| 前端 Prettier | 通过 |
| 三个参考项目固定指纹 | 全部通过，未修改参考源码 |
| Git diff --check | 通过 |

完整后端命令：

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
```

MySQL 用例使用随机临时测试库，浏览器测试使用本地 Chromium，OTLP 使用本机受控收集端，模型响应由可控 Provider 提供。完整回归包括原有 Phase 1/1.5 路径及开启 Harness 的真实 SDK/OTLP 探针。没有通过跳过集成测试或调用真实付费模型取得结果。

本任务范围内未遗留自动化测试失败；第 5 节列出的后续治理边界仍未实现。

## 8. 回滚与后续

本任务独立 Git commit，保留用户原有工作区和暂存区内容。关闭 HARNESS 后，新运行不装配本任务 Harness Hook；本次普通工具观测构造失败容错仍是原有观测路径的兼容性修复。无需数据库或会话迁移。

真实外部模型、远端 Langfuse 和企业 MCP 数据源未在本任务验证。后续待用户审查后进入 Task 2.4，不能提前把工具旁路、访问范围、预算、deadline、持久化恢复或前端 Harness 事件标为完成。

后续状态：Task 2.4 已按用户授权实现受限能力治理及最小原生扩展，详见 [实施记录](phase2-task2.4.md) 和 [补丁记录](upstream-patches.md)。本文件的测试数字与“未修改快照”表述保留 Task 2.3 当时的交付范围。
