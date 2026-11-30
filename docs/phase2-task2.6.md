# Task 2.6：Loop Detector 无效循环检测

状态：**已实现，实际验证见第 8 节，待用户审查**。依据用户“完成 Task 2.6”授权，继承 [Task 2.4](phase2-task2.4.md) 的工具准入和 [Task 2.5](phase2-task2.5.md) 的根预算/期限。本任务不开放新工具、真实子 Agent 或 MCP，不进入 Task 2.7。

2026-11-20 收敛：已完成本地业务库迁移和真实启动验收，工具观测现按 5 次实际执行/5 个工具 Span/3 次拦截验收，见 [收敛记录](phase2-convergence.md)。下文第 8 节保留本任务当时的 8 个尝试 Span 历史口径与测试数字。

## 1. 开发前确认与方案

已核对本地固定源码：nanobot [tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py) 在已准备工具执行前有外部查询重复防护，执行后有 workspace/SSRF 分类与升级提示；[runtime.py](../references/nanobot/nanobot/utils/runtime.py) 没有跨通用工具的结果停滞检测。既有防护保持原样，不重复实现 URL/路径规则。

Task 2.4 的 execute_prepared/interceptor 已覆盖主 Runner、直接 Registry 调用、受限视图和晚注册；因此在平台 interceptor 里执行前判断、执行后记录即可，无需新 Agent Loop、Hook 总线或原生补丁。强制检查不放入普通观测 Hook，拒绝必须发生在真实 Tool.execute 之前。

[Learn Claude Code Hooks](../references/learn-claude-code/s04_hooks/code.py) 展示扩展与执行边界；[DeerFlow LoopDetection](../references/deer-flow/backend/packages/harness/deerflow/agents/middlewares/loop_detection_middleware.py) 的分页反例说明，把窗口量化会误伤不同页。这里保留精确参数与结果，不把“调用频繁”直接等同于无进展，也不移植 LangGraph middleware 或持久 loop-cap channel。

[原生 runtime context](../references/nanobot/nanobot/runtime_context.py) 在 turn 输入处解析，不能据此假设每个工具迭代都会重新注入。实际采用：公开 register_runtime_context_provider 注册一次固定策略提示；动态告警和软拒绝通过 ToolResult 投递。真实 SDK 测试校验消息正文中的策略提示一次、工具调用/结果始终配对。

核心风险：仅凭重复参数误伤轮询/写入、参数粗归一化误伤分页、结果/异常签名泄漏、并发迟到结果污染新进展、硬停止被普通错误转换吞掉、缓存无限增长，以及新终止原因无法落库。

## 2. 文件与范围

无删除文件，无新依赖，三个参考项目源码和指纹均不变。

| 文件 | 本次修改 |
| --- | --- |
| [harness/loops.py](../backend/app/harness/loops.py)（新增） | 无 SDK 依赖的有界 HMAC 证据、scope 隔离、重复/ABAB 模式、进展代次和快照 |
| [harness/context.py](../backend/app/harness/context.py) | 服务器开关及有序阈值，严格验证、冻结配置 |
| [harness/controller.py](../backend/app/harness/controller.py) | 每 root 拥有 detector、不可变快照、loop_detected；finish 清除历史和密钥 |
| [harness/governance.py](../backend/app/harness/governance.py) | 原生执行前/后接入，固定告警、拒绝及明确透传控制异常；固定策略 context provider |
| [runtime/configured.py](../backend/app/runtime/configured.py)、[runtime/types.py](../backend/app/runtime/types.py)、[runtime/privacy.py](../backend/app/runtime/privacy.py) | 注册公开 context provider，安全投影和错误码白名单 |
| [0005_loop_stop_reason.py](../backend/alembic/versions/0005_loop_stop_reason.py)、[db/schema.py](../backend/app/db/schema.py)、[db/async_engine.py](../backend/app/db/async_engine.py) | 仅扩展错误码 CHECK 与启动版本；不改写历史、不新增表/列 |
| [test_loop_detector.py](../backend/tests/test_loop_detector.py)（新增） | 确定性模式、误伤反例、容量/隐私、真实 Registry/SDK 与 Span 收尾 |
| [test_platform_mysql.py](../backend/tests/test_platform_mysql.py)、[test_harness_context.py](../backend/tests/test_harness_context.py) | 新原因落库/降级保护，更新旧 facade 替身的真实 context 扩展接口 |
| [.env.example](../.env.example)、审查文档/锚点与审查测试 | 配置、实现边界、验收与迁移说明 |

