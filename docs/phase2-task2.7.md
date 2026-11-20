# Task 2.7：Context Engineering 上下文治理

2026-11-20，依据用户“按照推荐顺序实施 Task 2.7”授权。起点 `c1d06fb`，沿用 [设计](phase2-harness-design.md) 与 [G-MEM 验收门](phase2-convergence.md)。本任务进行中：先私有存储和旧会话衔接，再配置映射/可信上下文和原生边界，最后记录完整验收。不开放真实子 Agent、业务 MCP、文件工具或 Skill Manager。

## 1. 开发前确认和范围

现状：Configured Runtime 将 workspace/source 绑定至 tenant/agent，native MemoryStore、SessionLocation、工具结果 spill 都依赖该路径。仅 ContextVar 和 session key 不足以隔离共享 Agent 的用户数据。native 已有 ContextGovernor、公开 SessionClient.restore、RuntimeContextProvider 和 SkillsLoader，不新建摘要器、会话库、Hook 总线或压缩循环。

关键原生事实：SessionClient.restore 用 require_empty 原子导入；runtime source 的 parent 决定 sessions_root；ContextGovernor 管理配对/压缩与大结果外置，但结构化结果写盘失败的 catch 会返回未缩减的原始 list。后者将在原函数作最小修补并记录指纹，不在平台复制实现。

| 文件 | 修改范围 |
| --- | --- |
| [runtime/storage.py](../backend/app/runtime/storage.py)（新增） | 私有命名空间、路径检查、公开 SDK 的有界旧历史续接 |
| [runtime/types.py](../backend/app/runtime/types.py) | 内部只读 HistoryMessage/visible_history，不扩展 HTTP 请求字段 |
| [services/chat.py](../backend/app/services/chat.py) | 现有鉴权之后读取本人的有界可见历史，不读取共享原生内部状态 |
| [runtime/configured.py](../backend/app/runtime/configured.py)、[harness/context.py](../backend/app/harness/context.py) | 私有装配、后续 native 上下文参数映射 |
| 可信上下文适配（后续新增）、native context_governance.py（后续最小修补） | 显式共享知识注入、结构化结果写盘失败回退 |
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

下一步记录实际实现与验证。

## 4. 原生边界、故障及 G-MEM 验收

待完整实现后填写实际结果；当前不将 G-MEM 标记为通过。
