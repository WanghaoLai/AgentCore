# Task 2.8：MCP Manager 与只读业务 MCP

2026-11-20，输入为 Task 2.7 完成提交 `050b8f1`。依据用户“继续开发 Task 2.8”的授权实施；不进入 Task 2.9–2.12，不移除真实子 Agent guard。当前实现提供受管根运行的只读 MCP 能力，默认 HARNESS 仍关闭，没有修改持久 .env 或真实业务数据。

## 1. 开发前检查、方案与文件范围

固定 nanobot-ai 0.4.1 已有 MCPProvider、连接 owner task、分页发现、重连和 tools/resources/prompts wrapper。平台此前没有创建/传入 MCPProvider，工具治理拒绝全部 MCP。原生 enabled_tools 的工具子集不开放资源和 prompt；`["*"]` 才发现全部种类，仅靠执行拦截会把未授权 schema 暴露给模型。模型别名经过清洗/截断，不能当作能力身份；原 wrapper 没有公开的原始身份及独立 readOnlyHint。

本任务目标：管理员登记有限 MCP，Agent 管理者选择；每 run 冻结配置并复用同一 native Registry/Provider；发现、重连、执行、关闭不脱管；实现一个可真实运行的只读知识 MCP 示例。主要风险为任意进程启动、SSRF、凭据串用、能力别名碰撞、动态注册旁路、初始化取消与清理失败。

| 文件 | 改动及用途 |
| --- | --- |
| [harness/managers.py](../backend/app/harness/managers.py) | 新增有界配置、原子修订、冻结快照及原生配置适配 |
| [api/harness.py](../backend/app/api/harness.py)、[main.py](../backend/app/main.py) | 新增管理/选择 API，接入既有鉴权和资源归属 |
| [knowledge_server.py](../backend/business_mcp/knowledge_server.py)、[sample_knowledge.json](../backend/business_mcp/sample_knowledge.json) | 固定 stdio 只读业务示例和公开演示文档 |
| [governance.py](../backend/app/harness/governance.py)、[controller.py](../backend/app/harness/controller.py)、[configured.py](../backend/app/runtime/configured.py) | 注册/执行准入、连接装配与固定状态计数 |
| [observability/service.py](../backend/app/observability/service.py)、[privacy.py](../backend/app/observability/privacy.py) | 根 Trace 的三个安全计数，不增加模型/工具计量路径 |
| [native registry.py](../references/nanobot/nanobot/agent/tools/registry.py)、[native mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py) | 两处最小公开扩展；具体原因和回滚见补丁记录 |
| [MCP 专项](../backend/tests/test_mcp_governance.py)、[MySQL/API 验收](../backend/tests/test_platform_mysql.py)、[工具治理](../backend/tests/test_tool_governance.py)、[观测测试](../backend/tests/test_observability.py)、[文档测试](../backend/tests/test_phase2_source_audit.py) | 新增真实协议及边界测试，调整原“全部 MCP 关闭”的历史断言 |
| [.env.example](../.env.example)、本记录、设计/收敛/源码审查及指纹 | 更新配置说明、真实范围与二次开发记录 |

没有删除功能文件、增加表/迁移或生产依赖。MCP SDK 已在原依赖中；业务 Server 不启动第二套模型或 Agent Loop。自动验收要求：真实 stdio 发现/调用/关闭，HTTP 协议、原生重连、三类能力分别授权、权限与租户隔离、版本冲突、预算/循环/取消实际生效，以及 Phase 1/1.5/既有 Harness 回归。

## 2. 配置管理与 API

注册配置存于 `data_dir/mcp/registry/<storage_key([tenant_id])>.json`。目录复用 private_directory，拒绝关键 symlink，文件 0600，单份最多 1 MiB；每租户最多 32 个 Server、512 条非空 Agent 选择，每 Agent 最多 8 个 Server、128 个显式能力。使用 POSIX flock（最多等待 2 秒）、锁内 revision 比较、临时文件 flush/fsync 后原子替换。更新失败保留旧文件；读取者只能看到完整旧版或新版。不提供多机网络文件系统一致性或复杂任务恢复承诺。

每份文档共用一个 revision。POST/PUT 请求传 expected_revision；DELETE 传 revision 查询参数；过期写入 409，未知/未启用选择 404，契约或限额 422，损坏/不可读配置 503。所有错误为固定公开信息，不返回输入或原始异常。删除 Server 同时移除全部 Agent 对它的引用，保留管理员发布的数据文件；清空选择即移除该 Agent 选择项。Agent 本身的删除仍沿用原数据库 API，JSON 不参与数据库事务；删除 Agent 前可先清空其选择，避免遗留无执行入口的配置记录。配置规模有界，不把此 JSON 当持久任务状态库。