## 3. 配置及当前能力

HARNESS.enabled 默认仍为 false，关闭时保留原功能。启用后循环检测默认开启，服务器设置示例：

```dotenv
HARNESS='{"enabled":true,"loop_detection":true,"loop_warn_after":3,"loop_deny_after":5,"loop_stop_after":8}'
```

修改后重启，新 run 使用冻结快照。请求不能覆盖。可仅关闭 loop_detection 做受控对照，Task 2.4 的授权与 Task 2.5 的预算/期限继续生效。

阈值必须满足 `2 <= warn < deny < stop <= 16`，布尔/字符串不能伪装整数。固定历史容量 32 大于阈值加有限采样宽限，不会因窗口过小永远无法触发。没有加入未被消费的任意工具 allowlist、无限轮询豁免或新的管理框架。

当前治理仍只允许受限的原生 MessageTool。**成功发送/写入的常量确认不能证明无进展，因此不按重复结果硬拦**；当前生产可直接触发的主要是重复发送失败及失败振荡。只读停滞和采样语义通过原生 read_only 元数据实现并测试，尚未因此开放文件、查询或 MCP 能力。

## 4. 证据、模式与分级行为

进入顺序为有效 RunContext → 原有授权/目标校验 → loop admission → tool budget reserve → 有界原始执行 → outcome 记录 → budget settle / ticket 释放。授权拒绝、native 参数错误或原生防护已提前拒绝的路径不伪装成已执行工具；仍受模型预算/原生机制约束。

证据包括稳定能力身份（精确类型模块/类名与注册工具名）、精确规范 JSON 参数、结果类别及结果 HMAC。字典键排序，保留大小写、路径、分页偏移和数字类型，不删除“看起来不重要”的参数。原生 prepare_call 的参数解包先完成，包装形式不会重置身份；晚注册同能力的新对象也不以 object id 清空历史。

- 重复模式：相同参数和相同失败，或只读调用返回相同结果，形成连续后缀。
- ABAB：两种稳定调用/结果在后缀中交替，至少四次证据；不同分页参数连续向前不会命中。
- 结构化错误码存在时以该码区分错误类别，避免私密错误详情变化破坏稳定分类；无错误码时比较完整有界结果。异常使用类型与原始 args 的有界编码，不调用任意对象 repr 或格式化异常正文。
- 成功副作用视为进展并重置；同一个只读调用结果变化或从失败转为成功也重置。错误类型变化本身不当作业务进展，因而可检测同参数的错误振荡。
- 迟到的读取/错误结果若属于进展之前的代次，丢弃其循环证据，避免覆盖已经观察到的新状态。它仍消耗原有工具预算。

```mermaid
flowchart TD
    A[授权后的拟执行调用] --> B[有界参数签名和当前 scope 证据]
    B -->|允许| C[预算预留 原始执行]
    C --> D[原始结果分类和有界签名]
    D --> E[记录证据或重置进展]
    E -->|达到 warn| F[保持结果语义 附固定告警]
    B -->|已知模式达到 deny| G[原生 ToolResult.error 不执行不扣工具预算]
    B -->|持续拒绝达到 stop| H[根 loop_detected 控制异常]
```

默认重复失败顺序是：前 5 次执行，第 3 次结果带一次告警，第 6/7 次在执行前软拒绝，第 8 次拟调用停止根 run。软拒绝后模型可改变策略或给出最终答复；拒绝次数推动 hard stop，不把拒绝伪造成新的工具执行结果证据。低阈值 ABAB 或已完成的并发批次不会跳过软拒绝阶段；已获准在途调用可能完成，无法撤销其副作用。

