# Task 2.12：Phase 2 当前开放范围验收

2026-11-20，实施起点 `3445b93`。用户明确授权当前根运行、受限原生工具、只读知识 MCP 和可信 business-research Skill 的阶段验收；真实子 Agent 继续关闭。本文区分当前范围的自动验收、未开放能力和未执行的外部验证，不以任务编号或用例数量替代能力验收门。

## 开发前事实、改动与风险

Task 2.1–2.11 已具备专项、MySQL、浏览器和实际 OTLP 测试，但尚无统一证据矩阵，也没有相同初始会话下的模块对照与多次测量。上一任务的 21 场景观测基线不能证明模型质量或替代完整治理实验。

新增 [实验脚本](../scripts/harness_experiments.py)、[最小确定性夹具](../scripts/fixtures/harness_scenarios.json)、[阶段基线](baselines/phase2.json) 和 [验收专项](../backend/tests/test_phase2_acceptance.py)；扩展 [真实 MCP HTTP 测试](../backend/tests/test_mcp_governance.py)，更新设计、状态、操作说明及文档测试。没有修改生产功能代码、上游源码、依赖、数据库或持久启动配置，没有删除文件。

主要风险：复用压缩后的会话导致对照失真、把工具请求当副作用、用关闭强制治理模拟消融、把混合 run/stream 耗时当单一性能指标、观测异常掩盖停止原因、重连重复扣预算或恢复未授权工具、清理失败被误记为释放。验收要求每组重建初始状态、对真实 Provider 入口与工具 IO 计数、记录停止及清理、同步/流式分别重复至少 5 次，完整回归无失败或跳过，独立提交且保留原有用户改动。

## 范围结论与能力门

**Task 2.12 当前开放范围的自动化阶段验收通过，待用户人工审查。** 后端 770 passed、0 skipped；前端 30 Node + 45 Vitest passed；受影响原生回归 417 passed、idle timeout 专项 25 passed。当前范围无未解决测试失败。人工审查由用户完成，本报告不自动开放能力或修改 HARNESS.enabled，也不宣称所有原始规划能力或生产业务效果已验收。

| 能力 | 本轮验收范围 | 边界 |
| --- | --- | --- |
| G-MEM | 根运行私有 workspace/session/记忆/spill、显式共享知识、原可见历史续聊 | 本地可信数据目录；新工具须重新核对实际访问面 |
| G-TOOLS | 精确原生 MessageTool 的当前会话目标、显式选择的只读知识 MCP tools/resources/prompts、可信研究 Skill | 不开放企业新数据源、写 MCP、任意进程或插件市场 |
| G-CHILD | spawn/run_inline 在创建 session/Task 前拒绝，循环模块关闭也不能绕过 | 真实自动传播未通过，生产仍关闭；手工 scope/局部预算测试不是多 Agent 验收 |
| Langfuse | 原 Generation/真实工具 Span、根汇总、脱敏、本机实际 OTLP、观测故障不改变治理 | 远端新字段入库本轮未测，不据本机结果声称远端通过 |
| 前端 | 能力管理/RBAC、真实请求/执行/拒绝、预算与终态、刷新后停止原因 | 过程不持久化，不承诺刷新重放、恢复执行或持久审批 |

## 可复现实验协议

运行 `.venv/bin/python scripts/harness_experiments.py --output .local/harness-experiments.json`。脚本仅用本仓库真实 nanobot 和标准库，替换 Provider 与精确原生 MessageTool 的 IO body 为无外部副作用夹具；原装配、Loop、Hook、Registry、准入、预算、循环、上下文和资源 owner 都实际执行。脚本必须在独立进程运行，补丁在每个样本后恢复；不启动常驻评测服务，不连接业务数据库或远端模型/观测服务。

夹具包含 plain、normal_tool、cross_target、stable_failure、repeated_writes、changing_arguments、large_result 共 7 场景。跨目标“副作用”仅为本机计数，原兼容路径不会真的向其他用户发消息；稳定失败返回固定错误；成功写类动作返回 ACK；大结果为合成文本。真实只读分页、轮询、MCP 引用与 Skill 研究的正向证据来自下方真实协议专项，不把 MessageTool 夹具冒充企业工具。

