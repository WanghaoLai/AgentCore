# Task 2.4：工具治理与统一执行约束

状态：**已实现，验证结果见第 8 节，待用户审查**。2026-11-19，依据用户“继续完成 2.4”授权进入。仅实现本任务；预算、执行期限和真实子 Agent 开放不在范围内。

2026-11-20 收敛：下文保留本任务原始验证口径。工具 Span 起点随后迁至真实执行边界，执行前拦截改为固定根计数，见 [收敛记录](phase2-convergence.md)；不表示真实子 Agent/MCP 已开放。

## 1. 开发前确认、目标与风险

依据 [源码审查](phase2-source-audit.md)、[Phase 2 设计](phase2-harness-design.md)、[Task 2.3](phase2-task2.3.md) 及本地实际源码：

- 普通主 Agent 原有 7 个工具包括 Goal、跨会话及子任务工具；关闭 exec/file/web 不足以构成授权。
- Runner 准备参数后直接执行 Tool.execute，Registry.execute 并非统一入口；SessionPolicy 过滤还会创建无策略的 Registry。
- SubagentManager 自建工具 Registry 和独立 Task；Dream/命令可在 Runner Hook 前分流。
- MCP 工具、资源和提示词依赖原生 wrapper 身份来重连及清理；通用 Tool 代理不透明。
- `before_execute_tool` 和观测 Span 不能代替所有执行入口的准入；`tool.started` 可能早于实际执行。

目标是让当前平台管理的 Runner、直接 Registry 调用、受限视图和动态注册统一准入；SDK 前使用真实 Router 拒绝原生命令；未完成生命周期/预算集成的子任务在创建前拒绝。

主要风险为控制异常被普通错误转换吞掉、动态/临时 Registry 丢失策略、检查之前已有副作用、跨 run 身份串扰、MCP 类型破坏和默认能力变化。验收必须验证原始工具调用数、文件变化、原生 session/后台 Task、模型请求数及资源释放，而不是只验证配置或 Hook 被调用。

## 2. 文件与修改范围

本次无删除文件、数据库迁移或生产依赖新增。仅增加运行上游异步测试所必需的开发依赖 pytest-asyncio。

| 文件 | 修改目的 |
| --- | --- |
| [harness/governance.py](../backend/app/harness/governance.py)（新增） | 每 run 策略、命令分类绑定、native interceptor 和子任务创建 guard |
| [harness/context.py](../backend/app/harness/context.py) | 不可变服务器 denied_tools，严格校验 |
| [harness/controller.py](../backend/app/harness/controller.py) | policy_denied 内部停止原因 |
| [runtime/configured.py](../backend/app/runtime/configured.py) | 构造治理对象，注入原生 Registry/factory/guard，绑定真实 Router；治理模式不安装 Goal 执行策略 |
| [runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py) | 必要准入缺失即失败；同步/流式 SDK 调用前校验命令 |
| [runtime/types.py](../backend/app/runtime/types.py) | 固定 command_not_available 流式失败投影，无新增事件种类 |
| [.env.example](../.env.example) | 更新既有开关的治理语义 |
| nanobot 四个文件 | U0、最小 U1，详见 [原生补丁记录](upstream-patches.md) |
| [test_tool_governance.py](../backend/tests/test_tool_governance.py)（新增） | 原生执行边界、目标校验、命令、MCP、子任务和资源验证 |
| [test_harness_context.py](../backend/tests/test_harness_context.py)、[test_harness_hooks.py](../backend/tests/test_harness_hooks.py) | 旧测试替身显式装配必要准入；保留原失败/取消断言 |
| [observability_baseline.py](../scripts/observability_baseline.py) | 治理开启时使用实际允许的原生 MessageTool 类型及受控 IO 测试体，不给生产策略加入测试后门 |
| [requirements-dev.txt](../backend/requirements-dev.txt)、[本地锁定清单](../backend/requirements-local.lock)、[pytest.ini](../pytest.ini) | 运行原生异步回归所需测试插件与 loop scope |
| 两份审查文档、Task 2.3 状态注记、版本清单及审查测试 | 已实施边界、真实源码锚点、补丁/文档链接和测试结果 |

