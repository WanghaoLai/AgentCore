# Task 2.5：Budget Controller 执行预算控制

状态：**已实现，真实验证见第 8 节，待用户审查**。依据用户“继续完成 2.5”授权进入；保留 [Task 2.4](phase2-task2.4.md) 的工具/命令治理，不进入 Task 2.6，不开放真实子 Agent 或 MCP。

## 1. 开发前确认、范围与风险

基于本地固定 nanobot 实际源码核对：Runner 的 before_model_request 是逻辑请求；native retry、fallback 叶子、原生收尾和摘要另有 Provider 调用。set_llm_call_observer 在调用后发生且异常被隔离，不能作为准入。OpenAI-compatible 和 Anthropic 已禁用客户端 SDK 自动 retry，但 native attempt 仍不等于物理 HTTP 请求。

Task 2.4 已有统一工具 interceptor 和子任务创建前拒绝。Task 2.2/2.3 的 RunController 保留根身份、首停止原因和清理后终态；原生 RunStream/Loop 的 close 没有总期限。流式对外 yield 可能跨 Task，不能把绑定或 asyncio.timeout 作用域横跨整个生成器。

本次目标：根共享的模型尝试/授权工具调用预算、原子预留与幂等结算、Token 预留及下一次调用阈值、排队/执行/清理独立期限，以及清理失败后的 worker 隔离。主要风险是并发多放行、重复统计、未知 usage 被当零、控制异常被 retry/fallback/收尾吞掉、超时取消反而无限等待，以及资源仍在运行却释放身份或继续准入。

不增加生产/开发依赖、数据库表、价格表、持久化恢复或审批系统。不改写主 Loop、重试算法、摘要算法或 Langfuse 埋点。

## 2. 文件变更

本次没有删除文件。

| 文件 | 修改目的 |
| --- | --- |
| [harness/budget.py](../backend/app/harness/budget.py)（新增） | SDK 无关的根账本、预算异常和不可变快照；短锁内原子 reserve/settle |
| [harness/resources.py](../backend/app/harness/resources.py)（新增） | 有界等待、共享清理截止时间、Task 及未释放资源的强引用所有权 |
| [harness/context.py](../backend/app/harness/context.py) | 只加入实际消费的服务端限额与期限，冻结且严格校验 |
| [harness/controller.py](../backend/app/harness/controller.py) | 根账本/资源 owner、运行中 stop_reason、预算快照与固定终止原因 |
| [harness/governance.py](../backend/app/harness/governance.py) | 模型尝试准入、工具预算及结算；原生控制异常适配 |
| [runtime/configured.py](../backend/app/runtime/configured.py) | 安装模型 interceptor，排队期限，部分/完整装配清理限时，worker 隔离 |
| [runtime/adapters/nanobot.py](../backend/app/runtime/adapters/nanobot.py) | SDK/流读取/等待的有界执行、流句柄清理，保持 yield 外无绑定 |
| [runtime/types.py](../backend/app/runtime/types.py)、[runtime/privacy.py](../backend/app/runtime/privacy.py)、[.env.example](../.env.example) | 固定安全错误投影、错误码白名单和现有配置说明 |
| [services/chat.py](../backend/app/services/chat.py) | 同步/流式预算原因按白名单保存，保留部分内容与幂等终态 |
| [0004_harness_stop_reasons.py](../backend/alembic/versions/0004_harness_stop_reasons.py)、[db/schema.py](../backend/app/db/schema.py)、[db/async_engine.py](../backend/app/db/async_engine.py) | 仅扩展消息错误码 CHECK，升级版本检查；不新增表/列，不改写历史数据 |
| [test_platform_mysql.py](../backend/tests/test_platform_mysql.py) | 迁移往返、拒绝丢失原因的降级、同步/流式原因落库及部分文本保留 |
| nanobot 四个文件 | U2 可选 Provider interceptor、控制异常透传与类型导入调整，详见 [补丁记录](upstream-patches.md) |
| [test_budget_controller.py](../backend/tests/test_budget_controller.py)（新增） | 真实 retry/fallback/Runner/摘要/子任务路径及所有期限、并发和结算验证 |
| [test_harness_context.py](../backend/tests/test_harness_context.py) | 必要 Provider 接口的替身更新；流句柄清理失败也必须隔离 worker |
| 审查测试、源码锚点、版本指纹及本记录 | 记录真实变更和剩余边界，不把新 API 冒充上游原有接口 |

## 3. 配置与计量口径

默认 HARNESS.enabled 仍为 false；关闭时原有执行方式保留。开启后 Task 2.4 的受限能力和本任务预算共同生效；服务器设置修改后重启，请求不能覆盖：

