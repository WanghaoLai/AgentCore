# Task 2.11：复用 Langfuse 的 Harness 追踪增强

2026-11-20，基线为 Task 2.10 提交 `400bec3`。沿用 Phase 1.5 观测实例、native Generation、ToolExecutionObserver 和 SafeExporter；不启动第二套 Tracer，不新增 Generation 路径，不开放真实子 Agent。

## 开发前问题与修改范围

Phase 1.5 已有根 Trace、原生模型 Span、真实工具执行 Span 和 payload-free 导出；后续任务已有工具拦截/压缩/MCP 固定计数，但缺少最终 Harness 停止原因、预算事实、排队/执行/清理分解及 UI 调用到工具 Span 的关联。旧 exporter 只接受少数数值/status，新增字段必须显式白名单，不能透传任意 metadata。

修改 [observability/service.py](../backend/app/observability/service.py)、[privacy.py](../backend/app/observability/privacy.py)、[hooks.py](../backend/app/observability/hooks.py)、[configured.py](../backend/app/runtime/configured.py)、[governance.py](../backend/app/harness/governance.py) 与 [现有基线脚本](../scripts/observability_baseline.py)；新增 [Harness 观测专项](../backend/tests/test_harness_observability.py)，扩展原 OTLP 负例、源码/文档测试和 [阶段基线](baselines/phase2.11.json)。侧栏将预算账本计数明确标为“工具准入次数”，避免截止点前预留但未执行时误解为真实调用。无 native 修改、新依赖或数据库迁移。

主要风险是把汇总重复计为模型用量、重复工具 Span、错误父级/跨请求上下文、原始调用 ID 或异常泄漏、取消后悬挂 Span、观测故障影响准入。验收使用真实 SDK/模型 HTTP 协议、真实知识 stdio MCP、Langfuse SDK、内存 exporter 和本机 OTLP HTTP 编码接收器；比较 Span 数、实际预算、父子 ID 和敏感 canary，不用打印对象代替 wire 验证。

## 最终事实与计量口径

Runtime 在资源收尾和 controller.finish 之后、原 Trace.finish 之前，把不可变 RunSnapshot 汇总至同一个根 Span。summary 幂等且普通异常 fail open；不改变最终状态。所有 Token 数和尝试/工具次数来自已有 BudgetLedger，不从 Span 反推执行准入。

| 元数据 | 来源与解释 |
| --- | --- |
| harness_enabled、scope_id、parent_scope_id | server policy 与运行作用域；ID 只接受 UUID，根 parent 为空时不导出 |
| stop_reason、native_stop_reason | controller 最终原因与有限原生停止枚举；未知原文丢弃 |
| queue_ms | queued → admitted；未准入时截止 stopping，不包含后续清理 |
| execution_ms | admitted → stopping，包含本次构造/连接/执行，不是纯模型耗时 |
| cleanup_ms | stopping → finished，覆盖既有资源收尾 |
| model_attempts、tool_calls | 根预算预留成功即计入；截止点竞争时可能没有进入实际调用，不能代替工具 Span 或 wire RPC 数 |
| budget_reported_tokens、budget_estimated_tokens、budget_reserved_tokens | 报告、估算和仍预留的 Token 分开；不合并成精确费用 |
| budget_unknown_usage_calls、budget_active_reservations | 未知用量与未结算预留；隔离中的未知工作不伪造为零 |
| loop_warnings、loop_denials、loop_hard_stops、loop_rejected_inputs、loop_unknown_outcomes | 原 Detector 的有界事实，不能与 tool_blocked_loop 重复相加 |
| observer_failures、progress_dropped_events、cleanup_failed | 最终已记录故障、省略事实数和清理失败标记；不影响权限 |
| mcp_configured/connected/failed | 复用本 run 初次 native readiness 的控制器计数，不新增连接健康轮询 |

既有 tool_blocked_* 和 context_compactions_* 继续使用同一根 Trace，MCP 字段同名覆盖为同一事实，不作增量相加。根 input/output/total_tokens 仍是原结果诊断 metadata；**根 Span 不新增 usage_details**。只有真实 Generation 的 usage_details 作为模型用量，不能把根预算或汇总再次作为 Generation 加总。

queue/execution/cleanup 使用同一 controller 单调时钟和既有时间戳；根 duration_ms 保留原总耗时。分段求和允许整数毫秒取整差异和 Trace 初始化开销。不会把所有执行时间声称为模型 latency。

## 关联、生命周期与隐私

