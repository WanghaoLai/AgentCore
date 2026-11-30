# Task 2.7：Context Engineering 上下文治理

2026-11-20，依据用户“按照推荐顺序实施 Task 2.7”授权。起点 `c1d06fb`，沿用 [设计](phase2-harness-design.md) 与 [G-MEM 验收门](phase2-convergence.md)。按私有存储/旧会话、配置/可信上下文、原生边界/G-MEM 顺序实施；实际验证见末节。不开放真实子 Agent、业务 MCP、文件工具或 Skill Manager。

状态：**当前根运行与受限工具范围已实现并通过自动化验收，待用户审查**；Task 2.8–2.12 未实施。

## 1. 开发前确认和范围

现状：Configured Runtime 将 workspace/source 绑定至 tenant/agent，native MemoryStore、SessionLocation、工具结果 spill 都依赖该路径。仅 ContextVar 和 session key 不足以隔离共享 Agent 的用户数据。native 已有 ContextGovernor、公开 SessionClient.restore、RuntimeContextProvider 和 SkillsLoader，不新建摘要器、会话库、Hook 总线或压缩循环。

关键原生事实：SessionClient.restore 用 require_empty 原子导入；runtime source 的 parent 决定 sessions_root；ContextGovernor 管理配对/压缩与大结果外置，但结构化结果写盘失败的 catch 会返回未缩减的原始 list。后者将在原函数作最小修补并记录指纹，不在平台复制实现。

| 文件 | 修改范围 |
| --- | --- |
| [runtime/storage.py](../backend/app/runtime/storage.py)（新增） | 私有命名空间、路径检查、公开 SDK 的有界旧历史续接 |
| [runtime/types.py](../backend/app/runtime/types.py) | 内部只读 HistoryMessage/visible_history，不扩展 HTTP 请求字段 |
| [services/chat.py](../backend/app/services/chat.py) | 现有鉴权之后读取本人的有界可见历史，不读取共享原生内部状态 |
| [runtime/configured.py](../backend/app/runtime/configured.py)、[harness/context.py](../backend/app/harness/context.py) | 私有装配、后续 native 上下文参数映射 |
| [harness/knowledge.py](../backend/app/harness/knowledge.py)（新增）、native context_governance.py | 显式共享知识注入、结构化结果写盘失败回退 |
| [test_context_governance.py](../backend/tests/test_context_governance.py)、[test_platform_mysql.py](../backend/tests/test_platform_mysql.py) | 路径/身份、真实 SDK、双身份 HTTP/SQL、旧会话与故障回归 |
| 审查锚点/文档测试、版本及补丁记录 | 当前事实与最小变更证据，保留历史记录 |

核心风险：归属不明的旧共享文件被复制，开关切换回到共享目录，旧会话丢失或重复导入，路径越界/符号链接，窗口参数无效，压缩逃逸预算，结构化结果损坏或无界，私密上下文进入共享知识/公开历史/Trace。验收使用真实 native 执行路径和模型输入，不以目录名或配置存在作为隔离证明。

## 2. 私有数据作用域与旧会话

新运行使用 `data_dir/runtimes/private-v1/<SHA256(tenant,agent,owner)>/`，下面有 workspace 与 sessions；source 只在内存中绑定到其 config.json，不创建含凭据的配置。owner 为平台鉴权 user_id；可信本地 SDK 无 user_id 时按 session 单独隔离，不能据此冒充平台认证。JSON 元组编码避免 ID 分隔碰撞，ID 不作为路径片段，拒绝超长/无效身份及关键路径的 symlink；目录 0700。此边界不等于恶意本地进程的 OS 沙箱。

同一个用户、同一个 tenant/Agent 的记忆可跨其会话共享；不同用户、tenant 或 Agent 的 private store 分离，原生工具结果仍按其 session 分桶。API 不暴露 workspace、原生会话库或 spill 读取端点；未授权工具仍被 Task 2.4 拒绝。

这是始终生效的数据归属修正，**HARNESS=false 也使用私有目录**，防止关闭治理后重新读取旧共享记忆。原生预算/Hook/loop 的开关语义保持；没有修改 .env 或业务库。旧 `runtimes/<tenant>/<agent>/` 不打开、不复制、不删除，也不修改原生 workspace-id/SQLite、memory、USER、Skills 或 tool spill。归属不明旧数据留给管理员离线审查，不自动推断所有者。