| API（均 `/api/v1`） | 权限与行为 |
| --- | --- |
| GET/POST `/mcp/servers` | tenant owner/admin 列表/登记；POST 返回稳定 32 位十六进制 Server ID |
| PUT/DELETE `/mcp/servers/{server_id}` | owner/admin 完整替换/删除登记 |
| GET `/agents/{agent_id}/mcp` | 先走现有 Agent resource 可见性；返回选择、revision、can_manage、requires_harness 和精简目录 |
| PUT `/agents/{agent_id}/mcp` | 先走 resource + require_resource_manager；选择已登记、启用的 ID；空数组取消选择 |

Agent 管理者不能提交 command/args/cwd/env/headers，不能通过选择 API 修改远程地址或凭据。支持的 transport 只有：

- `knowledge`：平台固定 Python 解释器和仓库内业务 Server，固定参数从受管数据路径生成。登记不能传 URL/凭据。
- `https`：原生 Streamable HTTP，要求 HTTPS，无 userinfo/query/fragment/空白。仍走 native validate_url_target、每请求 URL 验证和 PinnedDNS；没有全局关闭 SSRF，没有内网/loopback 例外，没有任意 stdio 登记或 SSE/OAuth 管理入口。

远程凭据可省略，或引用 `env:AGENTCORE_MCP_<无连字符的大写租户UUID>_<1–32位大写字母数字下划线槽名>_(TOKEN|KEY|SECRET)`。只能访问本租户前缀的管理员预置变量；每 run 解析一次，拼为 Bearer 头，后续环境变更不影响当前连接。缺失/非法凭据拒绝装配。配置只保存引用，API 只显示 has_authorization，不返回 URL、引用、headers 或值；编辑远程登记需由管理员提供完整 URL/引用。解析的 token 和完整 Bearer 值加入已有 Adapter 脱敏集合；不另建 secret vault。

API 返回 configuration_status 为 unselected/configured/unavailable；它只描述配置有效性。没有常驻连接，不伪造“已连接”状态。是否真正连接只能由本次 native readiness 判断；Task 2.10 再扩展管理 UI/运行过程显示。

## 3. 运行链路、身份与治理

`prepare_chat → ConfiguredNanobotRuntime.admission → MCPManager.snapshot → build_bot → native MCPProvider.from_config → ToolGovernance.prepare_mcp → native connect/discover/register → SDK Runner → Registry.execute_prepared → governance → 原 wrapper.execute → native RPC`。

只在 Harness 开启时消费 Agent 的 MCP 选择。没有选择时不构造 Provider；Harness 关闭时即使存在选择也不启动 MCP 进程或连接。配置在 worker 准入后形成不可变 snapshot；server_loader 固定返回该 run 的原生配置，执行中更新/禁用/删除只影响后续 run。原生 SDK 再次 connect 在已连接时复用该 Provider，不形成第二个池。timeout_s 是工具调用超时，初始化/发现由已有根执行绝对期限约束；不能用远端挂起绕过 deadline。

原生最小补丁新增公开 wrapper.mcp_identity：`(kind, server_id, 原始名称或URI, readonly)`；Tool 的 readonly 只取明确 readOnlyHint=True，不把 idempotentHint 当作只读。Resource/Prompt 作为只读能力单独授权。授权键是前三项，精确匹配、不裁剪名称、不允许 `*`。Server ID 由平台生成，不能用用户显示名充当服务器归属。

ToolRegistry 新增可选 registration_filter，并在 restricted 视图保留。原生 native_configs 内部使用 enabled_tools=["*"] 以发现三类能力，但过滤器在写 Registry/schema cache 前删除未授权/非只读 MCP；这不是向模型开放通配符。重连/晚注册仍进入同一过滤器。授权能力的别名与其他对象或不同原身份碰撞时，在覆盖前关闭运行；同一身份重连替换仍保留原生对象类型、恢复逻辑和清理行为。默认不传 filter 的原生行为不变，不改 native Tool.read_only 并发分类。

执行侧再次核对精确 wrapper 类型、根 scope、原始身份、readonly 和原生 session_key。denied_tools 只能进一步收紧；手工 child scope 的注册和执行均拒绝，真实 spawn/run_inline 仍由原 before_spawn 在创建前关闭。授权不依赖提示、Skill、Hook 或观察成功。