## 3. 配置与能力兼容性

默认仍为 `HARNESS='{"enabled":false}'`，Phase 1/1.5 原生装配保留。开启后，Task 2.2/2.3 上下文与 Hook 之外，**本任务的严格能力范围同时生效**。配置为服务器启动设置，修改后重启，不能由聊天请求覆盖：

```dotenv
HARNESS='{"enabled":true,"denied_tools":["message"]}'
```

`denied_tools` 默认空元组；JSON 字符串数组转为不可变元组，元素继续严格检查。它只收窄已审查的能力，不是任意工具 allowlist；空列表也不会开放 MCP、插件、Goal 或子任务。没有未消费的 allow_all 或审批配置。

| 能力 | Harness 关闭 | Harness 开启 |
| --- | --- | --- |
| 普通模型聊天、同步/流式与会话历史 | 原行为 | 保留 |
| message | 原行为 | 仅精确原生 MessageTool 类型、当前原生 session/目标，无附件，且未被 denied_tools 禁用 |
| read_session / search_sessions / send_session_message | 原行为 | 固定 policy_denied，不查询/发送目标会话 |
| create_goal / update_goal、历史 Goal 自动续跑 | 原生 Goal 装配 | 不装配 Goal 工具及 GoalExecutionPolicy，避免历史 Goal 自动产生额外行为 |
| subagent 的 create/send/check 等 | 原行为 | 工具拒绝，manager 创建入口亦拒绝，不分配子 session/Task |
| 未知插件、名称冒充、原生类型子类 | 原行为 | 默认拒绝；工具名称本身不代表可信来源 |
| MCP tools/resources/prompts | 平台原本未装配 | 仍未装配；即便晚注册原生 wrapper 也会被拒绝 |
| 已注册原生命令 | 原生 SDK 行为 | SDK 前固定拒绝，所有当前命令均不透传 |
| 未知 slash 文本，如 /tmp/a.py | 普通文本 | 复用 Router，仍作普通文本 |

message 的“当前目标”来自原生 RequestContext，检查 session_key 等于 `agentcore:<platform session_id>`；参数中的 channel/chat_id 只允许省略、空值回退或精确等于当前目标。没有原生上下文时不信任工具实例的 fallback target；非空 media 一律拒绝。工具仍只向 native bus 投递，平台没有新增 channel consumer 或投递保障，也未改变原生成功发送可能抑制最终回复的语义。

本次没有声称已隔离 Agent 共享记忆或 workspace 私密内容。禁用跨会话工具是明确的能力收紧，后续上下文与命名空间治理继续在 Task 2.7 处理。

## 4. 统一工具执行边界

```mermaid
flowchart TD
    A[Runner prepare_call 与 native Hook] --> C[Registry execute_prepared]
    B[Registry execute 与原生参数校验] --> C
    C --> D[当前 run 绑定与运行状态]
    D --> E[可信原生类型 名称禁用及目标范围]
    E -->|允许| F[原始 native Tool.execute]
    E -->|策略拒绝| G[ToolResult.error policy_denied]
    D -->|绑定或治理失效| H[ToolExecutionAborted 明确透传]
    C -->|Tool 已替换或移除| H
```

新增 native API 是本次记录在案的 U0 补丁，不冒充上游原有接口：

- `ToolRegistry(execution_interceptor=...)` 接受异步执行 interceptor。
- `execute_prepared(tool, params, call_id=...)` 执行原生已经校验的调用，并要求该 Tool 仍以同一身份注册；不二次校验、改写参数或复制 Tool。
- `restricted(disabled_names)` 按原生 SessionPolicy 复制可见工具集合，保留同一 interceptor 和 Tool 对象。
- Registry.execute 与 Runner 的已准备路径复用上述边界；动态注册无需额外镜像或包装。

