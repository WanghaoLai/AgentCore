# Phase 2 已实现子任务收敛记录

2026-11-20，依据用户授权，按“数据库迁移与启动 → 工具 Span 口径 → 后续验收门”执行。起点为 `015f39e`。不提前实施 Task 2.7–2.12，不开放真实子 Agent、MCP 或插件，不引入 wire 精确计费、费用硬上限及复杂持久恢复。

后续授权状态：用户随后单独授权 Task 2.7；其当前根运行范围已实现并通过自动化验收，见 [实施记录](phase2-task2.7.md)。本记录的迁移/收敛操作和当时测试数字保留；下方验收门与状态表同步后续进展，不表示提前开放其他能力。

## 1. 数据库迁移与真实启动

### 范围、风险与验收

审查时本地业务库仍为 0003_model_credentials，当前代码要求 0005_loop_stop_reason；实际 verify_revision 抛出 Database migration required。目标是应用已存在的 0004/0005，不新增迁移、不修改业务行。风险为备份不可恢复、加密主密钥缺失、DDL 部分提交及运行中数据变化。

本步骤修改本记录、[数据库文档](database.md)、[数据库生命周期测试](../backend/tests/test_database_lifecycle.py) 和[审查文档测试](../backend/tests/test_phase2_source_audit.py)。不改应用启动/迁移功能代码。验收要求备份可还原、迁移前后数据一致、版本/结构一致、真实服务在 Harness 开关两种配置下均可启动和关闭。

### 实际操作与结果

- 默认开发端口未发现旧服务监听，业务库没有 streaming 消息；没有强杀已有进程或修改账号。
- 备份存于 Git 忽略的 `.local/backups/phase2-convergence-20261120-090544/`；目录 0700、文件 0600。包含 agentcore.sql、数据摘要 manifest 和独立文件保存的凭据加密主密钥，未输出密码、密钥、备份行内容。
- 使用现有 mysqldump 创建备份，以现有 mysql 客户端还原至随机 agentcore_test_<UUID>，逐表核对 11 张表行数及完整数据摘要一致，再删除该测试库。没有以“命令返回成功”代替还原验证。
- 执行现有 `PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini upgrade head`，业务库升级到 0005_loop_stop_reason。除 alembic_version 外的全部 10 张表与备份的数据摘要一致；messages CHECK 已包含预算及 loop_detected 原因。
- Alembic check：No new upgrade operations detected。
- 使用真实业务库、真实应用 lifespan 和临时本机 Uvicorn，分别覆盖 HARNESS.enabled=false/true；两次 /health、/health/db、/app/ 均为 200，关闭均有 Application shutdown complete。首次验收脚本误将 Uvicorn 优雅收尾后重新发送 SIGTERM 的退出码判为失败，已按已安装源码修正验收判定，未修改应用代码。
- 真实启动只访问健康和静态页面，没有发聊天/付费模型请求；启动前无待恢复消息，未重置或改写聊天历史。HARNESS=true 仅通过验收子进程环境覆盖，未修改 .env；持久默认仍为关闭，避免将受控启动验收表述成业务全面启用。
- 新增四组生命周期回归：旧版本、空版本、多版本均不得发布连接池；正确版本可以，所有分支均释放池。调用实际 verify_revision，仅连接对象和连接成功检查由受控替身提供。

本步骤验证：数据库生命周期专项 **10 passed**；启用 MySQL/浏览器的全量后端 **615 passed，0 skipped**；Ruff lint/新增测试格式及 git diff --check 通过。真实启动验收与 Alembic check 已如上完成。每一步独立提交，用户原有暂存内容不纳入本任务提交。

## 2. 工具 Span 口径

### 范围与方案

当前 [ToolObservationHook](../backend/app/observability/hooks.py) 在 before_execute_tool 开 Span，早于治理准入。Task 2.6 旧测试实际执行 5 次、Span 8 个，反映的是调用尝试口径。目标是每次真实 Tool.execute 一个 Span；执行前拒绝仅记录固定计数，不新增工具 Span、Generation、token 统计或前端事件。