所有所选 Server 必须连接成功，所选能力必须实际存在于受管 Registry；原生 connect 会吞掉部分普通连接失败，平台因此显式验证 readiness，失败则不进入模型。原生命令在开始 MCP 建连前拒绝，流式仍返回 command_not_available。工具预算/Loop/资源 owner 复用已有控制器；三类 wrapper 都经过同一执行入口。native 允许的只读恢复重放属于一次逻辑 Tool.execute，工具预算/Span 各计一次，实际 RPC 可能两次；不新增平台 RPC 重试，不声称 wire 精确计费。

关闭由 Nanobot/native MCPProvider 持有；部分构造失败由 ExitStack 回滚，建连取消由 native owner task/batch rollback 回收，最终继续走根 cleanup deadline 与 worker quarantine。过滤器不代理 Tool、不自己维护连接表或重连状态。

## 4. 只读知识业务 Server 与操作示例

已实现真实 raw 名称，不沿用最初设计中的候选别名 knowledge_search/knowledge_get：

| 类别/原始名 | 契约 |
| --- | --- |
| tool `search` | query 1–200 字符、limit 1–5 默认 3、offset 0–1000；匹配最多 8 个词，稳定 ID 排序；返回 matches/total/next_offset |
| tool `get_document` | document_id 1–64 字符，精确字典查找；不解释路径或 URL |
| resource `knowledge://catalog` | 有界已发布条目的 ID/标题/引用 |
| prompt `research` | question 1–1000 字符，JSON 引用为数据；给出搜索、核实、引用流程，不授予权限 |

两个工具明确声明 readOnlyHint=True、idempotentHint=True、destructiveHint=False。数据来自部署管理员绑定的 tenant + server 专用 JSON，路径通过 `MCPManager(data_dir).knowledge_path(tenant_id, server_id)` 取得。文件缺失时使用仓库 3 条**公开演示文档**；不假装已连接真实企业数据库。目录文件最多 128 KiB、1–32 条，每条只含 id/title/content，id 为有限字母数字连字符，标题最多 160 字符、正文最多 4096；拒绝重复 ID、symlink、非普通文件及越界内容。

管理员以原子替换发布 JSON；启动子进程时一次读取目录，当前连接不重读，下一连接读取新版本。数据是该租户/Server 授权用户共享的管理员发布知识，不能包含某个用户的私有对话/密钥。没有扫描 workspace、private memory 或 spill，没有自动发布旧文件，没有上传服务。本地进程按服务账号运行；此固定示例不构成恶意本地代码沙箱。远端 readOnlyHint 是管理员信任的 Server 契约，不是客户端对远端写操作的物理证明；新企业服务要逐能力审查。

返回 citation 格式 `knowledge://<server_id>/documents/<document_id>`；这是来源标识，不是任意 URI 读取权限。资源只登记上述 catalog URI；正文通过 get_document 读取。同步/流式业务验收使用真实 MCP 进程和受控免费 Provider 验证引用，无付费模型调用。

最小登记请求（先以 owner/admin 登录，在 Authorization 头传返回的 Bearer token；现有 Cookie 认证仅供 GET）：

```http
POST /api/v1/mcp/servers HTTP/1.1
Content-Type: application/json

{
  "expected_revision": 0,
  "name": "已发布业务知识",
  "transport": "knowledge",
  "tools": ["search", "get_document"],
  "resources": ["knowledge://catalog"],
  "prompts": ["research"]
}
```

随后 `PUT /api/v1/agents/{agent_id}/mcp`，提交登记响应中的最新 revision 与 `server_ids: ["响应中的server.id"]`。所有 mutation 成功后使用返回的新 revision，409 时重新读取并人工合并选择。在服务端明确启用 HARNESS 后，通过既有 `/chat` 或 `/chat/stream` 使用，工具名称由原生生成，不手工猜别名。要停止后续使用，提交空选择或禁用 Server；已开始的 run 仍用原快照，紧急停止使用既有取消接口。

## 5. 观测、测试与审查

复用 Phase 1.5 根 Trace、原生模型 Generation 和已有实际 ToolExecutionObserver。仅新增 mcp_configured/mcp_connected/mcp_failed 三个 0–8 的非负整数，由本 run 初次 readiness 记录；不当作实时健康度，不包含 Server ID、URL、凭据、参数、正文或异常。观察失败 fail open；预算与权限不依赖 Trace。真实 wrapper 进入执行才创建一个工具 Span，准入拒绝只增加已有固定原因计数；原生内部重连不复制工具 Span 或 usage。

