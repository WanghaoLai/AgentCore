# Task 2.2：运行上下文与执行状态

状态：**已实现并通过自动化验证，待用户审查**。范围依据 [Phase 2 设计](phase2-harness-design.md)；本任务由用户“继续完成 Task 2.2”授权进入，不涉及 Task 2.3–2.12 的治理实现。

## 1. 开发前确认与修改范围

现有 Runtime 有 RunRequest/Result/Event 和双层执行锁，缺少独立的运行状态对象。POST SSE 每次 `anext()` 都可能在新 Task 执行，native `run_streamed()` 还会创建后台 Task。现有 Langfuse 已采取同 Task 进入/退出的上下文绑定，新增 Harness 必须遵守相同约束。

本次目标是建立每次运行的身份、配置、状态和资源所有权，保留 native Loop、会话目录、工具装配及公开 HTTP/SSE 协议。不增加数据库表、依赖、SDK 补丁、工具/预算/命令授权配置，也不新增空的 BudgetState、Hook 管理器或 MCP/Skill Manager。

本次没有删除文件。相比原计划，未修改 `runtime/types.py`：内部 controller 不需要进入公开 DTO，避免无意义的协议改动。

| 文件 | 修改目的 |
| --- | --- |
| [harness/context.py](../backend/app/harness/context.py) | 不可变 HarnessConfig、RunContext 及局部 scope 标识 |
| [harness/controller.py](../backend/app/harness/controller.py) | 状态机、不可变快照/终态、同 Task 绑定与停止事实记录 |
| [harness/__init__.py](../backend/app/harness/__init__.py) | 导出已实现的最小接口 |
| [runtime/configured.py](../backend/app/runtime/configured.py) | 排队/准入/构造/清理所有权、部分构造失败回收、最终状态 |
| [runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py) | SDK 调用绑定、结果/异常记录，保留现有事件投影 |
| [settings.py](../backend/app/settings.py)、[main.py](../backend/app/main.py)、[.env.example](../.env.example) | 启动时服务器开关，默认关闭 |
| [test_harness_context.py](../backend/tests/test_harness_context.py)、[test_lifespan.py](../backend/tests/test_lifespan.py) | 新增状态/并发/清理/真实 SDK 验证，并验证启动配置接入 |
| 两份 Task 2.1 文档及审查测试 | 更新当前源码锚点、历史/已实现边界和本文件链接校验 |

核心风险：跨 Task reset、SDK 子任务继承错误、取消被清理异常覆盖、成功在资源释放前被确定，以及半初始化 Provider/Loop 没有明确关闭者。每项都有下述测试，不通过则不交付。

## 2. 运行上下文与配置

服务端 `.env` 的可选设置：

```dotenv
HARNESS='{"enabled":true}'
```

默认 `{"enabled":false}`，修改后重启服务。Settings 解析并传入 ConfiguredNanobotRuntime；直接使用 Python Runtime 时显式传 `harness=HarnessConfig(enabled=True)`。这是基础状态记录开关，不代表工具准入、预算、循环检测或 MCP 已生效。请求 body 没有新增可控制此开关的字段。

HarnessConfig 使用现有 Pydantic，严格拒绝未知字段和字符串/整数伪装布尔值，实例不可变；仅包含已经实际消费的 enabled 字段。每次运行复制一份配置快照，后续服务器对象替换不改变已创建的上下文。

RunContext 包含 `run_id/session_id/tenant_id/user_id/agent_id`、配置快照、`scope_id/parent_scope_id`。它不保留 RunRequest、输入文本、system prompt、模型名称、API Key、ORM Session、工具参数或可变 metadata。SDK 仍使用原来的 `agentcore:<session_id>`，没有历史迁移。

`context.child()` 只分配新的 scope_id，并保留同一个平台 run_id 和父 scope_id。`controller.activate(child)` 使嵌套 scope 使用同一个根 controller，返回后恢复父 scope；其他 run/用户/租户的 context 会被拒绝。**本次不启动子 Agent，也未把原生 SubagentManager 自动改造成独立受管 scope**；实际子 Agent factory 接入在 Task 2.4。

## 3. 状态与终态所有权

```mermaid
stateDiagram-v2
    [*] --> created
    created --> queued
    queued --> running
    queued --> stopping: 取消或构造前失败
    running --> stopping: SDK结束或异常
    stopping --> completed: 成功且清理完成
    stopping --> failed: 执行/构造/清理失败
    stopping --> cancelled: 取消或未消费
```