策略拒绝返回固定原生 ToolResult.error，业务可选择继续；原生调度器依照原有行为转为提示文本，并在 tool event 保留 error_code。原始工具执行计数为零。执行控制失效抛出 GovernanceUnavailable（ToolExecutionAborted 子类），原生 Registry 和执行器明确透传，阻止把失效治理当作普通工具错误继续尝试。

治理内部普通异常转为固定安全控制异常，不保留异常正文；只在准入部分捕获，允许后的原生工具错误仍由原生恢复逻辑处理。CancelledError 保持传播；无新的重试、线程、并发调度器、预算扣减或超时循环。首个停止原因仍由 controller 保留，最终状态仍由资源 owner 在清理后确定。

## 5. 命令、Goal 与子任务边界

生产代码由 build_bot 保留真实 `loop.commands.command_name` 引用，绑定到本次治理对象；Adapter 不读取 bot._loop，也不另造 slash parser。没有 classifier、classifier 抛错或治理对象缺失时不调用 SDK。文件无副作用测试在 bot 装配完成后建立快照；已有 SOUL/原生存储初始化属于装配行为，不作为命令 handler 已执行的证据。已注册命令的大小写、空白、@bot 和错误参数变体均按相同 Router 分类。

同步 Runtime 抛出固定 NativeCommandDenied；流式返回原有 run.started 后的 run.failed，固定 code 为 `command_not_available`。原始命令及错误详情不进入公开错误。API 仍可保存失败的业务消息；本次不把这个平台记录与原生 handler 的 session/配置/文件副作用混为一谈。

治理模式不安装 GoalExecutionPolicy，因此历史 Goal 不会自动续跑。保留原生 /goal 的命令注册以正确拒绝该输入，禁止通过未知命令转成 prompt 后分流执行。Dream 及可信 shell 入口也因命令被拒而不可达；未启动额外后台服务。

最小 U1 在 manager._create_task 最前面调用同步 before_spawn，先于 bus admission、session、任务记录及 create_task；spawn 和 run_inline 共用该边界。子工具 Registry 通过 factory 获得同一根策略；无绑定或已结束根 run 不可装配。**真实子 Agent 创建始终关闭**；没有添加无消费的 child Hook factory，也未实现 scope/Hook/预算全链路传播。与原设计的差异和原因见补丁记录。

## 6. 可观测性与安全边界

继续复用 ToolObservationHook 与既有 Provider/OTLP 观测，不增加工具 Span、Generation 或 usage 计数。单工具拒绝仍产生原生失败回调；`tool.started` 和 lifecycle.tool_attempt 仍不代表工具已经执行。新命令 code 复用现有 run.failed 结构，没有新增前端事件协议。

OTLP fixture 在治理模式下使用精确 MessageTool 原生类型，只有工具 IO 测试体被替换为常量成功/错误，避免真实 message 发送触发原生回复抑制；类型、schema、interceptor、SDK、Provider 请求和导出路径仍真实。真实 MessageTool 的目标投递另有不替换实现的专项测试。生产允许列表没有测试工具名称或额外例外。

统一入口约束可信进程内工具执行；任意插件的构造、schema 校验和 legacy context setter 仍是可信 Python 代码，不是沙箱。持有原始 Tool 的代码自行调用 tool.execute、联网或写文件不受此入口约束。平台未把 raw Tool、显式 tools=、ephemeral、manager、MCP 或可信 websocket shell 暴露为业务 API；生产没有全局 monkeypatch 或 Tool 通用代理。

## 7. 测试与代码审查

自动测试覆盖：

