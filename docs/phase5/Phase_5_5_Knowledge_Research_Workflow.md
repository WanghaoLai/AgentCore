# Phase 5 最终验收 · 企业知识研究

2026-12-04。**增强版 Phase 5.5 通过业务专项、真实模型及全量回归验收。** 实际开发基准 `d45ca963d76ff270c94467254a0f44367e8a17f7` 在指定基准 `96d361e332b9b33e63c9d292271254afe97a2d87` 之上追加了一笔旧数据迁移测试。当前 Alembic 头为 `0011_task_artifacts`。 [项目现状](../project-status.md) · [Phase 5.2 持久集成](Phase_5_2_Durable_Workflow_Integration.md) · [Phase 5.3 可信前缀](Phase_5_3_Step_Checkpoint_and_Recovery.md) · [Phase 5.4 产物管理](Phase_5_4_Artifact_Management.md)

## 源码审查与业务设计

现有知识 MCP 对最多 32 篇、128 KiB 的 JSON 文档做有界关键词子串匹配。`TaskKnowledge` 为运行物化已授权目录和能力版本。`WorkflowRunner` 顺序运行类型化步骤，持久 Task Run 为 Agent Step 和工具调用分配身份并累计预算。Verified Prefix Recovery 从提交事件、回执和输出证据恢复，Artifact 复用原始产物及生产步骤。Phase 5.5 基于这些边界增加 `enterprise-knowledge-research` v1。 [知识服务](../../backend/business_mcp/knowledge_server.py) · [知识快照](../../backend/app/tasks/knowledge.py) · [工作流目录](../../backend/app/workflows/catalog.py) · [持久接入](../../backend/app/workflows/durable.py)

| 步骤 | 输入与产出 |
| --- | --- |
| `prepare-research` | 规范化 `input.topic`，把主题当作数据交给受管模型。 |
| `research` | 一个 Agent Step 通过 `search` 和 `get_document` 形成 `ResearchProposal`。候选证据包含 URI 和精确摘录，结论类型包括事实陈述、推断和建议。 |
| `verify-evidence` | 服务端验证提案结构及实际读证据。只提交通过核验的原文，记录拒绝原因、结论引用关系和资料冲突。原子提交 `evidence.json` 和 `analysis.json`。 |
| `render-research-report` | 消费直接前驱提交的两个产物，按固定模板渲染 `report.md`，向任务消息投影结果摘要。 |

提案 JSON 最多八条候选证据和八项结论，单条摘录 12–220 字符。重复字段、未知字段、重复证据或结论 ID 以及不合规输出按结构错误处理。旧 `prepare-analyze-validate` v1–v3 的定义、步骤和修订沿用。 [提案协议](../../backend/app/workflows/research_types.py) · [研究步骤](../../backend/app/workflows/research.py)

研究步骤对支持 Chat Completions 的配置使用 nanobot 原生无状态 API 选择。真实 DeepSeek 联调证实，原生 Responses 路由在第二轮附带远程会话状态，现有预算准入无法估算该请求并阻止执行。无状态路由让每轮携带可估算的输入，仍使用原模型、预算、Runtime 和治理入口。研究提示同时限制查询数量与单次结果数量。脱敏区分已知数字配置与真实密钥，防止把令牌有效期或总预算数值误用为凭据，破坏 URI 和回执。 [Runtime 组装](../../backend/app/runtime/configured.py) · [预算准入](../../backend/app/harness/governance.py) · [脱敏回归](../../backend/tests/test_runtime_stream.py)

## 证据强度与恢复

1. **来源与权限**以当前任务启用的 `get_document` 能力和冻结知识快照为准。URI 必须严格匹配 `knowledge://<source>/documents/<id>`。版本、标题、文档 ID 和引用位置由服务端从快照填写。
2. **原文**用快照文档匹配精确的连续字符。引用位置为 Python 字符偏移，目录已绑定内容和能力版本。错误摘录不进入公开证据。
3. **实际读取**要求同一任务原始研究步骤中存在成功且已结算的 `get_document` 回执。以原 ToolLedger 的参数 HMAC 核对精确文档 ID，并沿用事件、预算和回执证据检查。搜索命中与未证明的文档读取具有不同结果。该证据说明已授权快照中的原文真实且查阅行为有持久证据，工具账本没有单独签名保存响应正文。
4. **分析状态**对通过核验且引用完整的结论标记 `citations_checked`。模型报告的相反资料有不同且通过核验的来源时，标记 `reported_conflict`。缺引、无效引用或来源重叠的结论正文由交付结果收起。没有可核验结论，或模型声明尚不能回答关键问题时，报告 `insufficient_evidence`，后者可保留解释资料缺口的已核验引用。模型声明只能保守降级，证据可信度及具体引用由服务端独立判定。语义支持及冲突解释由人工研判。

