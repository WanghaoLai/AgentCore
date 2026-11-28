# Task 3.8 · 任务中心与 Langfuse 关联

## 任务中心

从侧栏进入「任务中心」，选择已启用且绑定模型的 Agent，提交后台任务。列表按状态筛选并按提交时间倒序分页。执行详情展示最新状态、各次执行、截止时间、心跳、Checkpoint、工具凭据和 Langfuse Trace ID。只读角色可查看自己有权访问的任务。

| 操作 | 持久化与页面处理 |
| --- | --- |
| 提交 | 相同 Agent 和输入在未确认的提交重试中沿用幂等键。服务确认后进入任务详情。 |
| 查看与重连 | SSE 回放当前任务的已提交事件，使用字符串序号恢复。历史前缀已过期时回退到服务仍可提供的位置。页面只渲染当前代次的输出。 |
| 显示最终结果 | 收到任务完成信号后重新读取 MySQL 会话消息。已提交结果替换临时输出。 |
| 取消和安全重试 | 提交当前代次与 Run ID。详情的 `retry_available` 用于展示入口，服务端在操作时重新校验权限、执行证据及期限。 |
| 登录失效 | 停止 SSE 并清除页面里的任务数据。重新登录后返回原任务。 |

`GET /api/v1/tasks` 支持 `status`、`limit`（1–100，默认 25）和可选的 `cursor`。游标使用上页末条 Task ID，服务从当前用户的任务中解析其提交时间。响应提供 `items` 与 `next_cursor`，使用 `Cache-Control: no-store`。Run 历史与已提交对话通过现有详情和会话消息接口读取。

## Trace 与执行凭据

每次实际进入 nanobot Runtime 的 Run 可写入一个现有 Langfuse Agent 根 Trace。脱敏后的 `task_id`、`run_id`、`agent_id`、`task_generation` 关联根及其 Generation 和 Tool Span。同一个 Task 的各代次共用 Task ID，各 Run 保留独立 Trace ID。工具在凭据提交后进入既有 Tool Span，`tool_execution_id` 对应 MySQL 执行凭据；原生模型调用 ID、工具参数、输入输出和凭据内容留在原有隐私边界。

Worker 在收到 Runtime 启动事件后尝试保存 Trace ID，持有有效租约且代次匹配才能写入。最终事务可为缺失的 Trace ID 补写。Langfuse 的状态描述 Runtime 的执行结果，MySQL Task 终态和 `result_committed` Checkpoint 描述平台已提交的结果。遇到导出故障，任务继续按数据库的事务结果推进。 [Langfuse 配置](observability.md)

## 验收

- Playwright 使用真实 Vue 页面、登录、MySQL、Redis 和 ARQ，验证列表、提交、刷新后重放、最终结果覆盖临时输出、取消、安全重试、查看旧 Run、登录过期回跳和只读权限。小屏检查覆盖任务详情。
- 固定版 nanobot 通过本机测试模型发送真实模型和 MCP 调用。第一次 Runtime 完成后注入 MySQL 结果事务回滚，验证旧 Run Trace ID 保留及后继代次关联。两代各保留一个 Agent 根、两条原生 Generation 和一条与凭据匹配的 Tool Span。使用真实脱敏 OTLP HTTP 传输，测试导出失败时的任务成功及敏感标记过滤。
- 单元测试覆盖断线使用最后读取的序号、超出 JavaScript 安全整数范围的游标、旧代次输出隔离、重试冲突和退出时清理。

复验时先构建前端，再运行任务中心和本机 OTLP 测试。MySQL 使用一次性测试库，Redis 使用专用测试实例。

```bash
npm --prefix frontend run build
npm --prefix frontend test
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 AGENTCORE_BROWSER_TEST=1 \
  PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" .venv/bin/python -m pytest -q \
  backend/tests/test_task_center.py backend/tests/test_task_observability.py
```

全量回归启用了 MySQL、Redis 和 Chromium，后端 858 项与前端 94 项全部通过。生产构建、格式检查、三份上游指纹和 Alembic 迁移头校验通过。Phase 2 的 420 个样本与 84 组功能指标与上一版一致。ARQ 在关闭测试 Worker 时产生 5 条上游弃用提示。