同 scope、同 episode 告警一次。正常字符串/ToolResult 在原始结果后附固定说明，保留原生 is_error/error_code。普通异常达到告警时返回固定错误 ToolResult；取消、预算和明确控制异常直接传播，不作为“又一次相同工具错误”统计。未知复杂结果不改变业务值，不用截断前缀假装已确认相同。

## 5. 有限只读采样与检测边界

只读工具必须由可信装配声明 native read_only；连续采样间隔至少 50ms 时，最多扣除 3 次只读重复证据作为宽限，之后仍按正常阈值判定。忙等没有额外宽限。默认最多允许 8 个无变化的低频样本，下一相同调用软拒绝；状态变化重置 episode。没有无限 poll 名称白名单或任意客户端声明字段。

这是有限采样容忍规则，无法推断任意业务的“仍值得等待”。合法长轮询应由未来受管工具实现明确的单次等待/状态变化契约，而非无限重复 Tool calls。未开放的轮询工具没有被提前装配。

只看参数无法判断业务进展；成功副作用、超长/不透明结果、永远变化的参数/错误详情都不保证检测出来。不能把同结果理解成外部事务回滚或任意写入的幂等证明。没有模型/工具调用的纯文本循环也不在本检测器内，根尝试、轮次和期限继续兜底。没有承诺所有循环在第 8 个外部副作用前停止。

## 6. 容量、隐私、并发与释放

每 root 生成进程内随机 HMAC-SHA256 key，不跨 run 复用，不持久化/导出；调用和结果有不同域分隔。每 scope 最多 32 条固定大小摘要，最多 16 个 scope，整个 root 最多 32 个活跃 ticket；达到容量后必要检查失败，不以静默 LRU 淘汰使循环逃逸。指纹处理在短锁外，状态切换在锁内，无 await。

签名前预检最大 32KiB、1024 节点、12 层与有界整数，拒绝非法浮点、键、编码及循环/超深结构。参数超限执行前返回固定 loop_input_rejected，不执行工具、不消耗工具预算；结果超限/不透明则记录为无法比较并清除旧证据，依靠预算与期限继续约束。不会做截断签名而制造相同前缀误判。

进展代次防止乱序完成重新带回过期错误。只在已有证据上拒绝，首批并发在没有结果时仍可能获准，数量受 pending 上限与工具预算共同约束。hard stop 在锁内设置根 detector 的停止闩锁，其他 scope 无法继续获准。

RunSnapshot.loops 仅有 completed/warnings/denials/hard_stops/rejected_inputs/unknown_outcomes/scopes/history_entries/pending_calls；不含工具名、参数、结果、错误码原文、签名、密钥或客户端 ID。unknown_outcomes 包括无法比较及过期的并发结果。没有新增 Span、Generation、token/cost 统计或对外事件种类。

ticket 在成功、错误、取消、预算拒绝和异常路径均释放；根 finish 清空所有 scope/历史/ticket 并擦除 key 引用，晚到回调不重新创建历史。未完成的物理资源仍由 Task 2.5 的 RunResources 持有，不能把 loop.pending_calls 为零解释为外部资源已强制结束。

## 7. 终态、数据库迁移与回滚

loop_detected 是固定根停止原因，使用明确的 LoopExecutionError 透传 native ToolExecutionAborted/ExecutionControlError 边界；不会被普通工具错误转换或 native fallback 当作可重试错误。既有首原因/清理失败优先级不变，owner 在清理后确定失败；下一模型尝试被根停止状态拒绝。

同步 Runtime 抛固定安全异常，HTTP 仍保持原有通用 502 响应；SSE 返回固定 run.failed + code/stop_reason=loop_detected。ChatRun 原有白名单投影扩展该原因，消息历史保存 failed 和安全 code，保留部分文本。