```dotenv
HARNESS='{"enabled":true,"max_model_attempts":40,"max_tool_calls":100,"max_total_tokens":null,"queue_timeout_s":30.0,"execution_timeout_s":120.0,"cleanup_timeout_s":5.0}'
```

| 字段 | 默认 | 实际语义 |
| --- | --- | --- |
| max_model_attempts | 40 | 每个 retry-managed Provider safe-call 前获准的尝试总数；零表示不允许模型尝试 |
| max_tool_calls | 100 | 策略允许后预留的原生工具调用数；工具执行错误也消耗，零表示不允许执行 |
| max_total_tokens | null | 可选的总 Token 阈值；启用时预留输入估算与本次最大输出，返回 usage 后结算 |
| queue_timeout_s | 30.0 | 从 controller.queue 到获得 worker 的等待期限；超时不构造 bot |
| execution_timeout_s | 120.0 | controller.start 后的单调时钟绝对期限，包括 SDK 和工具/模型等待 |
| cleanup_timeout_s | 5.0 | 首次清理开始后的单一绝对期限，覆盖执行排空、源/句柄和 bot/Provider |

整数和布尔不能混用；计数为非负整数，Token 阈值为正整数或 null，期限为有限正数。上限计数限制在 10000，避免配置出不受控的大量预留。配置在每次 RunContext 创建时复制冻结。

模型指标明确为 **native attempt**，不是 iteration、逻辑请求或 wire_requests。请求前验证失败且没有进入 safe-call 的路径不消耗模型尝试；获准后即计一次，不因失败或取消返还总次数。Provider 内部 Responses compaction、Anthropic 协议降级或原生同一次调用中的额外发送，不计为第二个 native attempt；本任务未实施 U3。

真实子 Agent 创建继续被 Task 2.4 的 before_spawn 和工具策略关闭，因此实际子任务上限是 **0**。没有加入一个能填大于零却不起作用的 child 配置。预留账本在根 controller 上，手动 child scope 和受控原生子 Agent Provider 重放共用同一个账本；这不等于真实子 Agent 生命周期已开放。

## 4. 原子预留、结算与 Token

BudgetLedger 不持有 prompt、参数、结果、Tool/Provider、Trace 或凭据；只保存计数、截止时间和活跃 reservation 的种类/预留 Token。根 RunSnapshot.budget 是不可变事实快照，内部使用，不修改公开 usage DTO 或增加另一套账单导出。

```mermaid
flowchart TD
    A[原生 Provider safe-call 或已授权工具] --> B[有效根绑定及运行状态]
    B --> C[锁内检查截止时间 次数和 Token 可用量]
    C -->|拒绝| D[记录首停止原因并抛原生控制异常]
    C -->|预留 ID| E[有界等待原始执行]
    E --> F[finally 按 ID 结算一次]
    F --> G[释放活跃预留 保留已发生尝试数]
```

锁内不 await，不运行 tokenizer/网络/数据库。模型和工具的总次数在 reserve 时增长，包含尚未结束的预留；不能因两次并发都看到旧值而多放行。settle 从活跃集合移除一次，重复结算没有额外效果。关闭根账本后不再准入。

Token 限制开启时，复用 native estimate_prompt_tokens_chain，先得到正输入估算，再在锁内从总阈值扣除已知结算和所有并发预留。剩余输出小于一个 Token 则拒绝，否则把本次 kwargs.max_tokens 收紧到可用值；不修改 Provider.generation。无法估算输入、已发生未知 usage，或存在无法计量完整输入的不透明 Provider 续接状态时，调用前返回 usage_unavailable。

结算复用同一次 LLMResponse.usage 的 reported_tokens / estimated_tokens 分区，各累加一次。没有 observer 也可结算；不会 setter 覆盖原有 Anthropic Generation observer。中途取消、错误无 usage 或零 usage 都计为 unknown_usage_calls，total_tokens 显式为 null；模型仍在执行时该总量也为 null，活跃预留另列。不拿零假装实际无消费。未开启 Token 阈值时未知 usage 仍保留，后续尝试受次数与时间约束；开启阈值时阻止下一次调用。

返回的实际 usage 可能超过本地估算，账本如实记录并阻止下一次调用。**不承诺供应商账单或物理 wire 硬上限**，不做费用换算。API usage 仍是原生运行结果的口径，预算快照额外覆盖 retry/摘要尝试，两者不能混加。

## 5. 原生准入扩展与异常边界

U2 新增可选 `LLMProvider.set_llm_call_interceptor`，在每次 _safe_chat / _safe_chat_stream 的普通错误转换区外调用。没有 interceptor 时执行原来的逻辑。FallbackProvider 把它转传主 Provider 和延迟创建的 fallback 叶子，常规 retry 调用链只在叶子计数，不重复计算 wrapper。

