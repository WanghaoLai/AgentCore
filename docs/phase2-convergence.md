# Phase 2 已实现子任务收敛记录

2026-11-20，依据用户授权，按“数据库迁移与启动 → 工具 Span 口径 → 后续验收门”执行。起点为 `015f39e`。不提前实施 Task 2.7–2.12，不开放真实子 Agent、MCP 或插件，不引入 wire 精确计费、费用硬上限及复杂持久恢复。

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

待本步骤完成后记录实际修改和验证结果。

## 3. 后续验收门

待收敛时明确多 Agent、真实业务工具及共享记忆的证据、依赖和禁止提前开放的边界。