新增 [0005](../backend/alembic/versions/0005_loop_stop_reason.py) 仅以单个原子 MySQL ALTER 扩展 ck_messages_error_code，保留 0004 和旧迁移/初始 SQL，升级后版本为 0005_loop_stop_reason。**部署前需备份并按现有流程升级到 head，再启动新版**，包括 HARNESS=false 的部署：

```sh
.venv/bin/alembic -c backend/alembic.ini upgrade head
```

本任务只对随机测试库运行迁移，未修改业务库。无新原因记录时可降级 0005；已有 loop_detected 记录时拒绝降级，不自动改写历史。MySQL 跨多个迁移的 DDL 无法整体事务回滚，因此旧 0004 拒绝数据降级的测试使用真实 Operations 上下文直接验证其数据 guard，并单独验证 0005 的版本保持。回滚代码前需先确认数据库兼容或选择经审查的恢复方案，不能仅回滚代码让版本检查失配。

## 8. 代码审查与真实验证

专项覆盖重复/ABAB、结构化错误、键顺序/数字类型、分页和路径、进展与采样、迟到结果、scope/根隔离、容量、输入和结果边界、取消与故障注入、受限视图/晚注册/参数解包、并发拒绝，以及真实 SDK 同步/流式的告警恢复和 hard stop。

真实 SDK 测试验证：每次模型请求前所有 tool_call/result 配对；正文固定策略提示一次；默认 hard stop 时模型实际调用 8 次、工具真实执行 5 次；告警恢复时 4 次模型/3 次工具；SSE 不含私密 payload；已有工具观测每次尝试仅开始/结束一次，hard stop 未结束的观测由原 owner 收尾，终态一次。

代码审查确认：不重新实现 native Loop/Registry/上下文压缩，不新增上游补丁；动态告警经已存在的原生结果通道消费；普通观测与必要治理仍分离；不移除/伪造已执行工具历史；不把未知结果、成功副作用或分页差异简单判成循环。

最终自动验证结果（2026-11-19）：

| 验证 | 真实结果 |
| --- | --- |
| 全量后端 `AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q` | **610 passed，0 skipped**；包含随机 MySQL 测试库、迁移升级/空库降级/有数据拒绝降级、同步/SSE 持久化、本地 OTLP 和浏览器回归 |
| Loop Detector 专项 `backend/tests/test_loop_detector.py` | **51 passed**；已包含在全量结果，不重复累加 |
| Loop Detector 与源码审查文档联合验证 | **192 passed**；51 项专项和 141 项源码/文档审查，已包含在全量结果 |
| 固定 nanobot Registry、Runner 工具执行及 Loop session policy 三组原生回归 | **83 passed**；独立于平台 610 项 |
| 前端 `npm test` | **23 Node + 40 Vitest passed** |
| 前端 `npm run build`、`npm run format:check` | 均通过 |
| `ruff check backend scripts`、本次 14 个 Python 文件 `ruff format --check` | 均通过 |
| `scripts/verify_upstreams.py`、`git diff --check` | 三个固定参考快照及差异检查均通过 |

验收测试使用本地模型替身驱动真实 SDK、工具注册表和平台执行路径，不调用付费模型。专项调试时发现策略提示计数把原生消息元数据中的副本也算作正文，已修正测试为只统计实际消息正文；随后专项及全量均通过。没有已知测试失败或跳过项，仍保留第 5、9 节列明的业务检测边界。

## 9. 后续边界

按 AGENTS.md 形成独立 commit，保留用户既有工作区与暂存内容。无新依赖、管理服务或复杂持久恢复；完整回滚包括 0005 与启动版本/调用侧，已有失败历史不能静默擦除。

保持真实子 Agent/MCP/插件开放边界，当前没有新增用户可调用能力或沙箱。未验证真实付费模型、远端企业 MCP、长时间业务轮询或任意成功写入的业务进度。Task 2.7 的上下文/共享记忆与命名空间治理仍待审查后实施。
