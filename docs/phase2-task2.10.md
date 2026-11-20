# Task 2.10：能力管理前端与执行过程可视化

2026-11-20，基线为 Task 2.9 提交 `f1778e7`；按本轮已授权顺序实施，真实子 Agent 保持关闭。

## 开发前问题、范围与验收

现有时间线将 native before_execute_tools 发出的 tool.started 直接当成执行开始，run 结束时还会把未结束请求标为完成；流式客户端把所有失败折叠为通用错误，历史没有映射停止原因。MCP/Skill 后端已具备管理/选择，但没有管理页面。普通 Hook 只能观察，实际准入仍在治理入口。

新增 [progress.py](../backend/app/harness/progress.py)、[事实专项](../backend/tests/test_harness_progress.py)、[能力页面](../frontend/src/views/CapabilitiesView.vue)、[API client](../frontend/src/api/capabilities.ts)、[预算面板](../frontend/src/components/HarnessPanel.vue) 和前端专项；修改控制器、治理/Hook、Runtime/Adapter、平台 DTO/终态落库、流解析器、store、时间线、工作台及导航。主要风险为重复/串序事件、调用 ID 复用、无界队列、清理异常被吞掉、拒绝被误显成功、凭据泄漏、选择只保存一半与页面加载竞态。

验收要求：真实慢工具开始前收到运行事实；拒绝零实际执行；固定版本/序号/作用域和敏感 canary；重复 provider ID 不合并不同执行；断开/取消/清理错误正确回收；真实浏览器完成管理、研究、拦截、循环停止、主动停止、刷新和 viewer 只读；前端测试/类型/构建/格式与全后端回归通过。

## 固定事件契约与资源所有权

旧七种事件继续支持；新增平台事件 `harness.decision`、`harness.warning`、`budget.updated`，不修改 SDK StreamEvent Literal。新事件 data 均包含 schema_version=1、run 内严格递增 sequence、scope_id、parent_scope_id（UUID 或 null）；run/session 仍位于 RunEvent envelope。序号允许因有界丢弃而出现间隔，不允许重复/倒序。前端拒绝已知事件的坏版本/枚举/标识/计数；未知事件继续忽略，没有 POST 自动重试。

| 事件 | 固定数据 |
| --- | --- |
| harness.decision | 随机公开 tool_call_id、安全名称；phase=requested/running/completed/failed/cancelled/blocked；reason=allowed/policy/budget/loop/input/state/validation/execution/cancelled |
| harness.warning | 固定 reason=loop_warning，不传任意文本 |
| budget.updated | model_attempts、tool_calls、reported_tokens、estimated_tokens、reserved_tokens、unknown_usage_calls、对应模型/工具/Token 上限和 dropped_events；都是非负整数，未设置 Token 上限为 null |

原生 Hook 只登记请求并把本批 ToolCall 对象关联到公开 ticket；实际治理入口在预算准入后、真正 Tool.execute 开始前发 running，之后按结果发完成/失败/取消。权限、参数边界、预算和 Loop 拒绝发 blocked。准备失败未进入治理的请求在迭代结束时标为 validation 拦截。每批最多保留 128 个关联，工具执行自身有独立 ticket，不靠 provider ID 唯一性；并发/复用 raw ID 不合并不同执行。原生工具流仍用于旧非 Harness 路径；受管路径丢弃原生提前开始/结果事件，避免重复、误分类。

每 run 只有一个容量 256 的事实环形缓冲；满时丢弃旧过程记录并计数，预算账本不受影响，前端提示记录省略。前端最多保留 128 个时间线条目。合并器只持有一个待处理 anext 和一个 wake Task，保持原 SDK 有界生产/背压，不另设无界队列或轮询定时器；可在模型/MCP/工具等待时推送已产生事实。关闭先取消并等待两个 Task，再关闭原生成器；资源清理异常保持透传，不为关闭中的生成器追加终态。根终态仍由原资源 owner 决定，事实通道出错不放宽/阻断执行策略。根完成后冻结事实，晚到回调不能重开时间线。