controller 的方法是短锁内的同步操作，无 await、网络和数据库访问，适用于多 Task 及复制上下文的工作线程。终态对象和 snapshot 不可变；finish 幂等，后来的回调不能重开已完成运行。

`record_result()` 只记录 SDK 的暂定成功，**不立刻完成 run**。Configured Runtime 负责在 bot 关闭后调用 finish；工具/观测 Hook 不能代替资源 owner 决定终态。主要内部原因：

| reason | 终态 | 意义 |
| --- | --- | --- |
| completed | completed | SDK 成功且清理正常 |
| cancelled | cancelled | Task 取消或消费中关闭生成器 |
| source_closed | cancelled | 首事件后关闭、未执行或未消费完的所有权结束 |
| setup_failed | failed | 配置/凭据/Provider/Loop 装配失败 |
| execution_failed | failed | SDK 异常、错误结果或失败事件 |
| stream_incomplete | failed | native 流结束但没有成功/失败终态 |
| cleanup_failed | failed | 暂定成功后清理失败 |

停止原因 first-writer-wins。取消后又出现清理异常时保留取消原因，同时 `snapshot.cleanup_failed=True` 记录次要事实，不存异常原文。清理前快照的 outcome 为 None，完成后 outcome 固定。native stop_reason 经现有公开白名单过滤后单独保留；本任务不更改原生 max_iterations 的既有返回语义。

排队、实际准入、停止/清理阶段和完成时使用 monotonic 时钟记时间。没有进程级运行缓存，也不增加持久恢复；可在 SDK 回调中通过 `current_run_context()` 和 `current_run_controller()` 取得当前对象，保留引用后读取最终快照。上述对象不会被自动序列化进 API 响应、MySQL 或 Trace。

`record_stop()` 此时只是记录事实，不是强制取消、预算或工具授权入口；强制执行控制留在后续任务。没有暴露新的停止 API。

## 4. Task 与资源边界

Configured Runtime 在全局锁外标记 queued，拿到锁后标记 running。保留单 worker 串行执行，不因增加 ContextVar 就删除互斥锁。排队中的取消不调用 build_bot；只消费到 run.started 后就关闭的流，同样不创建 bot。

上下文只在以下词法作用域中绑定：

1. bot/Provider/Loop 的同步构造及部分构造失败的关闭。
2. 同步 `bot.run()` 的 await。
3. `bot.run_streamed()` 的调用/后台 Task 创建；SDK Task 自动复制该上下文。
4. SDK 句柄等待、SDK/源生成器关闭，以及最终 bot.aclose。

每次进入/退出发生在同一个 Task 内，不包住任何对外 yield。SSE consumer 在接收事件后没有新增绑定残留；内部 SDK 的后台执行与清理仍可获得同一 run。调用者原有的嵌套上下文会被正确恢复。

部分构造使用标准库 AsyncExitStack：Provider 成功创建后登记回收，Loop 成功创建后切换为 Loop 所有权，Nanobot 构造完成才转交完整所有权。Configured Runtime 退出时关闭 bot。已构造资源的失败清理由 shield 保护，避免与父任务取消冲突。此保证针对成功返回到装配层的对象；不宣称能回收任意第三方构造函数中未暴露的私有半成品。

终态和 Trace 在 SDK Task/句柄及 bot 清理之后完成；复用 Phase 1.5 的 Generation/Tool Observation，没有新增 Span 或重复 Token 统计。清理期间若收到生成器关闭，不能再尝试 yield 一个失败终态，否则 Python 会报 ignored GeneratorExit。本次对此做了明确处理和验证。

## 5. 兼容性与阶段边界

- 开关关闭时不创建 controller、不增加 Harness 绑定；原有 run/result/event schema 不变，没有为了内部状态修改 RunRequest/RunResult。
- 开关开启也不新增或屏蔽 native 工具/命令，不开放 MCP/Skill、预算或循环治理能力。Task 2.1 发现的这些缺口仍按计划解决，不能把 enabled=true 宣传为“受治理模式”。
- 业务 MySQL 消息归属、数据目录、原生上下文和会话续聊继续使用原实现；新增快照只在内存中。
- native 子任务会按 Python 规则继承上下文，但真实主子执行 scope 的分配/取消树、共享预算尚未接入。
- 尚未实现执行 deadline、清理总期限或 runtime unhealthy 隔离。shield 保护合作式取消，不能保证强杀忽略取消的代码；F17 的这部分归 Task 2.5，不以本次成功清理测试宣称已经解决。
- 本次没有为尚未实现的治理引入配置字段、状态 reason、Hook 或空模块。