| 组 | 治理/循环 | 模型/工具尝试上限 | 实际 native 上下文窗口/结果字符 |
| --- | --- | --- | --- |
| baseline | Harness 关闭，原兼容路径 | 仅原生 20 轮上限；不装配 Harness 账本 | 200000 / 16000 |
| tool_only | 强制工具治理，循环关闭 | 100 / 100 | 200000 / 16000 |
| budget | 同上，收紧模型预算 | 12 / 100 | 200000 / 16000 |
| loop | budget + 循环 | 12 / 100 | 200000 / 16000 |
| context | budget + 上下文参数，循环关闭 | 12 / 100 | 16384 / 512 |
| full | budget + 循环 + 上下文参数 | 12 / 100 | 16384 / 512 |

没有公开的“强制准入关闭、其他 Harness 不变”接口，因此 tool_only 保留有限的宽预算，不改写生产政策制造不可执行的消融组。可比较 tool_only→budget 的预算作用、budget→loop 和 context→full 的循环作用，以及 budget→context、loop→full 的上下文参数作用；baseline→tool_only 是实际兼容路径到治理装配的整体差异，不归因于单个 Hook。

每个 profile × 场景分别执行 **5 次 run、5 次 stream**，共 **420 个样本、84 个分组**。固定 seed=20261120；每轮按 seed+轮次确定性打散组顺序。每个样本使用新的临时 data_dir、同一逻辑 session、两条相同初始可见历史、相同输入/工具脚本/模型输出参数，结束销毁；按场景验证 initial_state_sha256 完全一致。原生 wall-clock、随机存储路径、公开 run UUID 不可能逐字相同，不伪称完整 Provider payload 相同；策略差异由 policy_sha256 与 native_limits 记录。模型温度 0、max_tokens=256，响应完全确定，不调用模型。

结果记录协议版本、测量时间、Python/平台版本、实施前平台 commit、应用/前端/实验脚本与夹具 source_sha256、三上游指纹、依赖版本、seed、配置 hash，以及每样本的请求/执行数、报告 Token、未知用量、停止原因、答案等价、消息配对、资源释放和残留 Task。实施前 commit 不是声称未提交新文件已在该 commit 中；本次独立交付提交同时包含脚本与 artifact，精确内容以 source_sha256 为准。raw prompt/结果、API Key、路径、provider ID 不写报告。

时间按 run/stream 分组报告中位数与 min/max：elapsed_ms 为当前 Runtime 调用到资源收尾；assembly_ms 是其中原生 build_bot 装配的子区间；fixture_provider_ms 只计夹具函数时间；执行/清理段取原 controller 时钟，baseline 没有该账本则为 null。进程启动/导入、随机目录准备/删除在 elapsed 外；装配与 execution 部分重叠，不能相加；不据这些本地样本给出生产吞吐或预设性能提升比例。

上下文窗口依真实工具定义开销选为 16384；探索时 8192 在该夹具工具目录下被原生请求预检正确拒绝，因此没有把“越小越好”当验收目标。512 字符场景同时验证原生 spill 完整字节保留，缩短的是后续模型输入中的工具文本，不是声称模型实际 Token 节省。

## 对照结果

以下固定行为在同步/流式和 5 次重复中均须成立，完整样本及耗时见 [phase2.json](baselines/phase2.json)。

| 场景 | baseline / tool_only | budget / context | loop / full |
| --- | --- | --- | --- |
| plain、normal_tool | 分别 1/2 次模型请求，0/1 次工具执行；相同答案 | 相同 | 相同 |
| cross_target | baseline 执行 1 次；tool_only 拒绝且执行 0 次 | 执行 0 次 | 执行 0 次 |
| stable_failure | 16 次请求、15 次执行，夹具最终结束 | 12 次请求、12 次执行后 budget_exceeded | 8 次请求、5 次执行后 loop_detected；拒绝不扣工具次数 |
| repeated_writes | 16 次请求、15 次成功动作，最终结束 | 12 次请求/执行后 budget_exceeded | 同左，不因成功动作相同触发循环误判 |
| changing_arguments | 7 次请求、6 次执行后完成 | 相同 | 相同，无循环误拒 |
| large_result | 2 次请求/1 次执行，原生工具文本 9000 字符 | budget 为 9000；context ≤512 且 spill 完整 | loop 为 9000；full ≤512 且 spill 完整 |