专项包括真实 stdio 三类能力、HTTP MCP 双租户鉴权头及同步/流式公开输出脱敏、原生只读重连、同名碰撞/受限视图、命令建连前拒绝、能力缺失/坏目录/私网地址关闭准入、初始化取消与 deadline 后 PID 消失、双租户发布知识、分页进展/更新快照、稳定失败和重复成功的有限轮询、同步/流式根预算/Loop/工具 Span、MySQL 鉴权/API/落库及 OTLP 隐私边界。

| 验证 | 真实结果 |
| --- | --- |
| 开启 MySQL/浏览器的完整后端回归 | **725 passed，0 skipped** |
| MCP 配置/协议/治理专项 | **51 passed**，包含于完整回归 |
| 新增 MySQL/API 权限与业务 MCP 全链路 | **3 passed**，含同步/流式，包含于完整回归 |
| 受影响原生 14 组回归 | **417 passed，0 skipped**，独立于平台回归 |
| 前端测试 | **23 Node + 40 Vitest passed** |
| 前端生产构建、类型检查、格式 | 全部通过 |
| backend/scripts Ruff lint、14 个 Python 文件格式 | 全部通过 |
| 原生两文件 Ruff、import boundaries（18 rules / 228 files） | 全部通过 |
| 三参考指纹、源码锚点/文档链接、git diff --check | 全部通过 |
| 用户原暂存区二进制 patch 比较 | 一致；本任务提交只含明确文件 |

完整回归命令：

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q
```

原生回归为 tools 下 test_tool_registry/test_mcp_tool/test_mcp_probe/test_mcp_proxy/test_mcp_schema_integration；agent 下 test_runner_tool_execution/test_loop_session_policy/test_subagent/test_subagent_control/test_subagent_lifecycle/test_subagent_consolidator_contract/test_mcp_connection/test_mcp_reconnect_crash/test_mcp_transient_retry。使用 `TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken"` 和 `-o asyncio_default_fixture_loop_scope=function`，允许测试绑定本机端口；未跳过失败用例。MySQL 只创建/迁移/销毁随机 agentcore_test 数据库。

同步/流式 SDK 矩阵中，原始 wrapper 调用计数与工具预算/实际 Span 数逐项相等；预算为 1 时第二次调用不进入 wrapper，有限轮询停止后没有新的 RPC；失败结果 Span 为 failed。只读原生重连仍在一次逻辑执行边界内，专项证明 RPC 两次、预算计数一次；Span 沿用同一执行观察器。正常分页产生不同证据、不误停；管理员更新发布文件只影响下次连接。取消与 deadline 测试对实际子进程 PID 探活，确认退出，并断言 worker 锁释放、无 quarantine/悬挂所有者。

开发过程修正了测试 HTTP 服务的 Host 白名单、测试 Provider 必填 provider_name 和循环变量绑定；协议在本地 ASGI fixture 中运行，真实远端 TLS/网络可达性未据此验收。审查还修正了建连前命令拒绝的流式错误映射，并补入空 userinfo/非法端口反例；所有测试已重跑通过。没有放宽生产 SSRF、替换原生重连、跳过测试或引入新 SDK 接口猜测。

代码审查结论以最终测试结果为依据，不用用例数量替代能力验收。当前 G-TOOLS 只覆盖受管根运行、明确登记的只读 MCP 与本知识示例；真实企业数据源和业务账号仍须单独验收。Skills 属于 Task 2.9，G-CHILD 保持未通过；没有宣布整个 G-TOOLS 或 Phase 2 完成。

## 6. 部署、回滚及剩余范围

业务数据库版本仍为 0005_loop_stop_reason，无迁移，无旧历史改写。配置/发布数据与既有 data_dir 一并备份；备份涉及凭据引用和知识访问范围，保留现有部署访问控制。没有在本次工作区预置任何租户 Server 或修改持久 Harness 开关。

回滚须整体撤销本任务运行装配、两处 native 扩展、指纹和测试，不可只移除注册过滤器后保留 MCP 配置。关闭 HARNESS 会停止后续平台 MCP 装配，但同时关闭本阶段执行控制，应结合实际服务安排；也可保留 Harness 并清空 Agent 选择。回滚前停止活跃 run 并检查资源清理；配置文件保留、不静默删除知识。原有用户工作区和暂存内容不纳入本任务提交。

未实现 Task 2.9–2.12、MCP/Skill 前端页面、常驻连接池/热重载、OAuth/SSE 管理、任意 stdio、写业务工具、真实子 Agent 开放。wire 精确计费、费用硬上限、复杂持久恢复、多租户进程沙箱及持久审批仍为明确排除项，不作为本轮缺陷。真实远端 TLS/企业鉴权、真实付费模型质量和远端 Langfuse 项目不冒充本地自动化已验证。