修改 governance.py、configured.py、runtime adapter、现有 observability/hooks.py/service.py/privacy.py，增加 [工具执行观测专项](../backend/tests/test_tool_execution_observation.py)，更新 SDK/Hook/导出测试、本机观测 baseline、审查锚点和本记录。原生三个参考项目无修改，无新依赖或迁移。

必要控制仍在治理入口。可选 ToolExecutionObserver 在 RunResources 真正调用执行闭包时包住原始工具，起止复用已有 RunTrace.tool_start/tool_end。没有 Hook 总线或第二套 Span 管理器；legacy/HARNESS=false 保留原 ToolObservationHook。治理模式不再安装该旧 Hook，避免一条调用双重起止。Registry 直调同样被覆盖，无 native call_id 或 provider ID 重复时也为每次实际执行分配私有独立标识。

普通返回/ToolResult.error/异常/取消均由 wrapper 在 finally 关闭原有 Span；状态分类复用真实 native is_tool_error_result。观测构造/回调故障计入已有 observer_failures，不输出异常正文，不取消授权或改变工具返回；资源 owner 仍能结束残余 Span，迟到结束不创建第二个 Span。取消不响应的物理工作仍按 Task 2.5 保留资源所有权，不把观测结束当作强杀成功。

治理入口执行前拒绝只在根 Span 保存五种非负计数：tool_blocked_policy、tool_blocked_loop、tool_blocked_input、tool_blocked_budget、tool_blocked_state。loop 包括软拒绝和硬停止；预算已预留、但执行等待再次发现期限耗尽时也不创建工具 Span。原生参数验证在治理之前失败的调用不伪装成治理拒绝，不保证这五个字段统计所有模型请求。预算中的获准尝试也不等于实际进入工具体的次数。

白名单仅扩展上述固定整数，不导出工具名、参数、输出、异常、调用 ID 或任意 reason 字符串。观测关闭不改变必要治理行为。尚未实现 Task 2.10 的 blocked 前端状态及 Task 2.11 的完整 Harness 追踪增强。

### 验证

新增专项覆盖 Registry 直调的成功/结构化错误/异常、五种执行前拒绝、并发重复/缺失 ID、取消、预留后执行前期限耗尽、owner 结束后迟到回调，以及观测方法抛错的成功/异常/取消语义。

真实 SDK 同步/流式测试现断言：循环场景 5 次实际执行 = 5 个已关闭 Span，另有 3 次 loop 拦截；告警恢复场景仍为 3 次实际执行/3 个 Span。真实 Langfuse 本机 baseline 增加 TOOL-DENIED：工具体执行 0 次、工具 Span 0 个，根 Span 导出 tool_blocked_policy=1，Generation 和 usage 口径保持。OTLP 序列化/本机 HTTP 收集验证固定整数可见，而负数、布尔、任意 key 和敏感 canary 不可见。

本步骤最终验证：工具执行观测专项 **15 passed**；与 Loop/Hook 合计 **88 passed**；观测/真实 Langfuse baseline/本机 OTLP 联合 **18 passed**；启用 MySQL/浏览器的全量后端 **630 passed，0 skipped**；前端 **23 Node + 40 Vitest passed**，构建和格式检查通过；Ruff lint/本步骤 12 个 Python 文件格式、源码锚点/文档链接、三份上游指纹和 git diff --check 均通过。新增 15 项包含在 630 项中，不重复相加。原生源码没有变化，本步骤未重跑上一轮的 439 项原生回归，也不将其冒充本轮新结果。

专项开发时发现原生错误分类函数位于 tools.registry 而非 tools.base，已依据固定源码修正导入并重跑，未添加或伪造 SDK 接口。

## 3. 后续验收门

本步骤只更新本记录、[Phase 2 设计](phase2-harness-design.md) 和 [现有工具治理测试](../backend/tests/test_tool_governance.py)。原设计把主子预算作为 MCP/Skill 的单一开放门；本轮按用户要求拆为三个明确的能力验收门：根运行可在子任务保持关闭的前提下单独验收业务工具，任何子 Agent 使用业务工具必须同时通过业务工具门与多 Agent 门。没有通过文档改变任何当前授权。

### G-MEM：共享 Agent 的私有记忆与共享知识