## 6. 测试与验收

自动化覆盖：

| 维度 | 验证内容 |
| --- | --- |
| 配置/隐私 | strict/frozen/unknown-field、server Settings 接入、上下文无 prompt/凭据/模型配置 |
| 状态 | 受限转换、暂定成功、清理后终态、first-stop-wins、幂等 finish、线程交错 |
| 隔离 | 两 Task 交错、嵌套 child scope、to_thread 复制、scope 不匹配拒绝 |
| 同步/流式 | 开关两种模式、每个 anext 新建 Task、SDK 后台继承、无 consumer 绑定残留 |
| 失败 | setup、SDK startup/异常/失败事件、无终态 EOF、清理失败、上下文不匹配 |
| 取消 | 首事件关闭、同步/流式排队取消、SDK 运行中取消、AnyIO CancelScope、取消后清理再失败 |
| 资源 | 实际 SDK RunStream drain/close；隔离进程模拟 Loop/Facade 构造失败回收上一 owner |
| 真实 native | 固定 editable SDK、原生 Loop/Runner/Provider 基类、同步后流式同会话历史续聊、真实后台上下文 |
| Langfuse 回归 | 重用已有受控 HTTP/OTLP 基线，在 enabled=true 下再验证成功/流式/工具/Anthropic/断线/导出失败等场景 |

真实 native 测试的模型响应由进程内 Provider 提供；观测基线使用本机受控 HTTP 服务，均不调用外部模型、不发布到远端 Langfuse。MySQL/浏览器全回归使用现有临时库流程。

验证命令：

```sh
.venv/bin/python -m pytest -q backend/tests/test_harness_context.py
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
.venv/bin/python -m ruff check backend scripts
.venv/bin/python scripts/verify_upstreams.py
```

前端仍运行 `npm test`、`npm run build`、`npm run format:check`。

### 最终实测结果

| 检查 | 结果 |
| --- | --- |
| 后端全回归，开启现有 MySQL/浏览器开关 | **309 passed，0 skipped，18.03s** |
| 本任务上下文/状态/清理测试 | **37 项全部通过**，含隔离进程真实 SDK 和 Harness 开启的观测基线 |
| 源码/文档审查验证 | **125 项通过**，107 个源码锚点及三个 Markdown 文件的本地链接有效 |
| 前端测试 | Node SSE 23 + Vitest 40 = **63 passed** |
| 前端 build/typecheck、format:check | 全部通过 |
| Ruff check（backend/scripts）、变更 Python 文件 format check | 全部通过 |
| 三个参考源码快照 | 指纹验证通过，未改动 native SDK |
| Git 差异检查 | 无空白错误；已有用户暂存内容保持原样 |

第一轮完整回归为 306 passed；代码审查进一步补齐了 SDK 首次失败与句柄二次清理失败的优先级用例，最终三项新增回归与修正后全量 309 passed。不是用跳过测试规避错误。

### 代码审查结论与未解决范围

已核对：无 ContextVar token 横跨对外 yield；实例身份/配置无可变请求或凭据引用；SDK 任务复制与 consumer 绑定恢复一致；全局锁在资源清理后释放；首失败/取消先记录，次要清理失败独立标记；成功在资源 owner 收尾后才确定；观测只复用原有 Span 且完成一次。已发现并修正的两个边界是生成器关闭期间不得再 yield，以及 SDK 失败不得被后续句柄清理错误覆盖。

自动验证未发现本任务范围内的未解决失败。保留的阶段限制包括：单 worker 串行执行、无跨进程持久状态、没有真实子 Agent scope 自动分配、没有工具/命令强制治理、没有执行/清理 deadline 和清理失败后的 worker 隔离。这些有明确后续任务，未以本次测试结果宣称完成。真实外部模型、远端 Langfuse、真实企业 MCP 不在本次验收范围。

本任务可回滚独立 Git commit；关闭 HARNESS 可停止新上下文/状态记录。部分构造资源回收和生成器关闭修正保留为 Runtime 的兼容性修复。Task 2.3 后续已由用户授权实施，新增生命周期 Hook 详见 [实施记录](phase2-task2.3.md)；本文件测试数字保留 Task 2.2 的历史验收结果。