BudgetExecutionError 同时兼容 U0 的 ToolExecutionAborted 与已有 ExecutionControlError。Provider safe-call、fallback 的错误转换和“迭代耗尽后的额外收尾”明确透传 ExecutionControlError，防止转成 LLMResponse/ToolResult 后继续重试。没有使用 BaseException 强行穿透控制。为安全复用已有控制异常，execution_policy 的纯类型 InboundMessage 导入移入 TYPE_CHECKING，消除 Provider → bus → Provider 循环。

摘要 archiver 保留原生 raw checkpoint 降级，但预算 stop flag 已写入根 controller，后续模型和工具准入仍拒绝。历史 Goal 策略、命令直达摘要和 Dream 继续不装配/提前拒绝，不能绕开此路径。受控原生 child Runner 重放也使用已经安装在共享 Provider 上的 interceptor。

保留原有 ToolObservationHook、OpenAI 原生集成和 Anthropic 只读 observer；本任务不创建 Span/Generation、不复写 usage observer，不依赖导出成功来执行预算。预算内部预留或结算失败均固定中止下一次执行，不能当观测失败容错。

## 6. 执行期限、清理和 worker 隔离

RunResources 对每次异步等待创建有所有权的 Task，使用 asyncio.wait 的绝对剩余期限；超时先记录根 stop，再请求取消，避免 asyncio.wait_for 等待不响应取消的任务而无限阻塞。Task 完成回调消耗异常但不打印私密详情；未结束 Task 及资源有强引用，绝不声称已经关闭。

模型/工具执行、bot.run/run_streamed 创建、stream source 的下一项和 handle.wait 都受同一个执行截止时间约束。每次绑定和等待在同一个 Task 内结束，**不跨对外 yield 保留 ContextVar token 或 timeout 作用域**。排队 timeout 只包 lock.acquire，作用域在进入执行前退出。

开始清理后源/句柄/完整 bot 和部分装配 Provider/Loop 的关闭共用一个 deadline，不是各自重新获得 5 秒。先取消并排空已拥有的执行，再执行关闭；持续取消不能重置清理期限。成功仍在 owner 清理结束后确定。

清理超时、关闭抛错或仍有待结束资源时，Configured Runtime 保留整个 RunResources 在 _quarantine，拒绝所有后续运行，包括已经排队的调用；手动把 Harness 开关关闭也不能绕过。互斥可释放以便排队请求收到固定失败，但没有复用有未释放资源的 worker。没有自动重试关闭、偷偷丢掉 Task 或后台宣称恢复；应由宿主进程生命周期回收该 worker。

执行期限在异步等待与执行准入点生效；不能抢占阻塞事件循环的同步 Python、强杀线程/远端服务或撤销已发生副作用。流式 consumer 停在 yield 时，对外资源 owner 保留运行租约；恢复读取/断连收尾时按原绝对期限处理，已安装的模型/工具准入仍不会获得新的期限。没有把客户端停止消费解释为资源已自动释放。

## 7. 停止语义与代码审查

新增固定内部原因 budget_exceeded、deadline_exceeded、usage_unavailable、queue_timeout、cleanup_timeout、worker_unavailable。快照在 stopping 阶段也能读取 stop_reason；首失败/取消优先，次要 cleanup_failed 独立保留。根 finish 关闭后续准入，终态仍幂等。

流式保持原事件种类，失败终态只投影固定 code/stop_reason/message。超时清理不能留下先前暂存的 run.completed；若之前已取消/失败，清理超时不改写首原因。同步 Runtime 抛固定安全异常；HTTP 同步接口仍保持原有 502 通用错误响应，消息历史保存安全原因。不暴露 provider 错误、Token 输入、密钥或原始结果。命令拒绝仍使用 Task 2.4 的 command_not_available。Harness 开启时，原生 max_iterations 明确视为 budget_exceeded，保留 native_stop_reason=max_iterations，不再产生成功终态；关闭时保留原有兼容行为，四种同步/流式组合均有回归。

ChatRun.finish 增加固定错误码白名单，未知代码回退 agent_execution_failed；同步异常与流式终态都保存，status 仍使用原有 failed/cancelled。中途文本保留、usage 未知不填零。数据库新增 0004 仅扩展 ck_messages_error_code，旧错误码/角色/终态约束保持；使用一个 MySQL ALTER 原子替换 CHECK。初始 SQL、历史 checksum 和原有迁移文件不改写。

代码审查补齐两处边界：必要 Provider setter 的旧测试替身必须实现真实接口，使 partial-facade 测试确实到达 facade；句柄关闭失败后，即使 bot 关闭成功，也保留资源并隔离 worker。检查确认无新持久化设施、无跨 yield 绑定、无重复埋点、无真实子任务开放和无预算之外的工具授权变化。