- **状态：Task 2.7 当前根运行/受限工具边界的自动化验收已通过，待用户审查。** 已有 private-v1、可见历史续聊、显式共享知识及双身份 Provider/HTTP/文件反例；范围见实施记录。后续开放工具时须重新验证其实际访问范围，ContextVar 本身仍不等于存储隔离。
- 实施要求：复用原生 MemoryStore/压缩能力，明确用户私有 session/记忆/spill 与管理员发布共享知识的命名空间和访问范围；旧共享历史归属不明时保留只读，不猜测或自动复制到新用户。
- 必需证据：两个真实平台身份使用同一共享 Agent；A 的私密 canary 进入其原生会话、长上下文压缩或工具 spill 后，不出现在 B 的实际 Provider 输入、API 历史或可读文件。显式共享知识两者可读；旧会话可续聊；磁盘失败/取消不损坏配对；日志/Trace/SSE 不泄漏。
- 验收材料：新增真实 SDK/平台双身份集成测试、命名空间/旧数据处理记录，以及上下文超长、存储失败、取消与原会话回归结果。只比较 session UUID 或在 prompt 中声称隔离不算通过。

### G-TOOLS：真实业务 MCP 与 Skills

- **状态：Task 2.8 的受管根运行只读 MCP 子集已有自动化证据，待用户审查；Task 2.9 随后增加可信技能发布及配合知识 MCP 的研究流程；新企业服务仍单独验收。** 具体范围见 [Task 2.8](phase2-task2.8.md)，不据此开放写工具、任意进程或新企业数据源。 涉及私密业务数据时先通过 G-MEM；仅根运行使用时真实子任务保持关闭，开启子 Agent 使用前还须 G-CHILD。
- 实施要求：只复用 native MCPProvider/Registry/SkillsLoader；用受控 server ID + 原始 capability 做身份和授权；连接、发现、重连、动态注册及关闭始终保留统一治理；Skill 内容不授予额外工具权限，不把工具名称可见等同于可执行。
- 必需证据：本机真实 stdio 业务 MCP 的发现/工具调用/关闭、受控 HTTP 断连重连；tools/resources/prompts 分别准入；两身份凭据/选择不串用，动态替换不脱管，取消后无孤儿进程。真实只读查询须覆盖正常分页、状态变化、稳定失败及有限轮询，观察预算/loop 拒绝的原始工具副作用计数和实际 Span 数。
- Skill 额外证据：disabled、显式调用、依赖缺失、名称/来源冲突、路径或 symlink 越界、提示注入请求越权；至少一个业务 Skill 经已受管 MCP 返回引用。共享知识可发布，用户密钥和私有结果不得进入共享 Skill。
- 验收材料：真实工具协议与身份测试、受控业务任务输入/输出及引用、失败/取消/重连回归、模型/工具计数和可观测隐私证据。受控空对象或假 Provider 的单元测试不能代替 MCP 真实进程正向链路。

### G-CHILD：真实多 Agent 自动传播

- **状态：未通过；属于 Task 2.4/2.5/2.6 的补充验收，开放前单独实施审查。** 当前 before_spawn 始终拒绝，实际子任务上限为 0；本轮不移除 guard。
- 实施要求：生产装配自动分配 child scope/parent 关联、预构造必要 Hook，继承同一根工具策略、预算/绝对期限和资源 owner；循环证据按 child 隔离、根 hard stop 可阻止其他 scope 新准入；定义真实活跃子任务数量上限。MCP/Skill 不能因父级可用而自动向子级扩大授权。
- 必需证据：不 monkeypatch guard、不手工 activate(child)，经真实 spawn/run_inline 创建至少两个子任务；最后一个模型/工具预算名额只能一个获准；主子循环证据不串扰；子任务失败、父取消、取消不响应、合并摘要、重试/fallback、清理超时均有固定终态和实际请求/副作用断言。
- 验收材料：根/子自动绑定与恢复、无权限和凭据串扰、真实 SDK 子任务生命周期/资源回收、Span/Generation/usage 去重及敏感 canary 的集成结果。既有手动 child scope 与测试专用绕过只能证明局部机制，不能作为此门通过证据。

### 状态和执行顺序