ToolExecutionObserver 继续只在实际 Tool.execute 周围创建/结束一次 Span。受管路径复用 Task 2.10 每次调用的公开随机 UUID，导出 tool_call_id，与时间线对应；直接调用无 UI ticket 时生成独立本地 UUID。原生/provider ID 只作旧观察路径的内部查找键，即使格式碰巧是 UUID 也不会被当成公开关联 ID。权限/预算/Loop 拒绝只有已有固定原因计数，不新增工具执行 Span。

工具 Span 读取当前执行上下文的 scope/parent UUID，OTel parent 仍关联既有根 Trace；模型 Generation 保留 native 父级，不另复制模型埋点。当前生产没有真实 child scope/Agent Span，根作用域关联已经验证；手工构造作用域不等于通过 G-CHILD，不宣称真实子 Agent 用量/生命周期验收完成。

RunTrace 完成后拒绝新的 tool_start/child/generation，防止迟到回调重新打开 Span；已有未结束 Span 仍由原 finish 收尾，迟到结束不重复统计。旧缺省行为、OpenAI 原生 instrumentation、Anthropic payload-free observer、排队取消/执行断开和资源隔离保持原边界。Root Trace 包含排队时间，不增加“排队 Generation”。

早期 mask 和最终 sanitize_span 共用有限字段投影：非负整数、固定状态/停止枚举、UUID；拒绝 bool 冒充计数、负数、任意 decision 文本和非 UUID ID。input/output、工具结果、参数、异常栈、provider ID、凭据、原始模型名与 SDK resource 继续丢弃或按原规则匿名化。新增字段不放宽 headers/env、事件或任意嵌套字典的导出。

## 实测与复现

最终后端全回归 **760 passed，0 skipped**（启用 MySQL 与真实浏览器验收）；前端 **30 项流协议测试 + 45 项组件测试通过**，类型检查、生产构建、格式检查通过。最后重建前端后的真实 HTTP/SDK/浏览器验收另行 **1 passed**，覆盖能力配置、研究工具链、策略拒绝、Loop 停止与刷新、取消、只读角色及移动端。Ruff、上游指纹和源码/文档锚点检查通过。

新增 [基线实测记录](baselines/phase2.11.json) 共 **21 个场景、58 个 Span、32 次合成 Provider 请求、16 批本机 OTLP HTTP 导出**。保留原正常/SSE/工具成功失败/Anthropic/并发/错误/排队取消/断开/导出失败/关闭观测场景，并增加真实 Skill + MCP 研究、预算拒绝、稳定失败循环和排队超时；关闭 Langfuse 后再次执行同一预算拒绝，模型请求和工具执行数不变且导出为零。

```sh
.venv/bin/python scripts/observability_baseline.py --harness --wire --output .local/harness-observability.json
```

--wire 只创建本机临时 OTLP HTTP 接收器，实际经过 protobuf 编码、HTTP 发送和解析；比较导出 Span ID 集合、结束时间、父级及 Scope/调用关联。每请求最多 2 MiB、最多 128 批，最终释放 HTTP 线程和监听端口。内存/OTLP 断言同时证明 payload canary 不存在；SDK 的预期导出失败告警来自故障注入。

当前阶段基线的已知口径：知识研究 3 个 Generation、2 个工具 Span、39 报告 Token；模型预算为 1 时 1 个 Generation/1 个工具，第二次模型尝试不进入 Provider；稳定失败循环为 8 个 Generation、5 个工具 Span、104 报告 Token 后 loop_detected；排队超时为 0 Generation/0 工具。成功写类动作按既有 Loop 设计视作进展，因此循环夹具使用稳定失败，不修改生产检测规则迎合测试。

本轮不运行 --publish，真实远端 Langfuse 项目的新字段入库/查询未重新实测；Phase 1.5 的历史远端验收不冒充本轮结果。管理员若要实测，可按 [观测操作说明](observability.md) 显式使用 --publish；该开关才会发送已经过滤的合成 Span。当前自动验收不需要远端凭据或付费模型。

## 交付边界

真实子 Agent 自动 scope/Hook/根预算传播仍由 G-CHILD 单独验收，保持关闭。Task 2.12 的完整对照/消融和阶段验收尚未实施；本基线是观测一致性与隐私证据，不是模型质量、Token 节省率或生产容量结论。wire 精确计费、费用硬上限、复杂持久恢复、持久审批和多租户进程沙箱继续排除。

回滚本任务完整提交，连同投影、调用侧、基线和测试一起恢复；不单独删白名单却留下未验证字段。没有改变持久 OBSERVABILITY/HARNESS 配置；观测开关继续按原启动语义生效，数据/现有数据库无需回滚。