所有字段由固定投影构造，不携带参数、结果、错误原文、真实 provider 调用 ID、路径或凭据。已解析凭据继续用原 TextRedactor 过滤工具显示名。真实子 Agent 仍创建前拒绝；当前 scope 都是根运行，保留父字段以表达合法关联，不据此宣称已有真实多 Agent 流程或持久恢复。

## 管理页面、真实终态与兼容

新增“能力与技能”导航：按可见 Agent 加载 MCP/Skill，显示服务启停、Skill 原生依赖/知识 MCP 可用性和发布版本；不把“已登记”显示为“已连接”。owner/admin 可登记固定只读知识服务、发布/停用可信技能、启停已登记 MCP；普通 Agent 管理者只选择目录中的能力，viewer/共享只读配置不能保存。演示空间明确不连接实际服务。页面不接收密钥、任意脚本、路径、压缩包或 Skill 正文；HTTPS 登记仍由既有管理员 API 配置。

新增只读 GET `/api/v1/harness/config` 返回真实 enabled、有限预算参数和 child_agents_enabled=false；无客户端覆盖。新增 PUT `/api/v1/agents/{id}/capabilities` 在同一锁、同一 revision 原子保存两类选择；任何未知能力都不部分落盘。旧独立 API 保留。PATCH `/api/v1/mcp/servers/{id}` 仅修改 enabled，服务端保留原地址/引用，不要求 UI 取回秘密配置。所有资源/角色检查沿用原后端，前端禁用按钮不是权限边界。

多路 GET 的 revision 不一致时阻止保存、提示刷新；409 不自动重放。请求代次隔离 Agent 切换/卸载的旧响应；能力页监听 Agent 实际加载结果，避免父子组件同时初始化时没有选中项。工作台在上下文未加载完成前禁用编辑/发送，防止输入被会话加载覆盖。

时间线区分已请求、执行中、已完成、执行失败、已拦截、已停止；缺少执行结果的请求不会在 run completed 时补造成功。右侧概览的工具准入次数取预算账本，真正执行状态仍看时间线，只有旧记录时标为请求记录，刷新无过程时显示“未保留过程记录”；停止/失败使用对应图标和颜色，不套成功样式。预算面板明确报告/估算/预留 Token，不冒充费用账单。

ChatRun.finish 复用已有 messages.stop_reason 保存清洗后的终态；失败沿用固定 error_code，主动断开/启动恢复使用固定码。历史 DTO 和 UI 映射这些字段，循环/预算/超时在刷新后仍能识别。没有新增表/迁移，不重写旧历史；旧行缺停止原因时保留兼容。过程、预算曲线和时间线不持久化，不承诺刷新后重放。

## 实测结果与审查

最终结果：开启 MySQL/浏览器的完整后端 **755 passed，0 skipped**；事实专项 **8 passed**、新增原子能力 API **1 passed**（包含于全回归）；前端 **30 Node + 45 Vitest passed**；生产构建/类型检查/格式、backend/scripts Ruff、源码锚点/文档链接、三参考指纹和 git diff --check 全部通过。真实浏览器全部场景包含于全回归，未用模拟页面替代 API/数据持久化。原有暂存区二进制 patch 比较一致。真实浏览器使用随机 MySQL、真实 HTTP 模型协议、原生 SDK 与知识 stdio MCP；模型响应由本地受控服务提供，无付费请求。覆盖管理员登记/发布/原子选择、业务研究返回真实 knowledge:// 引用、拒绝读取私有会话且工具预算不增加、重复知识调用触发 loop_detected、刷新保留停止原因、手动停止、真实 viewer 只读和桌面/390px 布局；截图已人工检查。后端另用实际慢工具验证“开始事实早于完成”、取消回收和重复 raw ID，前端补充协议负例及状态所有权测试。

开发验证发现并修复了合并器吞掉清理异常、初始异步会话加载覆盖输入、能力页初始化竞态；测试夹具改用模型调用独立 ID，避免测试对话自身构造冲突。旧用例仅针对三种已知新增事件过滤后继续验证原顺序、唯一终态与资源状态，没有跳过失败测试。所有上游快照未改变，无新依赖。

本步骤不增加子任务执行、远程插件安装、持久审批、恢复执行或前端自授权限。Task 2.11 接续增强现有 Langfuse 汇总和追踪验证，Task 2.12 仍待独立实施。