| 范围 | 当前状态 | 下次工作 |
| --- | --- | --- |
| Task 2.1–2.3 | 根运行范围实现与自动验证完成 | 不扩大为真实子任务/共享存储验收 |
| Task 2.4–2.6 | 受限能力治理、预算、循环及本轮工具 Span 修正完成 | 真实子任务仍关闭；只读 MCP 子集按 Task 2.8 验收 |
| Task 2.7 | 当前范围实现与 G-MEM 自动化验证完成，待用户审查 | 保留旧会话与归属不明数据；新能力开放须补其范围验收 |
| Task 2.8 | 受管根运行只读 MCP 子集已实现及自动验证，待用户审查 | 新企业服务/写工具单独验收；仍禁止真实子任务 |
| Task 2.9 | 可信 Skill 发布/选择及业务研究自动化验收完成 | 新业务包/企业工具单独审查；涉及子任务时同时 G-CHILD |
| Task 2.10 | 能力 UI、请求/执行/拦截、预算与停止原因自动验证完成 | 运行过程不持久化；真实多 Agent 保持关闭 |
| Task 2.11 | 原 Trace/Generation/工具 Span 增强及实际 OTLP 验证完成 | 远端新字段入库未重测；真实子任务仍关闭 |
| Task 2.12 | 当前开放范围自动验收完成，待用户人工审查 | [420 样本对照、组合故障、770 项后端全回归及范围报告](phase2-acceptance.md)；真实多 Agent 和新企业工具保持关闭 |

三个门都须在实施前列明具体代码、文件、风险与标准，完成后提交实际测试、审查、文档及独立 commit；不能按任务标题或用例数量自动开放。收敛时三个门均未通过，后续 Task 2.7 完成了当前范围的 G-MEM 自动化验收；Task 2.8 随后补齐受管根运行只读 MCP 子集的自动化证据，整体 G-TOOLS/G-CHILD 仍未通过，Task 2.9 已实现可信技能与业务研究，Task 2.10 已实现能力 UI 与执行可视化，Task 2.11 已实现追踪增强，Task 2.12 随后按用户明确授权完成当前开放范围的自动化阶段验收，见阶段报告；仍须人工审查，不开放整体 G-TOOLS/G-CHILD 或把外部未测项标为通过。

wire 精确请求/费用硬上限、复杂持久恢复、多租户进程沙箱、持久化审批和跨 worker 调度仍不属于本次收敛；不能将其缺失计作 Task 2.1–2.6 的本轮缺陷，也不为此新增空配置或依赖。

以下为收敛提交时的历史结果（Task 2.8 已将相应断言细化为未授权 MCP 保持关闭，明确选择的只读能力按新契约验收）：本步骤扩展实际 MCP/子任务关闭回归，分别在 loop_detection=true/false 下验证工具/资源/提示依旧拒绝、重连身份与关闭不变，以及 spawn/run_inline 在创建 session/Task/运行记录之前拒绝。关闭循环子模块不能越过尚未验收能力的授权门。工具治理与源码/文档审查联合 **308 passed**；最终启用 MySQL/浏览器的全量后端 **633 passed，0 skipped**，Ruff lint/测试格式、git diff --check、用户暂存区二进制 patch 比较均通过。前端及实际启动沿用前两步已通过结果，本步骤不修改功能代码。

交付前再次调用真实 verify_revision 确认业务库版本匹配，三个参考源码指纹保持一致，持久 HARNESS.enabled 仍为 false。本次不留运行中的临时验收服务，无付费模型请求、远端 Langfuse 发布或未解决测试失败。收敛前已有工作区/暂存内容保留。

## 4. 提交与回滚

数据库迁移/启动记录与测试提交为 `9500d84`；工具 Span 修正为 `75d8614`；后续验收门及关闭边界测试另作本步骤独立提交。数据库不是 Git 管理内容：回滚代码不会回滚已升级业务库。旧版启动的精确版本检查仍可能不兼容，回滚前核对版本与停止原因数据，使用经审查的兼容版本或恢复流程；不在正常服务中直接覆盖备份、不删除真实历史。备份含敏感数据及独立密钥文件，只保留在本地受限目录，不提交 Git。
