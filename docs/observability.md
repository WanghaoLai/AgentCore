# Phase 1.5：Langfuse 基础可观测性

适用于当前 AgentCore 0.1.0、单 worker、本地可信开发环境。本阶段建立执行基线，不提供评测中心、Prompt 管理或监控前端，也不增加数据库表。

## 源码审查与接入边界

实际版本：nanobot 0.4.1（仓库快照）、FastAPI 0.124.4、Langfuse 4.18.0、OpenTelemetry SDK 1.45.2、OpenAI Python 3.55.1；完整版本见 `backend/requirements-local.lock`。

当前调用链是 `prepare_chat → ChatRun → ConfiguredNanobotRuntime → NanobotRuntimeAdapter → nanobot`。MySQL 保存业务归属和用户可见消息；模型上下文仍由 nanobot 原生存储维护。SSE 传输层每次 `anext()` 创建一个任务，nanobot 的 `run_streamed()` 还会创建自己的后台任务，因此不能把一个上下文管理器横跨异步生成器的 `yield`。

本次依据的实际接口：

| 源码 | 已有能力与使用方式 |
| --- | --- |
| `references/nanobot/pyproject.toml` | 原生可选依赖 `langfuse>=4.7.0,<5.0.0`；平台限定到已验证的 4.18.x |
| `nanobot/providers/openai_compat_provider.py` | `_ensure_client()` 根据 `LANGFUSE_SECRET_KEY` 选择 `langfuse.openai.AsyncOpenAI`；Chat Completions 和 Responses SDK 调用复用原生 Generation，不再包一层 Generation |
| `nanobot/providers/openai_codex_provider.py` | 原生 Generation 已存在；当前平台的服务商目录没有开放 Codex，因此本次未宣称验证 Codex |
| `nanobot/providers/base.py`、`nanobot/llm_usage/models.py` | `set_llm_call_observer()` 收到无消息正文的 `LLMCallRecord`；仅用于当前没有原生 Langfuse 的 Anthropic 路径，保留原生调用时间及 Token |
| `nanobot/agent/hook.py` | `before_execute_tool`、`after_execute_tool`、`on_execute_tool_error`；仅消费生命周期，不读取参数、结果、异常正文 |
| `nanobot/nanobot.py`、`sdk/streaming.py` | 使用现有 `hooks`、`run/run_streamed`、`aclose`；清理 SDK 任务后再结束 Trace |