- Runner/原生调度器和 Registry 直调同一 interceptor，原生参数只校验一次；无 interceptor 时正常/错误兼容。
- 受限视图、真实 SessionPolicy 的 Loop 路径、晚注册、并发工具批次、Tool 替换后的失效准备结果。
- 原生 MessageTool 同目标允许；跨目标、附件、无原生上下文、服务端禁止、未知同名 Tool 与类型冒充拒绝。
- 丢失绑定、另一根 run、停止状态、治理内部异常、缺失 classifier 和 classifier 异常，原始执行/SDK 调用为零。
- 18 类全部已注册原生命令 × 3 种输入变体 × 同步/流式，共 108 组真实装配与文件、模型、后台无副作用检查。
- 子工具 Registry 继承根策略；manager.spawn/run_inline 创建前拒绝，子 session/Task/运行计数不增加。
- MCP tools/resources/prompts 晚注册拒绝，同时原生身份、长服务器名归属、重连刷新及清理正常；另运行原生 HTTP MCP 重连测试。
- Configured Runtime 命令失败后 Provider 关闭且锁释放，下一次普通聊天仍成功；既有取消/资源回收、HTTP/SSE、MySQL/浏览器和 Langfuse 全量回归。

代码审查确认：原生补丁限四个文件；公开 SDK 和 native 对象复用；必要检查不依赖容错 Hook 工厂；所有普通工具入口命中同一策略；命令和子任务创建前拒绝；没有新增生产依赖、占位文件、审批系统或第二套持久任务恢复。

## 8. 真实验证结果

2026-11-19 本机最终结果：

| 检查 | 实际结果 |
| --- | --- |
| 后端完整回归，启用 MySQL/浏览器 | **502 passed，0 skipped**，19.47 秒 |
| Task 2.4 治理专项 | **163 passed**；已包含在上述完整回归 |
| 受影响原生回归 | **343 项通过**：341 项本机回归 + 2 项 HTTP MCP 重连 |
| 前端 Node 流解析 / Vitest | **23 + 40 passed**，无跳过 |
| vue-tsc + Vite build | 通过 |
| backend / scripts Ruff lint | 通过 |
| 本次相关 Python Ruff format check | 17 个文件通过 |
| 前端 Prettier、Git diff --check | 通过 |
| 当前固定源码指纹 | 全部通过；nanobot 四文件补丁明确记录，另两个参考项目不变 |
| 原有暂存区 | 与开工时二进制 patch 比较一致，未纳入本任务 |

完整后端命令：

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
```

原生回归范围为 tests/tools 的 test_tool_registry、test_mcp_tool，以及 tests/agent 的 test_runner_tool_execution、test_loop_session_policy、test_subagent、test_subagent_control、test_subagent_lifecycle、test_subagent_consolidator_contract、test_mcp_connection、test_mcp_reconnect_crash。最初缺少 pytest-asyncio 时异步测试无法执行，安装开发依赖后运行；341 项通过，另 2 项因沙箱禁止绑定本机端口失败，随后在允许该测试端口的环境复测 **2 passed**，不是跳过。可用 `-o asyncio_default_fixture_loop_scope=function` 显式选择原生回归 fixture loop scope。

第一轮完整后端为 465 passed；最终审查补齐三种原生命令、命令覆盖完整性及敏感内置工具双入口测试后，完整回归为 502 passed。初期测试还纠正了对原生调度器 error_code 投影和 SessionState.set_policy 接口的假设，均以真实源码和运行结果为准。OTLP fixture 的原生 message 回复抑制冲突按第 6 节修正。

本任务范围内没有遗留测试失败。MySQL 使用随机测试库，浏览器使用本地 Chromium，模型/OTLP 使用受控服务，无真实模型费用。

## 9. 回滚与未解决范围

按 AGENTS.md 创建本任务独立 commit，保留工作区既有用户文件及暂存内容。完整回滚方法见补丁记录。关闭 Harness 可恢复原有能力装配；已启用 Harness 的部署升级到本任务后会受到第 3 节的明确能力收紧。

Task 2.5 的模型/工具预算、执行及清理 deadline、不可清理 worker 隔离尚未实现。真实子 Agent、企业 MCP、插件能力、持久人工审批和多租户沙箱没有开放。未验证真实付费模型或远端企业 MCP；不承诺阻止可信 Python 任意代码副作用、外部事务回滚或所有物理请求账单上限。完成审查后再进入 Task 2.5。

后续状态：用户已授权 Task 2.5 并完成预算与期限实现，详见 [实施记录](phase2-task2.5.md)。本文件保留 Task 2.4 当时的测试及未开放范围。
