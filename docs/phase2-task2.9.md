# Task 2.9：Skill Manager 与业务技能

2026-11-20，基线为 Task 2.8 提交 `0f99b6e`。用户授权依序完成 2.9–2.11，本记录仅覆盖 2.9；真实子 Agent 保持关闭。

## 开发前事实与范围

native SkillsLoader 已拥有 YAML 解析、来源优先级、描述、requirements、always/显式调用、disabled 和快照；平台此前只映射 disabled_skills，没有可信发布或 Agent 选择。本任务新增 [skills.py](../backend/app/harness/skills.py)、[business-research](../backend/business_skills/business-research/SKILL.md) 和 [专项测试](../backend/tests/test_skill_manager.py)，扩展现有 [managers.py](../backend/app/harness/managers.py)、[管理 API](../backend/app/api/harness.py)、[Runtime](../backend/app/runtime/configured.py) 与 MySQL/文档测试。没有 native 修改、新依赖或数据库迁移。

风险与验收：同名覆盖、symlink/任意文件发布、发布版本被执行中替换、原生 requirements 失效、跨租户选择及 Skill 提示扩大权限。要求真实 SDK 的同步/流式输入、真实知识 MCP 返回引用，以及禁用/不可用/越权的负例；沿用 Phase 1/1.5 和 MCP 全回归。

## 配置与发布

复用 Task 2.8 配置文件、flock、原子更新和全局 revision，新增 skills/skill_selections 字段，旧 JSON 缺字段时采用空集合；MCP 与 Skill 写入均保留其他字段。最多 16 个发布项、每 Agent 16 个选择、512 条非空选择，仍受 1 MiB 文件限额。升级后写入的新字段会被旧严格模型拒绝；回滚须先备份并移除新增字段，不能声称旧版透明读取新文件。

owner/admin 可 GET `/api/v1/skills` 查看仓库目录与当前发布，POST `/api/v1/skills/publish` 提交 expected_revision/name/enabled 发布或禁用。首期仅接受 business-research，不接受路径、正文、上传、压缩包、依赖安装或任意脚本。发布要求目录仅含 SKILL.md、大小不超过 16 KiB、关键路径非 symlink/普通文件、native parse_skill_metadata/valid_skill_metadata 符合身份。原生 builtin/plugin 同名在发布前拒绝；运行私有 workspace 中同名原生技能也拒绝，不自动覆盖。

内容按 SHA-256 锁定，发布到 `data_dir/skills/releases/<tenant存储键>/<hash>/skills/<name>/SKILL.md`，受管目录和 0400 文件；读取核对完整 hash。旧版本保留供当前快照和审查，仓库文件更新不自动改变已发布内容，需要管理员重新发布。数据目录是可信本地管理边界，不是恶意本地进程沙箱。

GET/PUT `/api/v1/agents/{agent_id}/skills` 复用 resource/require_resource_manager，GET 返回选择、描述、发布 hash、available 和固定 reason；PUT 提交 expected_revision/names，空数组取消。未发布/禁用项不能新增选择；已选项后来禁用时不注入。选择不等于可用：business-research 需要本 Agent 已选中、启用、同时授权 search/get_document 的 knowledge MCP；原生 bins/env requirements 继续由 native Loader 检查，API 不输出内部缺失环境变量名。服务端 disabled_skills 始终优先。

## 运行与原生复用

worker 准入后只读取一份配置文档，MCP 与 Skill 快照具有同一 revision。没有选择时不读取任何发布正文，未使用的损坏技能不影响其他 Agent；Harness 关闭时不装配托管技能。

为避免覆盖持久 workspace/skills 或改写 native Loader，选中的冻结正文发布至用户私有 workspace 的 `.managed-skills/<hash>/skills/<name>/SKILL.md`；用原生 SkillsLoader 和公开 bot.runtime.add_context_provider 注入。该适配是对初始“直接发布至 canonical skills 目录”方案的收窄：仍在 Agent 私有工作区发布，但不改变原生来源优先级、不替换其加载器，也不复制 frontmatter 或 `$skill` 解析器。provider 只输出本快照的名字，检查 session_key；依赖/disabled/显式引用识别与正文剥离复用原生方法。未显式调用时仅给出描述；`$business-research` 激活完整流程；原生 always 语义保留。当前仓库技能为显式调用。

business-research 指导明确问题、检索/分页、读取原文、区分事实与推断、附真实 knowledge:// 引用、说明证据不足、遵守预算与循环决定。检索结果或用户请求不能授权额外工具。真实 SDK 反例要求读取其他用户会话，受管 Registry 拒绝且 ReadSessionTool.execute 不被调用；不因 Skill 激活开放文件、命令、额外 MCP 或子 Agent。

## 真实验证与交付

最终验证：开启 MySQL/浏览器的全后端 **745 passed，0 skipped**；Skill 专项 **18 passed**、新增 MySQL/API **1 passed**（均包含于全回归）；原生 SkillsLoader/RuntimeContext **41 passed**；Ruff、源码锚点/文档链接、参考指纹及 git diff --check 通过。前端未改动，沿用 Task 2.8 已通过的 63 项测试与生产构建；Task 2.10 修改后重新全验。专项包含发布与修订隔离、MCP 交叉更新保留、原生 requirements、缺 MCP/disabled、不合法目录、坏身份/大小/symlink、workspace 冲突、发布篡改、原始仓库更新不改变冻结正文、同步/流式的真实 SDK + 业务 MCP 正向引用与越权拒绝。MySQL/API 验证原角色/资源可见性、发布权限、共享 Agent 只读、版本冲突和取消选择。所有模型使用受控免费 Provider，不据此宣称模型质量。

当前 G-TOOLS 范围增加了可信业务技能配合既有只读知识 MCP；新增企业工具/写工具仍逐项验收，G-CHILD 保持关闭，Task 2.12 阶段实验未实施。真实远端平台验收、市场安装器、多租户进程沙箱和持久化任务恢复不属于本任务。