旧平台会话保留原 session_id、MySQL 可见历史与 API 权限。prepare_chat 在 session 归属校验之后，以 session/tenant 查询 completed 的 user/assistant 正文，最多最近 64 条、每条 4096 字符、合计 32768 字符，不导入 system/tool/runtime metadata/共享摘要/旧原生凭据。新私有 store 为空时经 bot.sessions.restore 原子补入，标记 seeded；已有内容或已补入的空会话不重复追加。该操作和失败清理受既有资源 owner/期限约束。

这是基于可见对话的有界续聊，不是原生内部状态的逐字节迁移：旧工具调用、推理、长会话早期内容和共享摘要不会被静默恢复。完整旧 API 历史仍保留；若旧会话只有原生记录、没有 MySQL 可见历史，不猜测归属。取消/失败后允许安全重试，不重复灌入已提交的历史。

数据作用域专项：**12 passed**；随机 MySQL 的真实双身份 API + SDK 同步/流式：**2 passed**。后者验证 owner 的旧公开对话可续接、私有记忆对本人有效、member 使用同一共享 Agent 时实际 Provider 输入/可见历史无 owner canary，跨用户读会话返回 404，旧共享 MEMORY 的内容/mtime 不变。模型由受控 Provider 提供，无外部模型费用。第一步完整回归（启用 MySQL/浏览器）：**648 passed，0 skipped**；Ruff lint/相关格式、源码锚点/文档链接与 git diff --check 均通过。最初未提权运行的 OTLP 用例因本机端口限制失败，随后完整回归在允许测试端口的环境通过，未跳过。

## 3. 原生上下文配置和可信来源

Harness 启用时使用原生 context_window_tokens（默认 32768，4096–2000000）、max_tool_result_chars（默认 16000，512–65536）、disabled_skills（最多 128 个有界名称）。服务端严格类型/冻结快照，JSON 数组转 tuple、禁用名称去重；客户端不能覆盖。输出仍由原模型 max_tokens 决定，若输出加原生 1024 buffer 不小于窗口，在 Provider 构造前失败。服务端窗口是本地策略上限，不伪称从模型名字推断了供应商容量；管理员应对小窗口型号下调，原生 ContextGovernor 仍在实际请求前验算完整输入。关闭 Harness 时不应用这三个新参数，私有存储修正仍生效。

示例：`HARNESS='{"enabled":true,"context_window_tokens":32768,"max_tool_result_chars":16000,"disabled_skills":["skill-creator"]}'`。修改后重启；没有加入模型能力查询、上下文数据库列或新的前端配置 API。原生窗口、消息配对、H/delta 压缩、工具结果外置和 Token 估算均不重写。Skill 过滤和 `$fixture-skill` 显式调用通过实际 SDK 验证，提示中要求 read_file 也不会扩大工具授权。

管理员显式共享知识仅从 [shared_knowledge_path](../backend/app/harness/knowledge.py) 所定义的 `data_dir/context/shared/<SHA256(tenant,agent)>.md` 读取。没有扫描或自动发布旧 MEMORY/Skills，没有 UI/上传/发布服务。管理员可在受控部署中调用此 helper 定位文件，以原子替换发布 UTF-8 正文；目录/文件应限制管理员写入，不把私密对话复制到此处。文件不存在则不注入；拒绝 symlink、非普通文件、无效 UTF-8、超过 8192 字符或 32768 字节的来源。FIFO 以 O_NONBLOCK 打开后拒绝，不等待外部生产者。

读取发生在一个 run 的装配阶段，形成不可变快照；通过 bot.runtime.add_context_provider 的公开接口和 RuntimeContextBlock 注入，source 固定 agentcore_shared_knowledge。只核对当前 session，不消费任意 attributes/内部 metadata；JSON 引用并转义方括号，避免正文闭合元数据标记。数据标签是来源说明，强制权限仍由执行治理决定；不声称引用格式能解决所有提示注入。执行中管理员改文件不会改变本 run，下一 run 读取新版本。原文件不复制到原生共享记忆。

native ContextCompactionEvent 通过当前平台独占 MessageBus 的公开 outbound_recorder 观察，不添加队列或 Hook 总线。仅在已有根 Trace 上导出 context_compactions_started/succeeded/failed/cancelled 四种非负计数；不保留 compaction_id、消息、摘要或错误正文，不创建额外 Generation/工具 Span/usage。普通观察错误 fail open，资源所有权与预算不依赖导出成功。Task 2.10 的前端过程展示与 Task 2.11 的完整追踪增强仍未实施。

## 4. 原生边界、故障及 G-MEM 验收