参考项目没有修改，许可证和源码指纹保持原样。Langfuse 的公开接口同时核对了[Python SDK 文档](https://python.reference.langfuse.com/langfuse)和[OpenAI 原生集成文档](https://langfuse.com/integrations/model-providers/openai-py)。

## 配置与启动

在项目虚拟环境安装更新后的依赖，保留当前 SDK 源码安装：

```sh
.venv/bin/python -m pip install -r backend/requirements.txt
# 需要完全复现本地验证环境时，改用 backend/requirements-local.lock。
```

在已被 Git 忽略的 `.env` 中配置：

```dotenv
OBSERVABILITY_ENABLED=true
LANGFUSE_PUBLIC_KEY=你的项目公钥
LANGFUSE_SECRET_KEY=你的项目密钥
LANGFUSE_BASE_URL=http://localhost:3000
```

自建服务填写实际地址；Cloud 使用项目所在区域的地址，例如 EU 为 `https://cloud.langfuse.com`。不把密钥写入配置页面、Git 或文档。重启 `./start.sh` 后生效。默认 `OBSERVABILITY_ENABLED=false`；缺配置、可选依赖导入失败或客户端初始化失败时降级为关闭，并输出固定诊断，不打印异常原文。

启停是**启动时配置**：nanobot 缓存 OpenAI 客户端类型，Langfuse 也按项目缓存资源，不支持运行时热切换。平台启动时统一设置原生追踪开关，强制关闭媒体上传，并在创建首个模型客户端前初始化脱敏客户端。不要在同一个进程提前创建其他 Langfuse 项目的客户端，或另外叠加 OpenAI 自动埋点。

## 能看到什么

每个实际进入 Runtime 的请求创建一个 `agentcore.agent` 根 Observation，涵盖共享执行锁等待、SDK 执行和资源释放。模型调用为 `agentcore.generation`，工具调用为 `agentcore.tool`，父节点都是同次运行的根节点。工具自身失败后 Agent 可以继续并成功完成，两个状态分别记录。

- Trace ID：Langfuse/OTel 的 32 位十六进制标识。
- Run ID、Session ID、Agent ID、Tenant ID：服务器生成的 UUID；Run ID 与 MySQL 消息的 `run_id` 一致，可用 metadata 查询。
- User ID：使用本地 JWT 签名密钥进行 HMAC-SHA256 匿名化，不上传邮箱、姓名或原始用户 ID；更换签名密钥会改变别名。
- Token：保留 SDK 返回的非负统计；OpenAI 的 `prompt_tokens/completion_tokens` 统一为 `input/output`，Anthropic 使用原生统计。根 Observation 保存累计输入、输出、总 Token；未报告的取消请求不伪造统计。
- 耗时：根 Observation 为完整 Runtime 耗时，Generation 为模型调用耗时，Tool 为生命周期耗时。Anthropic 使用 `LLMCallRecord` 的真实开始时间与持续时间。
- 失败：固定错误标记、失败/取消状态；不上传异常原文或堆栈。

普通 `/api/v1/chat` 成功响应增加 `run_id`、`trace_id`；关闭或降级时 `trace_id=null`。SSE `run.started.data` 在启用时增加 `trace_id`，现有 Fetch 客户端可以继续消费。无需监控页面即可按 ID 在 Langfuse 项目中查找。Trace ID 不额外写入 MySQL，数据库仍通过 Run ID 关联。

参数校验、认证失败等尚未进入 Runtime 的请求不创建 Agent Trace。断线前完全没有消费 Runtime 的请求也可能没有 Trace；业务消息的取消状态仍由原有 `ChatRun.close()` 负责。

## 隐私、降级与生命周期

平台采取不采集内容的策略：不上传用户输入、提示词、模型回答、推理、工具参数/结果、工具原始 ID、HTTP 凭据和任意 metadata。SDK 早期 mask 仅允许固定状态和数字指标；媒体上传强制关闭。最终 `SafeExporter` 再复制并过滤每个 Span，清除输入输出、模型参数、事件、异常堆栈、链接、原始 resource 和 instrumentation scope 等扩展数据，保留关联标识、时间、状态、Token。

模型名称转换为稳定 HMAC 别名，工具 Observation 使用统一名称，避免把用户填写的配置或模型生成的名称当作安全字符串上传。因此当前不能依赖模型原名自动计算费用，也不能按原始工具名分析。此阶段不提供费用统计。Langfuse 的项目密钥只用于其服务的鉴权，不进入 Trace 内容。nanobot 原始内容日志继续关闭；会打印原始异常的 Langfuse/OTLP SDK 日志被抑制，平台诊断只使用固定消息。

平台没有重新生成原生 Generation。一个轻量 OTel Processor 跟踪尚未结束的子 Span：取消、异常或原生流式生成器没有正常收尾时，在 SDK 任务被回收后结束现有 Span。结束过程幂等，排队取消也释放根 Trace。OTel 上下文仅在同一个任务内进入和退出；创建 SDK 流任务时继承根上下文，避免不同 SSE `anext()` 任务之间泄漏。

导出由 Langfuse 后台批处理承担，请求路径不做鉴权检查、不等待服务端入库、不执行 flush；网络超时为 2 秒，关闭时最多等待 3 秒。服务不可达、导出抛错或队列丢弃只影响观测数据（导出失败输出固定告警），允许丢失遥测，不补发 Agent 执行。单进程退出、强制杀进程时不保证全部 Trace 送达。SDK 或 Provider 调用失败仍按原有 HTTP/SSE 错误协议处理。

## 文件与验收

主要实现为 `backend/app/observability/{service,privacy,hooks}.py`。生命周期接入 `main.py`，关联身份接入 `services/chat.py`、`runtime/types.py`，执行接入 `runtime/configured.py`、`runtime/adapters/nanobot.py`。观测模块没有业务表迁移，也没有修改前端产品流程。

2026-11-20 的 [Phase 2 收敛](phase2-convergence.md) 修正工具口径：Harness 启用时，仅实际进入 Tool.execute 才创建既有工具 Span，原生 before_execute_tool 不再创建该 Span；Registry 直调、并发、错误与取消同样覆盖。执行前拒绝仅在根 Span 导出 tool_blocked_policy/loop/input/budget/state 五种固定非负整数，不增加 Generation 或 usage。关闭 Harness 时保持原有原生生命周期 Hook。前端的 tool.started 仍是请求事实；后续 Task 2.10 已用独立版本化事实显示“已拦截”和实际执行；本地 Span 验收不等于远端 Langfuse 服务已验证。

[Task 2.7](phase2-task2.7.md) 额外复用原生 ContextCompactionEvent，在已有根 Trace 上增加 context_compactions_started/succeeded/failed/cancelled 四种固定非负整数。平台独占 native MessageBus 的 outbound_recorder 仅观察 phase，不保留 ID、上下文、摘要或异常，不增加 Span/Generation/usage。观察故障不影响执行；观测关闭时仍执行上下文和预算检查。Task 2.10 已实现前端事实流，Task 2.11 的最终汇总与关联见下节。

```sh
# 真实 SDK、本地受控 OpenAI/Anthropic 端点、内存采集器；默认不连接 Langfuse 服务
.venv/bin/python scripts/observability_baseline.py --output .local/observability-baseline.json

# 明确选择后，才将已经过滤的测试 Span 发到 .env 配置的 Langfuse，并查询合成 Trace 验证入库
.venv/bin/python scripts/observability_baseline.py --publish --output .local/observability-service-baseline.json

# 全量回归：MySQL 测试只使用自动创建及删除的 agentcore_test_* 临时库
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/pytest -q
cd frontend
npm test
npm run build
npm run format:check
```

专项测试覆盖：早期屏蔽、最终白名单、真实 OTLP 编码和本地 HTTP 传输、错误日志不含敏感标记、初始化/导出/结束异常降级，以及真实 SDK 的普通对话、SSE、工具成功/失败、Anthropic、并发关联、普通/SSE 错误、执行中断连、排队取消、关闭开关。

提交的受控基线见 [phase1.5.json](baselines/phase1.5.json)。固定端点每次返回输入 10、输出 3 Token，工具回合需要两次模型调用，总计 26 Token。记录用于比较后续 Harness 改造的事件、调用数量、Token 及清理行为。耗时包含本地初始化、排队和清理；普通首轮含冷启动成本。它是单次受控执行样本，不能作为真实模型性能、回答质量或生产容量结论。基线记录 SDK/依赖版本和Runtime 与观测源码指纹，升级依赖后应重新采样并说明变化。

后续可在这一执行边界上增加 Harness 阶段 Span 与受控对照样本。生产级多租户隔离、分布式队列上下文、持久化导出保障仍不在当前阶段范围。

## 本次验收记录

2026-11-19：后端 **147 项通过**，其中观测专项 17 项；前端 **63 项通过**（23 项流解析、40 项组件/状态测试），类型检查、生产构建、格式检查通过。`pip check`、三份参考源码指纹、Alembic schema 检查通过，未发现新增迁移操作。

使用本地已有连接配置验证了真实 Langfuse 服务：鉴权、OTLP 接收、按合成 Trace ID 查询均通过；查询到 Agent 与 Generation 两条关联记录，输入输出为空且结束时间完整。全过程使用受控模型端点，未调用真实业务模型。基线脚本中的固定导出失败告警来自故障注入用例，是预期行为。


## Task 2.11：Harness 追踪与计量

2026-11-20，详见 [实施记录](phase2-task2.11.md) 和 [受控基线](baselines/phase2.11.json)。保留原根 Trace、原生 Generation、实际工具 Span；根仅追加最终预算/停止枚举、排队/执行/清理毫秒数、Loop 和清理事实 metadata，不新增 usage_details 或重复 Generation。报告/估算/预留 Token 分开解释，不能把根汇总、tool_blocked 与 Generation 用量重复相加。

工具 Span 的 tool_call_id 与受管 UI 时间线的公开随机 ID 对应，scope_id/parent_scope_id 只接受 UUID；原生/provider 调用 ID 不导出。真实子 Agent 仍关闭，不能把父字段当作真实子任务验收。已完成 Trace 拒绝新 Span，已有悬挂记录继续按原逻辑结束。

```sh
# 默认仅本机受控模型、知识 MCP、内存与真实 OTLP HTTP 编码；不连接远端项目
.venv/bin/python scripts/observability_baseline.py --harness --wire --output .local/harness-observability.json
```

该命令验证业务研究、预算拒绝、稳定失败循环、排队超时、并发、错误、取消、导出故障及关闭观测后的相同预算结果。21 个受控场景导出 58 个 Span，经本机 HTTP/protobuf 接收并核对层级和敏感 canary；知识研究为 3 Generation / 2 工具 / 39 报告 Token。它是观测与治理一致性证据，不是模型质量或生产性能结论。

本轮未再次调用 --publish，远端服务的新字段入库与查询不声称已验收；上节 Phase 1.5 的远端结果是历史记录。持久观测开关、密钥和服务地址没有改动，真实远端验收可由管理员显式选择执行原 --publish 流程。

## Phase 2 当前范围阶段验收

[Task 2.12 验收报告](phase2-acceptance.md) 汇总六组确定性对照、组合故障、真实 HTTP 重连与平台全回归。继续复用本体系；本轮全回归重新执行本机 OTLP/隐私/去重场景，未远端发布，也未重新验收远端新字段查询。实验中的合成报告 Token 与本机耗时只校验执行口径，不作为真实模型质量、费用账单或生产容量结论。

## 持久化任务追踪

任务详情按 Run 提供可复制的 Trace ID。使用 Langfuse 的 Trace 元数据 `task_id` 查看同一 Task 的多代次，`run_id`、`task_generation` 和 `agent_id` 可定位执行。已有 Tool Span 的观察元数据 `tool_execution_id` 对应任务详情的 MySQL 工具执行凭据。核对最终交付时，以 MySQL 的 Task 状态和 `result_committed` Checkpoint 为准。 [Task 3.8 设计与验收](phase3-task3.8.md)
