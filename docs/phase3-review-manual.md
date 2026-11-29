# Phase 3 完成审查与人工验证

本次审查以 Phase 3 最终实现 `f688464` 为基线，并核对当前工作树。Phase 4 的独立设计提交 `2b54609` 仅包含文档与测试。业务验收采用隔离的 MySQL、Redis、固定版 nanobot、受控模型及本机 OTLP。 [Phase 3 初始源码审查](phase3-task3.1.md) · [Phase 3 发布验收](phase3-acceptance.md) · [Phase 2 来源审查](phase2-source-audit.md) · [Phase 4 首轮设计](phase4-task4.1.md)

## 逐项审查

### 阶段目标

阶段目标已在约定范围内实现。旧聊天仍使用现有 Harness、Runtime Adapter 和原有会话流程。后台任务的执行、控制、事件与最终结果由 MySQL 提交。下表沿用需求的 1–23 编号。

### 实施范围

| 编号 | 验收项 | 结论与证据 |
| --- | --- | --- |
| 1 | Task、Run、Event、Checkpoint 和状态机 | 通过。迁移 `0006_durable_tasks` 还建立 Outbox 和工具凭据。真实 MySQL 验证空库及含历史数据的 `0005` 升级、租户外键和竞争转换。 [冻结结构](../backend/app/db/task_schema_v1.py#L74) · [迁移测试](../backend/tests/test_task_schema_mysql.py) |
| 2 | Redis + ARQ 独立 Agent Worker | 通过。Relay 和 Worker 独立启动，Worker 每进程并发一条任务，可由多个进程争抢。 [Worker](../backend/app/tasks/worker.py#L290) · [独立进程测试](../backend/tests/test_task_delivery_integration.py#L398) |
| 3 | 提交、可靠投递与原子领取 | 通过。提交将首代 Run、事件、会话和 Outbox 同事务写入。Relay 退避重投，Worker 按数据库行锁领取。 [提交](../backend/app/tasks/service.py#L109) · [投递测试](../backend/tests/test_task_delivery_integration.py) |
| 4 | 持久状态、事件及 SSE 重连 | 通过。按任务内递增事件序号回放，支持 `Last-Event-ID`、历史缺失与终态已读响应。 [SSE](../backend/app/tasks/events.py#L125) · [事件测试](../backend/tests/test_task_events.py) |
| 5 | 取消、超时、租约、心跳与过期检查 | 通过。Worker 监听控制意图、续租并取消本地执行，Relay 扫描过期任务。清理失控时隔离 Worker。 [监督器](../backend/app/tasks/supervision.py#L13) · [生命周期测试](../backend/tests/test_task_lifecycle_integration.py) |
| 6 | 平台 Checkpoint 与中断检测 | 通过。存储输入就绪、外部准入、工具和结果提交边界，和同作用域的事件相绑定。 [Checkpoint](../backend/app/tasks/repository.py#L610) · [Task 3.6](phase3-task3.6.md) |
| 7 | 基于 nanobot 的安全恢复 | 按边界通过。调用准入前失联可在新 Run 自动恢复，跨过准入的中断需要显式请求并通过只读证据校验。原生 SQLite 作为诊断证据。 [恢复实现](../backend/app/tasks/recovery.py#L30) · [原生中断实测](../backend/tests/test_task_recovery.py) |
| 8 | 工具凭据、幂等与重试 | 按边界通过。先提交工具凭据再调用。只读知识工具走已审计链路，稳定下游幂等键通过隔离效果账验证。 [ToolLedger](../backend/app/tasks/tool_executions.py#L53) · [效果测试](../backend/tests/test_task_tool_executions.py) |
| 9 | Vue3 任务中心、执行详情与控制 | 通过。支持列表、筛选、提交、查询、取消、显式重试、代次和凭据展示。真实浏览器覆盖重新登录与回放。 [任务中心](../frontend/src/views/TasksView.vue) · [浏览器测试](../backend/tests/test_task_center.py) |
| 10 | Langfuse Task / Run / Agent / Tool 关联 | 按验证范围通过。实际 SDK 的两个 Run 通过同一 Task ID 关联，工具 Span 对应已持久化的凭据。验收使用本机 OTLP。 [追踪测试](../backend/tests/test_task_observability.py) |
| 11 | 自动化、故障注入、回归与文档 | 通过。专项与全量脚本检查跳过计数，并覆盖浏览器、MySQL、Redis、进程故障、OTLP 与回滚。 [复验脚本](../scripts/task_runtime_faults.py) · [验收报告](phase3-acceptance.md) |

### 开发约束

| 编号 | 验收项 | 结论与证据 |
| --- | --- | --- |
| 12 | 优先复用 RunStream、取消、会话及 Checkpoint | 通过。AgentCore 调用 SDK RunStream，沿用原生取消和 SQLite 会话，MySQL 保存可审计边界。原生会话恢复与平台重试的细节见专项。 [Adapter](../backend/app/runtime/adapters/nanobot.py) · [原生恢复边界](phase3-task3.6.md) |
| 13 | 沿用 Agent Loop、MCP、Skill、治理与预算 | 通过。后台执行复用既有治理和预算；只读 MCP 装配复用 SDK，旧聊天的 Skill 契约由 Phase 2 回归覆盖。 [Runtime 装配](../backend/app/runtime/configured.py) · [Phase 2 验收](phase2-acceptance.md) |
| 14 | MySQL 权威，Redis 负责协调 | 通过。Redis 队列含版本化执行地址。Redis 丢失后从数据库 Outbox 重投。 [协议](../backend/app/tasks/dispatch.py#L32) · [重建测试](../backend/tests/test_task_operations.py#L153) |
| 15 | 条件更新、状态、租约与代次围栏 | 通过。Outbox 以认领令牌条件确认，业务操作锁定 Task 和当前 Run 并核查归属、租约及期限。 [认领确认](../backend/app/tasks/dispatch.py#L160) · [领取](../backend/app/tasks/repository.py#L120) |
| 16 | 投递确认与执行成功分离 | 通过。Redis 确认后 Task 可仍是 `queued`。成功状态以最终消息、事件和 `result_committed` 同事务提交为准。 [终态事务](../backend/app/tasks/service.py#L448) · [事务回滚测试](../backend/tests/test_task_observability.py) |
| 17 | 取消与外部效果分别核对 | 通过。停止意图与工具凭据分别记录。未决工具可以与取消请求同时存在，后续保留 `needs_review`。 [隔离效果测试](../backend/tests/test_task_tool_executions.py#L176) |
| 18 | 非幂等操作禁止盲目自动重试 | 通过。未知工具效果拒绝安全重试，自动恢复要求未越过外部准入且证据完整。 [重试围栏](../backend/app/tasks/repository.py#L324) · [进程故障测试](../backend/tests/test_task_tool_executions.py#L303) |
| 19 | 外部效果保证范围 | 通过。应用保证持久化调用准入和代次围栏，下游效果去重取决于具体契约。效果类工具本轮以模拟下游验收。 [工具凭据设计](phase3-task3.7.md) |
| 20 | Phase 4 审批及 Phase 5 DAG 留在后续 | 通过。Phase 3 实现止于工具准入、待核对和现有任务控制。Phase 4 当前为独立设计，尚未纳入功能验收。 [Phase 4 审查](phase4-task4.1.md) |
| 21 | 最小化、可控、模块化、可测试 | 通过。复用原有进程和依赖，状态机、投递、监督、恢复和工具台账分模块，能独立注入故障。 [专项脚本](../scripts/task_runtime_faults.py) |
| 22 | 现有功能与无关改动检查 | 通过。对照 `9d593a9..f688464` 的分阶段提交，旧聊天、MCP、RBAC、预算、隐私和观测由既有用例回归。 [Phase 2 基线](baselines/phase2.json) |
| 23 | 每个模块有测试、验收和文档 | 通过。Task 3.1–3.9 记录按模块索引，与代码和自动化证据链接。 [验收矩阵](phase3-acceptance.md) |

## 人工验证准备

以下命令从仓库根目录在同一个 **Bash** 会话中执行，使用已安装的项目依赖及 `curl`、`jq`、`redis-server`。准备一个本机专用 MySQL 8 实例及可迁移的 `agentcore` 库。应用连接要求库名为 `agentcore`，所以故障演练使用独立实例或隔离开发环境。以下示例用端口 `13306`，按实际专用实例替换。只验浏览器正常功能时也可用已有开发环境，并直接从下一节浏览器步骤开始。MySQL、Redis 和进程故障演练使用专用资源。

如果专用实例尚无库，由该实例的管理员先执行 `CREATE DATABASE agentcore CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci`，并授权验收账号迁移及操作该库。记录实例端口和账号以便核对目标。

```bash
umask 077
mkdir -p .local
export DATA_DIR="$(mktemp -d "$PWD/.local/phase3-manual.XXXXXX")"
export DB_ENABLED=true DB_HOST=127.0.0.1 DB_PORT=13306 DB_DATABASE=agentcore DB_UNIX_SOCKET=''
read -rp '专用 MySQL 用户名 ' DB_USER
read -rsp '专用 MySQL 密码 ' DB_PASSWORD
printf '\n'
export DB_USER DB_PASSWORD
export PYTHONPATH="$PWD/backend" AUTH_SECRET='' CREDENTIAL_ENCRYPTION_KEY=''
export DURABLE_TASKS_ENABLED=true TASK_SUBMISSIONS_PAUSED=false
export TASK_QUEUE_NAME=agentcore:manual:v1 TASK_REDIS_URL="unix://$DATA_DIR/redis.sock"
export TASK_QUEUE_TIMEOUT_S=90 TASK_RUN_TIMEOUT_S=30 TASK_MAX_RUNS=2 TASK_REDELIVERY_S=2
export TASK_HEARTBEAT_S=2 TASK_LEASE_S=10 HARNESS='{"enabled":true}'
export OBSERVABILITY_ENABLED=false PHASE3_MANUAL_MODEL_KEY=phase3-fixture-key
export VITE_DATA_MODE=api VITE_API_BASE_URL=/api/v1
phase3_redis_bin=redis-server   # 可换成本机 redis-server 的绝对路径
phase3_api=http://127.0.0.1:18080/api/v1

.venv/bin/alembic -c backend/alembic.ini upgrade head
.venv/bin/alembic -c backend/alembic.ini current
.venv/bin/alembic -c backend/alembic.ini check
.venv/bin/python -m app.bootstrap --email phase3-owner@example.test --generate-password
npm --prefix frontend run build
```

预期 Alembic 当前版本为 `0006_durable_tasks`，模型相比数据库无需新增迁移。空库初始化生成的账户密码保存在 `$DATA_DIR/bootstrap-admin.txt`。如果专用实例已有验收账号，用现有账号登录。

```bash
phase3_start_redis() {
  "$phase3_redis_bin" --port 0 --unixsocket "$DATA_DIR/redis.sock" \
    --unixsocketperm 700 --save '' --appendonly no --dir "$DATA_DIR" \
    >"$DATA_DIR/redis.log" 2>&1 &
  phase3_redis=$!
}
phase3_start_worker() {
  .venv/bin/python -m app.tasks.worker >>"$DATA_DIR/worker.log" 2>&1 &
  phase3_worker=$!
}
phase3_start_redis
.venv/bin/python -m uvicorn scripts.fixtures.phase3_manual_model:app \
  --host 127.0.0.1 --port 18081 >"$DATA_DIR/model.log" 2>&1 &
phase3_model=$!
.venv/bin/python -m uvicorn app.main:app \
  --host 127.0.0.1 --port 18080 >"$DATA_DIR/api.log" 2>&1 &
phase3_backend=$!
curl -fsS --retry 10 --retry-connrefused http://127.0.0.1:18080/health
.venv/bin/python -m app.tasks.dispatch >"$DATA_DIR/relay.log" 2>&1 &
phase3_relay=$!
.venv/bin/python -m app.tasks.inspection
```

预期 API 健康，检查命令显示 Redis 可达。先保持 Worker 停止，以观察未领取的任务。模拟模型默认延迟 3 秒，`[slow]` 延迟 20 秒，`[timeout]` 延迟 45 秒，`[knowledge]` 请求已启用的内置文档查询。模型健康接口返回请求次数，便于核实未被领取的任务是否调用了模型。

## 登录、建模与原子提交

可在 `http://127.0.0.1:18080/app/` 用真实 API 模式登录。在「模型配置」创建 OpenAI Compatible 模型，模型 ID 填 `phase3-manual`，Base URL 填 `http://127.0.0.1:18081/v1`，使用测试 Key `phase3-fixture-key`，最大输出 Token 填 256。再从「Agent 管理」创建并启用绑定此模型的 Agent。下面是等效 API 操作，若已在页面创建，取得现有 Agent ID 即可。

```bash
read -rsp '验收账号密码 ' phase3_password
printf '\n'
phase3_token="$(printf %s "$phase3_password" |
  jq -Rs --arg email phase3-owner@example.test '{email:$email,password:.}' |
  curl -fsS "$phase3_api/auth/login" -H 'Content-Type: application/json' --data-binary @- |
  jq -er .access_token)"
unset phase3_password
phase3_auth="Authorization: Bearer $phase3_token"
phase3_model_id="$(curl -fsS "$phase3_api/model-configs" -H "$phase3_auth" \
  -H 'Content-Type: application/json' \
  -d '{"name":"Phase 3 manual","provider":"custom","model":"phase3-manual","base_url":"http://127.0.0.1:18081/v1","api_key":"phase3-fixture-key","max_tokens":256}' |
  jq -er .id)"
phase3_agent_id="$(jq -nc --arg id "$phase3_model_id" '{name:"Phase 3 manual",model_config_id:$id}' |
  curl -fsS "$phase3_api/agents" -H "$phase3_auth" -H 'Content-Type: application/json' --data-binary @- |
  jq -er .id)"

phase3_id() { .venv/bin/python -c 'from uuid import uuid4; print(uuid4())'; }
phase3_submit() {
  jq -nc --arg id "$phase3_agent_id" --arg prompt "$1" '{agent_id:$id,message:$prompt}' |
    curl -fsS "$phase3_api/tasks" -H "$phase3_auth" -H 'Content-Type: application/json' \
      -H "Idempotency-Key: $2" --data-binary @-
}
phase3_details() { curl -fsS "$phase3_api/tasks/$1" -H "$phase3_auth"; }
phase3_control() {
  phase3_details "$1" |
    jq -c '.generation as $gen | .runs[] | select(.generation==$gen) | {generation,run_id:.id}' |
    curl -sS -w '\nHTTP %{http_code}\n' "$phase3_api/tasks/$1/$2" \
      -H "$phase3_auth" -H 'Content-Type: application/json' --data-binary @-
}
phase3_key="$(phase3_id)"
phase3_task="$(phase3_submit '验证幂等提交' "$phase3_key" | jq -er .task_id)"
phase3_submit '验证幂等提交' "$phase3_key" | jq '{task_id,generation,status}'
phase3_details "$phase3_task" | jq '{status, generation, checkpoints:.runs[0].checkpoints}'
.venv/bin/python -m app.tasks.inspection
```

1. 重复提交应得到同一 Task ID 和代次 1。相同 Key 改写消息再次提交，预期 HTTP 409。Worker 停止时 Task 为 `queued`，检查命令可看到活动 Outbox，模型调用数保持原值。
2. 可另建一条排队任务，调用 `phase3_control <Task ID> cancel` 或在任务详情点击「取消任务」。预期直接为 `cancelled`，模型仍未收到调用。
3. 执行 `phase3_start_worker`。第一条任务完成后，预期 `succeeded`，Checkpoint 依次包括 `input_ready`、`external_start_possible`、`result_committed`；`http://127.0.0.1:18081/health` 的调用计数增加一次。
4. 在浏览器从侧栏打开「任务中心」，按状态筛选并进入任务详情。页面可看见当前 Run、时间、代次和已提交结果。可用不同的同租户账号请求同一 Task，预期列表无该记录，详情及 SSE 返回 404；只读账号写操作返回 403。

## SSE 回放与最终结果

提交 `[slow] 观察恢复`，等待页面出现「演练第一段。」，刷新或离开再进入任务详情。期望读回已提交的第一段，任务保持运行，并最终展示已提交结果。用终端复验时在第一次订阅主动断开，再从已收到的事件续读。

```bash
phase3_live="$(phase3_submit '[slow] SSE 回放' "$(phase3_id)" | jq -er .task_id)"
# 正常以 curl 超时结束第一次读取。只中断 HTTP 订阅。
curl -sSN --max-time 8 "$phase3_api/tasks/$phase3_live/events" -H "$phase3_auth" \
  >"$DATA_DIR/first.sse" || test "$?" -eq 28
phase3_cursor="$(awk '/^id: / {last=$2} END {sub(/\r$/, "", last); print last}' "$DATA_DIR/first.sse")"
test -n "$phase3_cursor"
curl -fsSN "$phase3_api/tasks/$phase3_live/events" -H "$phase3_auth" \
  -H "Last-Event-ID: $phase3_cursor" >"$DATA_DIR/resumed.sse"
grep -E '^(id:|event:)' "$DATA_DIR/resumed.sse"
phase3_details "$phase3_live" | jq '{status, session_id, last_event_id, runs}'
```

续读事件的第一个 ID 应大于旧游标，最后一条业务事件为 `task.succeeded`。用详情返回的 `session_id` 请求 `GET /api/v1/sessions/{session_id}/messages`，助手消息应为 `completed` 且和页面一致。以最新终态游标再次订阅，预期 HTTP 204。若第一次没有读到文本，查看 Worker 和模型日志，再新建一条验证任务。

## 生命周期和故障演练

| 场景 | 操作 | 合格表现 |
| --- | --- | --- |
| 运行中取消与心跳 | 提交 `[slow] 主动取消`。在第一段出现后，两次读取详情的 `runs[-1].heartbeat_at` 和 `lease_expires_at`，间隔约 3 秒。随后点击取消或调用 `phase3_control <Task ID> cancel`。 | 心跳与租约推进。取消返回 202 或操作已经完成时返回当前状态；在慢模型窗口内应先看到取消意图、再到 `cancelled`。该意图阻止安全重试。 |
| 运行超时 | 提交 `[timeout] 验证截止`。持续读取任务详情和 SSE。 | 模型会停在第二段之前。约 30 秒后记录 `deadline_exceeded`，正常清理时最终为 `timed_out`。若清理结果不明，核对 `needs_review` 及其原因。 |
| 排队超时 | 当前 Worker 空闲时，执行 `kill -TERM "$phase3_worker"; wait "$phase3_worker"`，保持 API、Relay、Redis 运行并提交任务，等待超过 90 秒。 | Task 从 `queued` 变为 `timed_out`，原因 `queue_timeout`。随后启动 Worker，模型调用数应保持原值。 |
| Worker 失联与显式重试 | 提交 `[slow] Worker 失联`。看到第一段且详情已有 `external_start_possible` 后，立即向本实验的 Worker PID 发 `kill -KILL "$phase3_worker"`，回收其进程。保持 Relay 运行，等待约一个 10 秒租约周期。原 Run 期限结束前，调用 `phase3_control <Task ID> retry`，再启动 Worker。 | 旧 Run 为 `interrupted`，任务进入 `needs_review`，Relay 无自动后继。无工具未知效果且配置未改时，显式请求返回 202 并建立代次 2。原 Run 历史继续可查，后继独立执行。若耗尽原 Run 期限，重试应返回 409，另起演练任务。 |
| Redis 断线与丢队列 | 停止空闲 Worker。提交任务，看到 Outbox 为 `enqueued` 后，只停止本实验 Redis `kill -TERM "$phase3_redis"; wait "$phase3_redis"`。Redis 关闭时再提交一条。执行 inspection，随后调用 `phase3_start_redis` 和 `phase3_start_worker`。 | Redis 关闭时 MySQL 仍接受任务，可观测到未投递记录或 Redis 错误。空 Redis 暖起后，Relay 从 MySQL 回补队列，未超期的任务各成功一次。模型调用次数与实际成功的受控任务数相符。 |
| 排空 | 让 Worker、Relay 保持运行。先选择一条已接收任务。结束活跃的 SSE 读取后，只重启本实验 API。用同样的 Uvicorn 命令，给该启动命令传入 `TASK_SUBMISSIONS_PAUSED=true` 并更新 PID。 | 新请求返回 503 `task_submissions_paused`，列表显示暂停。已有任务仍可查询、取消与执行。等待 inspection `drained=true`，保留并检查历史 `needs_review` 与未知工具效果。 |

如需查看 MySQL 最终证据，用隔离实例的 MySQL 客户端连接，在 SQL 中将占位符换成刚才从 API 得到的 Task UUID。只查询状态、序号和关联键即可。

```sql
SET @task_id = '<粘贴本次验收任务 UUID>';
SELECT status, reason, stop_intent, current_generation, finished_at
FROM tasks WHERE id = @task_id;
SELECT generation, status, reason, external_start_possible, heartbeat_at, lease_expires_at
FROM task_runs WHERE task_id = @task_id ORDER BY generation;
SELECT seq, generation, event_type FROM task_events WHERE task_id = @task_id ORDER BY seq;
SELECT generation, kind, event_seq FROM task_checkpoints WHERE task_id = @task_id ORDER BY event_seq;
SELECT generation, status, dispatch_seq, attempt_count, last_error_code
FROM task_outbox WHERE task_id = @task_id ORDER BY generation;
SELECT generation, id, capability_id, state FROM tool_executions WHERE task_id = @task_id;
```

## 工具、Langfuse 和精确故障注入

先使用验收管理员通过 API 登记内置知识服务，并将该服务绑定到本次新建的实验 Agent。第二个请求按返回的修订号执行。只做浏览器操作时，登记完成后也可在「能力与技能」选择实验 Agent，在「知识与 MCP 服务」勾选该服务并保存。

```bash
phase3_mcp_revision="$(curl -fsS "$phase3_api/mcp/servers" -H "$phase3_auth" | jq -er .revision)"
phase3_mcp_server="$(jq -nc --argjson revision "$phase3_mcp_revision" \
    '{expected_revision:$revision,name:"Phase 3 manual knowledge",transport:"knowledge",tools:["get_document"]}' |
  curl -fsS "$phase3_api/mcp/servers" -H "$phase3_auth" \
    -H 'Content-Type: application/json' --data-binary @-)"
printf '%s' "$phase3_mcp_server" |
  jq -c '{expected_revision:.revision,server_ids:[.server.id]}' |
  curl -fsS -X PUT "$phase3_api/agents/$phase3_agent_id/mcp" -H "$phase3_auth" \
    -H 'Content-Type: application/json' --data-binary @-
```

1. 提交 `[knowledge] 读取内置文档`，详情应显示 `get_document` 的执行凭据。SSE 应先有 `tool.execution_started`，再有 `tool.execution_succeeded`。对于已启用此能力的任务，模拟模型的调用计数应增加两次。
2. 有独立 Langfuse 测试项目时，配置 API/Worker 的 `OBSERVABILITY_ENABLED=true` 及对应 `LANGFUSE_*`，重启实验实例并再次执行知识任务。由任务详情复制 Trace ID，在 Langfuse 核对 `task_id`、`run_id`、`agent_id`、`task_generation` 和 `tool_execution_id`。两代 Run 应有独立 Trace 并共用 Task ID。页面最终结果使用 MySQL 的状态和 Checkpoint 验证。 [观测配置和脱敏规则](observability.md)
3. 以下命令由人手触发精确时点的故障用例，使用自动生成的随机 MySQL 测试库及本机隔离下游。适合验证调用前崩溃、原生结果与 MySQL 结果提交间隙、未知副作用以及 OTLP 故障。现场由测试断言提供证据。

```bash
AGENTCORE_MYSQL_TEST=1 AGENTCORE_REDIS_TEST=1 \
  AGENTCORE_REDIS_SERVER="$(command -v "$phase3_redis_bin")" \
  .venv/bin/python -m pytest -vv --tb=short \
  backend/tests/test_task_recovery.py::test_killed_before_admission_recovers_once_with_an_isolated_run \
  backend/tests/test_task_recovery.py::test_killed_after_native_persistence_requires_review \
  backend/tests/test_task_tool_executions.py::test_operation_contract_passes_stable_key_and_deduplicates_effects \
  backend/tests/test_task_tool_executions.py::test_sigkill_with_started_receipt_never_replays_effect \
  backend/tests/test_task_observability.py::test_task_run_attempts_and_receipts_join_native_spans_on_local_otlp
```

上面的测试变量 `AGENTCORE_REDIS_SERVER` 需要 Redis 可执行文件的绝对路径。如当前 Shell 已用实验端口和凭据覆盖 `DB_*`，则测试也会使用该专用 MySQL 实例，测试用户需具备创建和删除随机测试库的权限。通过标准包括调用前中断只产生一个新代次、SQLite 写入后崩溃留待核对、效果未知时拒绝重跑，以及 OTLP 导出失败时任务仍以 MySQL 事务结论为准。

## 回归旧入口

1. 用同一个验收 Agent 从「Agent 工作台」发送一条普通消息，等到模型结束，再刷新会话。预期回复仍在会话历史中，任务中心只列后台 Task。
2. 在工作台发送带 `[slow]` 的测试消息，看到第一段后点停止生成，刷新确认会话终态。再从任务详情复验后台取消，两个入口各自更新自己的运行和会话。
3. 对后台任务提交包含假 Key `phase3-fixture-key` 的消息，在任务详情和会话消息接口核对可见内容已遮蔽。本机 OTLP 与工具输入输出的脱敏由专项测试同时验证。

## 收尾

排空并检查待核对 Run。对仍在运行且由本次实验创建的 PID 发送 SIGTERM 并等待退出。清除当前 Shell 的实验 Token、数据库密码和配置变量。保存所需日志、事件、Task ID、Run ID、观测 ID 和结果截图，记录期望与实测。生产故障与回滚操作沿用 [Phase 3 运维手册](phase3-acceptance.md)。

## 本轮复审记录

2026-11-29，在隔离环境执行 `scripts/task_runtime_faults.py --full`。后端 872 项通过，跳过、失败和错误均为 0，包含本次新增的 6 项文档与模拟模型验证。前端 42 项流式协议测试和 53 项组件单测通过。生产构建、前端格式、三份上游快照与 Alembic 单迁移头 `0006_durable_tasks` 检查均通过。ARQ 停止测试 Worker 时出现 6 条 Redis 客户端关闭方法弃用提示。

固定版 nanobot 实际连接本机模拟模型，成功提交文本任务并持久化内置只读工具凭据。浏览器端到端、进程故障和链路导出使用全量套件中的隔离用例完成。手册中的命令另做 Bash 语法验证，可按现场环境复演。独立 Langfuse 项目的页面核对由现场环境执行，本轮链路证据来自本机 OTLP。 [全量验收脚本](../scripts/task_runtime_faults.py) · [模拟模型验收](../backend/tests/test_phase3_manual_review.py)