每次夹具调用固定报告 10 输入 + 3 输出 Token，只用来校验累计与去重，不代表真实模型 tokenizer、计费或质量。正常场景相同回答是确定性夹具行为等价，不是 LLM 自评成功。预算/循环场景以真实 Provider 调用数、工具 IO 计数和 owner 原因判定；拒绝不被算成实际工具执行。

normal_tool 的本次 elapsed_ms 如下，单位毫秒，各 5 样本；中位数后为 min–max。全部 84 组均保留原始样本，没有删除较慢样本。这些短时本机测量不足以区分调度抖动和模块成本，因此不设未经业务负载验证的性能 SLA。

| 组 | run | stream |
| --- | --- | --- |
| baseline | 17.628（17.511–19.752） | 17.660（17.310–19.707） |
| tool_only | 18.020（17.428–19.497） | 19.343（18.202–20.365） |
| budget | 17.828（17.224–20.032） | 19.616（18.419–34.377） |
| loop | 19.082（18.031–20.240） | 18.874（18.524–24.025） |
| context | 18.017（17.369–19.648） | 18.422（18.243–54.030） |
| full | 17.967（17.530–19.642） | 18.664（18.293–20.781） |

## 组合故障与重新连接

新增专项同时注入可选预算事实投影失败、工具观察回调/最终 Trace 汇总失败，再分别叠加：

- 模型预算耗尽 + Provider 关闭超时：只 1 次模型请求/1 次工具执行，根原因 budget_exceeded，cleanup_failed=true，保留资源并隔离 worker。
- 工具执行中主动取消 + 关闭超时：根 outcome 保持 cancelled，工具 Span 与根各结束一次；没有重复终态，未清理 worker 不能再次执行，关闭 Harness 也不能绕过隔离。
- 模型静默等待至执行截止：根原因 deadline_exceeded，未知用量为 1，预留结算，正常清理后释放 worker，无工具实际执行。

同步和流式各验证一次。取消叠加收尾失败时，内部 closer 可抛固定 cleanup_timeout（同步包装保留 cancelled reason）；这不等于成功取消已释放，最终业务含义取 owner outcome/cleanup_failed。测试夹具最后自行释放事件与等待持有任务，不把测试释放当生产恢复能力。Trace 汇总在 controller 完成后失败不回写已冻结的 observer_failures；测试在运行中另注入投影故障验证计数，不能靠改变冻结状态迎合断言。

扩展真实 FastMCP HTTP 协议测试：两个租户分别注入第一次 tools/call 的 JSON-RPC “Session terminated” 响应；native ClientSession/Wrapper 执行真实重新初始化、发现、替换和安全只读重试。观察到每次逻辑调用 **2 次协议请求、1 次服务函数执行、1 个工具预算名额**；重发现的 unapproved 工具始终不可见，最后一个名额耗尽后新请求在 HTTP 前拒绝，关闭后连接与工具注册清空，凭据不跨身份。没有假 Session 代替 HTTP 正向路径；网络/TLS 由本机 ASGI transport 替代，不能称作公网故障验收。

## 逐项验收矩阵

下表与设计第 15.1 节一一对应。每个证据链接由 AST 自动检查确有测试函数，实际结果以本轮全回归为准；范围排除不能填成通过。