核验能力只交给注册的 `verify-evidence` 执行器，输入为候选引用，返回任务主题和判定结果。该执行器持有的数据接口不暴露数据库、文件路径或外部调用句柄。查询使用当前代次、租约、写权限、Agent 与模型的资源围栏。研究产物写入前复核当前知识版本。浏览器下载沿用 Phase 5.4 逐次检查当前用户、相关资源和已使用知识能力的授权。任务恢复前后均沿用相同的累积预算与绝对截止。 [核验实现](../../backend/app/workflows/research_evidence.py) · [参数摘要](../../backend/app/tasks/tool_executions.py) · [产物授权](../../backend/app/artifacts/access.py)

## 演示方式

使用 [README 中的初始化命令](../../README.md#演示企业知识研究)，将 24 篇合成企业资料发布并绑定到选定本地 Agent。安装命令沿用 MCP 目录的修订及绑定机制，保留已选来源和已存在目录。MCP 服务继续使用原有数据格式和容量限制。包含产品简报、客户访谈、正式规范、旧培训文档、版本记录和运营信息，另外包含带有不可信指令的客户反馈。 [演示目录](../../backend/business_mcp/enterprise_research_knowledge.json) · [初始化实现](../../backend/business_mcp/enterprise_demo.py)

| 场景 | 复现输入与核对点 |
| --- | --- |
| 正常 | 提交「比较 Atlas v1.4 正式批量导入规范和旧培训记录的每批行数上限，并列出原文依据。可分别搜索「正式接口限制」和「培训讲义」。」。核对正式 2,000 行和旧试点 5,000 行的来源、报告局限及三个附件。 |
| 证据不足／非法引用 | 提交「Atlas 北美客户 2026 年度续约率是多少？」。受控测试另外注入错误原文、只搜索未读取的文档和伪造 URI，确认无效引文与未经支持的百分比不会进入报告。 |
| 故障恢复 | 浏览器专项在 `verify-evidence` 可靠提交后杀死 Worker，使用现有人工安全恢复入口，经 Redis 执行后继代次。报告属于第 2 代，证据与分析沿用第 1 代，模型与工具计数不增加。另测在核验前中断时的原始读取回执复用。 |

正常案例的三项附件来自真实 DeepSeek 运行，经现有授权下载接口保存。资料、主题、来源 UUID 和回执均来自隔离演示任务。 [证据清单](examples/enterprise-research/evidence.json) · [结构化分析](examples/enterprise-research/analysis.json) · [研究报告](examples/enterprise-research/report.md)

## 验证结果

| 检查 | 实测结果 |
| --- | --- |
| M1 | 6 项知识目录与协议专项通过。 |
| M2 | 73 项通过，2 项 Redis 用例留待联合验证。 |
| M3 联合测试 | 34 项通过，覆盖真实 MySQL、Redis、内置 MCP、受控模型、Chromium 提交下载与 Worker SIGKILL。浏览器恢复案例沿用 3 次模型尝试和 3 次工具调用，后继 Worker 增量均为 0。 |
| DeepSeek 正常研究 | `deepseek-flash` 实际配置端点。任务成功，3 次模型尝试、4 次工具调用、2 条核验通过的原文，报告给出正式 2,000 行和旧培训记录 5,000 行。 |
| DeepSeek 证据不足 | 同一模型配置。任务成功，2 次模型尝试、2 次工具调用、0 条有效引文，产物标注 `insufficient_evidence`，未给出续约率数值。真实模型专项合计 2 项通过。 |
| 后端全量 | 1,129 项通过，0 失败，耗时 234.41 秒。常规回归跳过 2 项需显式配置的真实模型测试，独立运行这 2 项均通过。15 条警告来自现有 ARQ Redis 关闭接口的弃用提示。覆盖历史三个工作流版本、流式与同步聊天、普通持久任务、知识撤权、人工核对和真实 MySQL 迁移。 |
| nanobot 固定影响面 | 14 个测试文件，417 项通过。 |
| Harness | 420 个样本、84 组通过。模型请求、工具执行、停止原因、回答等价、事件配对及资源释放与 Phase 5.4 归档逐例一致。 [实测归档](../baselines/phase2.json) |
| 前端 | 45 项协议测试与 61 项单元测试通过，TypeScript、构建和 Prettier 校验通过。 |
| 工程检查 | Ruff、依赖一致性、三份参考源码及 SDK 安装路径、Alembic 单一迁移头、文档链接和 Git 差异检查通过。 |

### 复验命令

```sh
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  AGENTCORE_REDIS_SERVER="$PWD/.local/dev/redis/redis-server" \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" TIKTOKEN_CACHE_DIR="$PWD/.local/tiktoken" \
  .venv/bin/python -m pytest -q -ra --tb=short
.venv/bin/python scripts/harness_experiments.py --output /private/tmp/agentcore-phase55-harness.json
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run format:check
.venv/bin/python scripts/verify_upstreams.py --check-install
.venv/bin/python -m pip check
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini heads
.venv/bin/ruff check backend scripts
git diff --check
```

真实模型验证使用正常配置的模型端点及合成知识，对业务数据库只读。可将 `AGENTCORE_RESEARCH_MODEL_PROVIDER`、`AGENTCORE_RESEARCH_MODEL_NAME`、`AGENTCORE_RESEARCH_MODEL_ENDPOINT` 和 `AGENTCORE_RESEARCH_MODEL_KEY` 安全注入测试进程，然后运行 `AGENTCORE_MYSQL_TEST=1 AGENTCORE_RESEARCH_LIVE_TEST=1 .venv/bin/python -m pytest -q -rP backend/tests/test_research_live.py`。密钥只在进程中传递，模型输出计数来自业务任务详情。固定 nanobot 影响面沿用 Phase 5.2 的测试命令。 [真实模型测试](../../backend/tests/test_research_live.py) · [原生命令](Phase_5_2_Durable_Workflow_Integration.md#复跑命令)

## 已知限制与精简版 Phase 6

关键词检索沿用内置小型 JSON 目录，覆盖率取决于目录发布和模型选词。引用验证覆盖授权、原文及获取溯源，资料解释、因果、事实时效与业务准确率仍需要人工标注与评测。交付物仅面向当前可读取的成功任务和受控文本格式。演示文档是合成数据。

精简版 Phase 6 保留三项交付。其一是冻结脱敏业务题、证据标注和基线，比较答案准确率、引用支持率、缺证拒答及调用成本。其二是复现部署与恢复演练，整理依赖版本、迁移、Redis、最小模型配置和启动验证。其三是项目介绍、架构说明、业务演示和求职材料。通用检索平台、自动语义判定、多智能体、复杂调度和跨主机生产化进入长期 Backlog。 [开发路线](../architecture/AgentCore_Redesign_Roadmap.md)

## 实际文件清单

### 新增（13）

- `backend/app/workflows/research.py`
- `backend/app/workflows/research_evidence.py`
- `backend/app/workflows/research_types.py`
- `backend/business_mcp/enterprise_demo.py`
- `backend/business_mcp/enterprise_research_knowledge.json`
- `backend/tests/test_knowledge_research.py`
- `backend/tests/test_research_contract.py`
- `backend/tests/test_research_live.py`
- `docs/phase5/Phase_5_5_Knowledge_Research_Workflow.md`
- `docs/phase5/examples/enterprise-research/analysis.json`
- `docs/phase5/examples/enterprise-research/evidence.json`
- `docs/phase5/examples/enterprise-research/report.md`
- `frontend/tests/knowledge-research-browser.mjs`

### 修改（24）

- `README.md`
- `backend/app/runtime/configured.py`
- `backend/app/runtime/privacy.py`
- `backend/app/runtime/types.py`
- `backend/app/services/chat.py`
- `backend/app/tasks/service.py`
- `backend/app/tasks/tool_executions.py`
- `backend/app/tasks/worker.py`
- `backend/app/workflows/catalog.py`
- `backend/app/workflows/definitions.py`
- `backend/app/workflows/durable.py`
- `backend/app/workflows/execution.py`
- `backend/tests/test_runtime_stream.py`
- `backend/tests/test_task_recovery.py`
- `docs/architecture/AgentCore_Redesign_Roadmap.md`
- `docs/baselines/phase2.json`
- `docs/phase2-source-audit.md`
- `docs/phase4-task4.1.md`
- `docs/project-status.md`
- `docs/user-guide.md`
- `frontend/src/utils/tasks.ts`
- `frontend/src/views/TaskDetailView.vue`
- `frontend/src/views/TasksView.vue`
- `frontend/tests/unit/tasks.test.ts`

### 删除（0）

本阶段交付文件均已列于新增与修改清单。