## 8. 自动化验证

验收使用真实固定 native Provider safe-call/retry、FallbackProvider、AgentRunner、Consolidator、SubagentManager 及 SDK，模型采用受控 Provider/本机服务。刻意不响应取消的测试协程由测试释放退出，不作为生产恢复方案。

专项包括：线程抢最后名额、并发 child scope、原子 Token 预留/输出收紧、幂等结算、真实 reported/estimated/unknown、不透明输入拒绝、工具错误计数与策略拒绝不扣预算、重试/流式 retry/fallback、额外收尾、raw 摘要降级、受控原生 child 预算共享、无输出期限、排队取消、部分构造清理、SDK/Provider 关闭超时、共享清理期限、取消不响应时保留所有权、关闭失败后 worker 禁用，以及原有 Span 和隐私回归。

2026-11-19 最终实际结果：

| 验证 | 结果 |
| --- | --- |
| 后端完整回归（启用 MySQL / 浏览器） | **556 passed，0 skipped**，20.88 秒 |
| 预算专项 | **48 passed**，包含在完整回归 |
| 本机 MySQL 验证 | 新增一项综合测试，覆盖同步/SSE 的 8 种代码、部分文本、未知代码回退、迁移空库往返与有历史时拒绝降级；通过 |
| 原生 retry / fallback / Consolidator / child contract / Runner | **247 passed** |
| 原生 usage observer / 客户端 retry 默认值 / Anthropic 降级 | **31 passed，1 skipped**；跳过的是平台未开放的 Bedrock 可选依赖用例，见下文 |
| 前端 Node / Vitest | **23 + 40 passed**，无跳过 |
| vue-tsc + Vite build / 前端 Prettier | 通过 |
| backend 与 scripts Ruff lint / 本次相关 22 个 Python 文件格式 | 通过 |
| 源码锚点 / 文档链接 / 参考项目指纹 | 通过；nanobot U2 四文件补丁明确记录，另两个参考项目未变 |
| Git diff --check / 用户暂存区二进制 patch 比较 | 通过，原有暂存内容保留 |

完整后端命令：

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
```

原生回归使用 pytest-asyncio 及 `-o asyncio_default_fixture_loop_scope=function`；上述两批共 278 项通过。`test_bedrock_disables_sdk_retries_even_with_environment_attempts` 原生使用 importorskip("boto3")，当前未安装该可选依赖。平台 Provider 校验不开放 Bedrock，本任务未加入无使用场景的 AWS 依赖，未把此用例算作已验收；当前平台实际 Provider 的预算/重试与观测路径均通过。

第一轮完整后端 548 passed，预算快照/已过期等待和重复取消补查后 550 passed；随后补齐原生 max_iterations、消息原因持久化/0004 迁移与已过期空闲队列拒绝，最终完整回归 556 passed。本任务范围内没有遗留测试失败。新迁移仅在随机测试库验证，没有修改现有业务库；模型、OTLP 与浏览器使用本机受控服务，无真实模型费用。

## 9. 回滚与未解决范围

本任务独立 Git commit，保留用户原有工作区/暂存区内容。回滚应同时包含 U2、调用侧、测试与指纹；不能移除原生接口却保留启用的调用侧。默认 HARNESS=false 可保留原功能，但已隔离的 worker 必须通过宿主生命周期回收，不能以切换开关恢复。

**部署前需要升级数据库到 0004_harness_stop_reasons**，包括 Harness 关闭的部署；启动仍严格验证版本。本次仅在随机测试库执行迁移，没有改动现有业务库。沿现有部署流程备份并停止旧应用后执行：

```sh
.venv/bin/alembic -c backend/alembic.ini upgrade head
```

0004 对无新原因数据的 downgrade 已测试；如果数据库已有 Harness 原因记录，降级会在修改前拒绝，避免丢失原因。此时不能只 revert 代码后直接启动旧版，需选择已审查的兼容回滚或备份恢复方案。本任务不自动覆盖错误码或删除历史。

真实子 Agent 创建和企业 MCP 仍关闭；未实施 U3 wire 计量、价格表/成本硬限额、分布式预算、持久化恢复、线程强杀或多租户沙箱。没有验证真实付费模型账单或远端企业 MCP。Task 2.6 待审查后执行。

后续状态：Task 2.6 已按用户授权接入循环检测及 0005 安全原因迁移，详见 [实施记录](phase2-task2.6.md)。本文件保留 Task 2.5 的历史测试数字和当时版本；部署命令 upgrade head 将升级到当前最新版本。