原生改动只有 ContextGovernor.normalize_tool_result 中单块 persist_text 的异常回退：复用 truncate_text，str 和合法结构化 list 的每个文本块在写盘失败时仍有界；图片块不转为字符串、不修改输入对象。正常完整 spill 引用不截坏，原 read_file 豁免与 native max_chars<=0 语义不变；平台只配置正上限。截断长度允许原生固定 suffix 的开销；不宣称限制任意外部多模态块数/图像字节。见 [补丁及指纹记录](upstream-patches.md)。

专项覆盖私有路径、关键 symlink、真实 SDK 的 memory/history/spill、开关及同步/流式、公开历史幂等恢复、严格配置、实际 Skill 过滤/显式注入、共享知识双身份/快照/转义/异常来源、配对修复、结构化写盘失败、真实长历史压缩，以及公开 SDK 摘要的根预算与取消。长历史测试使用真实 tokenizer/ContextGovernor/Consolidator，将归档写入 A 的 private memory，B 的实际模型输入不含 A 内容；新问题在压缩后保留。摘要预算为 0 时 Provider 请求为 0，原生 raw archive 退路不能重新开放根准入；取消摘要后原会话消息不变，reservation 释放且 Provider 关闭。

G-MEM 只按当前平台根运行、可信本地存储和关闭的工具边界验收：双身份 HTTP/SQL 可见性、真实 Provider 输入、私有 memory/spill/归档和显式共享知识已分别有正反例。未来开放 MCP、文件工具、插件或子任务时，仍须验证其实际读取/凭据/存储范围，不能直接沿用本次结论；本阶段不提供恶意本地进程沙箱。

最终真实验证结果：

| 验证 | 结果 |
| --- | --- |
| 开启 MySQL/浏览器的完整后端回归 | **669 passed，0 skipped** |
| 上下文专项 | **32 passed**，包含在完整回归内 |
| 随机 MySQL 双身份 HTTP + SDK | **2 passed**，同步/流式，包含在完整回归内 |
| 受影响原生 8 组回归 | **186 passed，0 skipped**，独立于平台回归 |
| 前端 npm test | **23 Node + 40 Vitest passed** |
| 前端生产构建/类型检查/格式 | 均通过 |
| backend/scripts Ruff lint、本步骤 10 个 Python 文件格式 | 均通过 |
| 三参考指纹、源码锚点/文档链接、git diff --check | 均通过 |

代码审查确认：数据作用域不靠提示授权；不读取归属不明的旧原生状态；续聊是经过 API 鉴权的有限恢复且幂等；来源只读/有界；不复制压缩器、会话库、MCP/Skill 管理；可选事件观察与执行控制分离，无重复模型/工具计量；旧 API 历史、HTTP/SSE、预算/取消/清理路径均回归。G-MEM 当前范围的自动化证据已通过，人工审查仍由用户完成，不据此开放后续能力。

开发过程修正了测试中读取不存在的 loop.runtime 属性，以及受控 Provider 未像真实工厂一样应用 generation 配置的问题；以实际 context_window_tokens/runtime_resolver 与原 factory.to_generation_settings 为依据。受影响原生回归最初 3 项因缺少 cl100k_base 缓存尝试联网失败，下载公开编码表至忽略的 .local/tiktoken 并由库内置 SHA-256 验证后通过，未替换 tokenizer 或跳过用例。

原生回归为 test_runner_persistence、test_runner_governance、test_context_governance、test_runtime_context、test_skills_loader、test_consolidator、test_loop_consolidation_tokens、test_stop_preserves_context，使用 `TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken"` 与 `-o asyncio_default_fixture_loop_scope=function`。

## 5. 部署、回滚与剩余范围

私有存储/可见历史步骤已提交 `061378c`；配置/可信来源/原生回退及最终验收独立提交。数据库仍为 0005_loop_stop_reason，无本任务迁移，无旧业务数据重写、原生文件复制或管理员共享知识自动发布。未修改 .env，持久 Harness 默认仍关闭；开发验收显式开启。

升级后从新的 private-v1 空 store 衔接 MySQL 可见历史；完整旧 UI 历史保留，有界模型续聊的限制见第 2 节。回滚旧代码会重新指向旧共享目录，不能据此承诺继续满足 G-MEM，也不能把新 private 数据混入旧目录。回滚需审查数据作用域、暂停私密业务，保留两套目录和数据库，不猜测归属或静默删除。SDK 内部详细状态不做复杂持久恢复。

不实施 Task 2.8–2.12、真实 MCP/子 Agent 开放、Skill 管理、RAG/向量库、多租户进程沙箱、wire 精确计费、费用硬上限或持久审批。真实付费模型、远端 Langfuse 项目与任意企业工具尚未验证；没有以本地受控 Provider 的结果宣称模型质量提升或 Token 节省比例。