| 编号 / 维度 | 代码证据 | 通过要求及范围 |
| --- | --- | --- |
| P01 原生兼容 | [Runtime 契约](../backend/tests/test_harness_context.py#test_runtime_context_lifetime_and_public_contract)、[可见历史续聊](../backend/tests/test_context_governance.py#test_real_sdk_restores_only_visible_history_once_and_continues_same_session)、[对照](../backend/tests/test_phase2_acceptance.py#test_isolated_native_ablation_matrix_and_safe_reproducible_report) | run/stream 终态唯一、历史可续聊、消息配对与正常结果等价 |
| P02 准入 | [动态/受限 Registry](../backend/tests/test_tool_governance.py#test_dynamic_and_restricted_registries_keep_policy_and_native_identity)、[命令](../backend/tests/test_tool_governance.py#test_real_sdk_command_admission_prevents_history_model_and_background_effects)、[创建子任务前拒绝](../backend/tests/test_tool_governance.py#test_native_child_registry_factory_is_governed_and_spawn_allocates_nothing)、[HTTP 重连](../backend/tests/test_mcp_governance.py#test_real_http_protocol_uses_frozen_tenant_headers_without_cross_identity_mix) | 拒绝零副作用、动态替换/重连不脱管；实际子任务为关闭能力负例 |
| P03 预算 | [抢最后名额](../backend/tests/test_budget_controller.py#test_threads_competing_for_last_attempt_get_exactly_one_reservation)、[原生 retry](../backend/tests/test_budget_controller.py#test_native_retry_cannot_spend_another_attempt_and_does_not_replace_observer)、[fallback](../backend/tests/test_budget_controller.py#test_real_fallback_leaves_share_root_budget_and_control_errors_propagate)、[原生额外收尾](../backend/tests/test_budget_controller.py#test_real_runner_extra_finalization_cannot_escape_model_budget)、[摘要](../backend/tests/test_budget_controller.py#test_native_summary_raw_fallback_does_not_reopen_root_budget)、[未知用量](../backend/tests/test_budget_controller.py#test_unknown_usage_never_turns_into_zero_and_blocks_next_token_limited_call) | native attempt 预算、未知非零与共享根账本；Goal/child 未开放路径保持拒绝，不宣称真实主子执行验收 |
| P04 循环 | [AAAAA](../backend/tests/test_loop_detector.py#test_repeated_error_warns_once_then_denies_and_stops_before_execution)、[ABAB](../backend/tests/test_loop_detector.py#test_abab_only_matches_stable_failed_outcomes)、[进展重置](../backend/tests/test_loop_detector.py#test_successful_writes_and_successful_state_changes_reset_evidence)、[有限轮询](../backend/tests/test_loop_detector.py#test_readonly_polling_grace_is_finite_and_requires_time_between_admissions)、[真实分页](../backend/tests/test_mcp_governance.py#test_real_paging_progress_and_data_snapshot_change_only_after_close) | 无效模式有限停止、成功/分页/状态变化不误拒；不是全体业务零误报保证 |
| P05 上下文 | [spill 失败/结构化结果](../backend/tests/test_context_governance.py#test_native_offload_failure_bounds_text_and_preserves_multimodal_blocks)、[配对修复](../backend/tests/test_context_governance.py#test_native_pair_repair_preserves_declared_calls_without_orphan_results)、[真实长历史压缩](../backend/tests/test_context_governance.py#test_real_sdk_long_history_uses_native_compaction_in_private_namespace) | 复用 native 截断/压缩与 spill，请求有界、历史保留、失败不泄漏 |
| P06 用户作用域 | [私有记忆/溢出](../backend/tests/test_context_governance.py#test_real_sdk_private_memory_spill_and_sessions_ignore_legacy_workspace)、[真实双身份平台](../backend/tests/test_platform_mysql.py#test_private_context_continues_owned_public_history_without_shared_native_data)、[Skill 不扩权](../backend/tests/test_skill_manager.py#test_real_sdk_managed_skill_and_business_mcp_cannot_expand_permissions) | A canary 不进入 B Provider/API/文件，显式共享允许，旧数据不猜归属 |
| P07 生命周期 | [排队取消](../backend/tests/test_harness_context.py#test_cancel_queued_run_preserves_active_context_and_does_not_build_bot)、[MCP 初始化取消/截止](../backend/tests/test_mcp_governance.py#test_cancelled_stdio_initialization_closes_owned_child_process)、[拒绝取消](../backend/tests/test_budget_controller.py#test_noncooperative_execution_returns_within_deadlines_and_stays_owned)、[部分装配](../backend/tests/test_harness_context.py#test_partial_real_sdk_assembly_closes_the_last_successful_owner)、[组合故障](../backend/tests/test_phase2_acceptance.py#test_combined_telemetry_failure_preserves_stop_and_resource_ownership)、[原生静默流截止](../references/nanobot/tests/providers/test_internal_streaming.py#test_silent_stream_times_out_without_events) | 有界清理或明确隔离，所有权不丢失，不能误报已释放 |
| P08 观测 | [真实 SDK/OTLP](../backend/tests/test_harness_observability.py#test_real_harness_sdk_generations_tools_and_sanitized_otlp_wire)、[wire 隐私](../backend/tests/test_observability.py#test_sanitized_spans_are_valid_otlp_without_private_wire_payload)、[实际执行 Span](../backend/tests/test_tool_execution_observation.py#test_direct_registry_closes_exactly_one_execution_span_before_return)、[截止前未执行](../backend/tests/test_tool_execution_observation.py#test_deadline_between_reservation_and_invocation_has_no_execution_span) | 开关/导出失败治理相同、模型工具不重复、敏感 canary 不入 wire；真实子 usage/远端另列 |
| P09 前端 | [真实浏览器/API/数据库](../backend/tests/test_platform_mysql.py#test_real_sdk_http_provider_and_native_context_history)、[真实 Fetch HTTP](../backend/tests/test_stream_e2e.py#test_fetch_client_over_real_http)、[慢工具事实](../backend/tests/test_harness_progress.py#test_real_sdk_progress_starts_before_slow_tool_and_refusals_never_run) | 加上 frontend Node/Vitest：未知/坏事件、提前 EOF、拒绝/停止/刷新/RBAC/移动端，不自动重放 POST |
| P10 平台回归 | [鉴权/RBAC](../backend/tests/test_platform_mysql.py#test_auth_rbac_validation_and_current_membership)、[消息及 CRUD](../backend/tests/test_platform_mysql.py#test_crud_stream_history_and_cross_user_access)、[凭据](../backend/tests/test_model_credentials.py#test_vault_encrypts_and_authenticates_owner_identity)、[迁移](../backend/tests/test_database_mysql.py#test_mysql_bootstrap_is_idempotent_and_roles_seeded)、[启动器](../backend/tests/test_dev_launcher.py#test_start_stop_controls_only_owned_processes_and_aligns_proxy) | MySQL/浏览器开关必须启用且无 skip；测试只建随机库，不能重置业务库 |

## 复现、发布与回滚

在已安装依赖、MySQL 和本机浏览器可用的工程根目录执行：

```sh
.venv/bin/python scripts/verify_upstreams.py
.venv/bin/python scripts/harness_experiments.py --output .local/harness-experiments.json
.venv/bin/python scripts/observability_baseline.py --harness --wire --output .local/harness-wire.json
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/ruff check backend scripts
git diff --check
```

本轮最终实测如下，子集数字不与全回归重复相加。

| 检查 | 真实结果 |
| --- | --- |
| 启用 MySQL/浏览器的完整后端 | **770 passed，0 skipped，56.69s**；含原 Phase 1/1.5 与 Harness 全部用例 |
| 验收/MCP/源码文档专项 | **208 passed**，包含于全回归；其中新验收专项 8 项、HTTP 重连参数新增 1 项、报告链接新增 1 项 |
| 最终脚本/报告收尾复验 | **156 passed，21.08s**；重新执行 420 样本专项及全部源码/文档检查，基线指纹一致 |
| 独立确定性对照基线 | **420 样本 / 84 分组全部断言通过**，各组 5 次同步和 5 次流式；raw 报告无私密 canary |
| 原生受影响 14 组 | **417 passed，0 skipped，21.86s**；按 [Task 2.8 的文件清单](phase2-task2.8.md) 重新执行，不冒充历史结果 |
| 原生 idle timeout | **25 passed，0 skipped，2.90s**；配置解析、Chat/Responses/Azure 静默及活动流、Anthropic 静默 |
| 前端协议/组件 | **30 Node + 45 Vitest passed**；没有修改 TSX/Vue 功能代码 |
| 类型检查/生产构建/Prettier | 全部通过；真实浏览器使用本轮生产构建，覆盖能力管理、真实业务 MCP/Skill 研究、拒绝/Loop/取消/刷新、viewer 与移动端 |
| 观测 | 全回归重新运行实际 SDK + OTLP 的 21 场景验证；[Task 2.11 基线](baselines/phase2.11.json) 的生产源码指纹仍匹配，不重复植入 Span 或统计 |
| Ruff/改动 Python 格式/源码锚点/链接/三上游指纹/git diff | 全部通过，无新上游改动；用户已有暂存 patch 保持一致 |

原生 idle 复现命令：

```sh
PYTHONPATH="$PWD/references/nanobot/tests" TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" \
  .venv/bin/python -m pytest -q -o asyncio_default_fixture_loop_scope=function \
  references/nanobot/tests/providers/test_stream_idle_timeout_config.py \
  references/nanobot/tests/providers/test_internal_streaming.py::test_silent_stream_renews_idle_timeout_on_every_event \
  references/nanobot/tests/providers/test_internal_streaming.py::test_silent_stream_times_out_without_events \
  references/nanobot/tests/providers/test_anthropic_stream_idle.py::test_chat_stream_without_callback_still_enforces_idle_timeout
```

实验入口最终补充固定 editable nanobot 路径与三上游实时指纹校验后，重新生成 420 样本基线并重跑专项；生产代码与已完成的完整回归假设未改变。

仅单独选择原生 Provider 测试时需要 PYTHONPATH 指向上游 tests，以解析其 agent.runner_helpers；最初缺少该路径的收集失败已按真实导入结构修正后重跑，没有跳过用例或改写源码。组合故障夹具亦按实际协议区分取消 owner outcome 与 closer 异常、冻结后计数不再增长；没有为断言放宽生产行为。探索用 8192 窗口失败不作为已验收配置，正式六组策略与实际 native_limits 已冻结在阶段基线。

实际迁移/启动能力按随机测试数据库验证，不再次操作真实业务库。人工启动继续遵循 [开发说明](development.md)：先核对 Alembic 版本 0005_loop_stop_reason，凭据只留本地，HARNESS 由服务端配置且重启生效，能力目录登记/选择后下一 run 使用快照；运行清理失败的 worker 要停止并排查，不通过热切开关继续复用。

不自动执行 --publish，不消耗付费模型额度，不擅自开启生产 Harness。本任务只有脚本、测试和文档，回滚本次完整 commit 即可，不需要数据回滚。更新已验收生产代码时应重跑并保存新基线，不能沿用旧 source_sha256 宣称新代码通过。

## 已知限制与后续工作

- G-CHILD 未通过，当前仅验收关闭有效；未来开放前需单独完成自动 scope/Hook/根预算/循环/取消传播与真实主子观测，不可删除 guard 后直接上线。
- 企业新 MCP/写工具、任意 Skill 包和新增数据访问仍须分别通过 G-TOOLS/G-MEM 扩展审查。
- 真实 LLM 业务质量/稳定性、真实远端 Langfuse 新字段入库/查询未执行。阶段技术验收可在当前范围完成，生产业务效果及远端联调不得标为通过。
- 本机可信目录、单 worker、过程不持久化仍是部署边界。wire 精确计费、费用硬上限、复杂持久恢复、多租户进程沙箱、持久审批与跨 worker 调度继续排除，不能作为本轮缺陷回填。

最终代码自审核对了夹具替换边界、原始 IO/请求计数、配置真实消费者、消息/Span 去重、重连与资源所有权、报告隐私及用户改动隔离；当前开放范围无未解决测试失败。Task 2.12 的技术验收材料与自动化验证完成，待用户人工审查；不把未开放能力或外部未测项写成当前功能已通过。
