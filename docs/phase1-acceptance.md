# Phase 1 实现与验收记录

日期：2026-11-19。范围：补齐已有 Phase 1 审查发现的实现缺口，面向本地可信、单 worker 环境。

## 实际变更

1. API 数据库层切换为 SQLAlchemy AsyncSession + asyncmy；同步 PyMySQL 只保留给旧基线工具与兼容测试。锁住会话分配序号，拒绝重复运行与运行中删除/归档。
2. Alembic 接入已有库，保留 schema_migrations；0002 添加 category/icon/starred，启动检查迁移版本。现有 agentcore 已升级，alembic check 无差异。
3. Argon2id 密码、JWT、数据库身份与角色验证；登录/恢复/退出、个人资料与密码、用户创建、成员角色与状态接口。角色、租户、会话归属全部由后端确认。
4. 模型、Agent、会话 CRUD 与用户可见消息持久化。禁用、被引用删除、错误字段及凭据引用有服务端验证；未实现的 secret: 和 top_p 明确拒绝。
5. 项目专用 nanobot 配置，以真实 SDK 配置字段传模型参数，以 SOUL.md 传 Agent 提示词。关闭高风险工具及 MCP，关闭 SDK 输出原始对话的日志；原生上下文存储保持独立。
6. SSE 完成/失败/取消与进程重启恢复均保存终态；即使客户端未开始消费响应就断开，也执行清理回调。
7. Vue 默认 API 模式，HttpOnly Cookie 恢复身份、内存 Bearer、退出清理、刷新加载历史；演示空间仍独立可用。
8. 实际依赖锁、三份参考源码快照指纹、安装和数据边界文档更新；没有改动参考源码。

## 验证证据

| 边界 | 结果 |
| --- | --- |
| 后端全量（开启 MySQL 和浏览器开关） | 103 passed，无跳过 |
| 前端 SSE/单元测试 | 23 + 32 = 55 passed |
| TypeScript + Vite 生产构建 | 通过 |
| Ruff 检查/格式及 Prettier | 通过 |
| Python pip check | 无损坏依赖 |
| npm 安装审计 | 0 vulnerabilities |
| 参考源码指纹 | 3 份均通过 |
| 现有 agentcore 数据库 | 0002_frontend_fields head；ORM 无差异 |
| 实际应用启动 | /health、/health/db、管理员登录、资源列表及 /app/ 通过 |
| 浏览器 → API → 数据 → 回复 | 真实登录、MySQL 历史、SDK SSE、刷新恢复通过 |

后端数据库测试只使用随机 agentcore_test_<UUID> 库；结束时删除对应临时库。实际业务库仅执行已核对的迁移和首个本地管理员初始化。随机密码保存在 `.local/bootstrap-admin.txt`，权限 0600，被 Git 忽略。

真实 SDK 测试运行仓库内 nanobot 0.4.1 的配置解析、Provider HTTP 请求、流式处理及原生上下文续聊；外部模型由本地受控 OpenAI Compatible HTTP 端点替代，不消耗真实模型额度。它证明集成协议，不代表外部模型凭据、网络或回答效果验收。

Playwright 验证真实构建页面通过登录后加载两轮已保存消息，发送第三轮并等待正常结束，刷新后仍能恢复身份及三轮消息，且页面无未捕获异常。测试还检查 HttpOnly Cookie 和敏感内容过滤。截图输出到 `.local/phase1-browser.png`。

## 代码审查要点与边界

- MySQL 的 REPEATABLE READ 下，检查活跃运行使用锁定当前读，避免先前认证查询建立的快照遗漏新运行。
- MySQL 无 INSERT RETURNING；使用 eager_defaults 在 awaited flush 读取默认字段，避免异步响应序列化隐式 IO。
- 参数校验响应去掉原始 input，避免错误消息回显提交的密码；模型错误与数据库错误统一输出固定公开信息。
- SDK handle、bot 和执行锁在终止事件前清理；持久化取消在 shield 中完成。
- 只保留单 worker 的恢复机制；没有生产级隔离、分布式运行协调、令牌黑名单、邮件找回或外部密钥管理。
- JWT 退出/更换密码后已签发令牌在到期前仍有效；禁用成员则每次请求重新检查立即生效。
- MySQL 与 SDK 文件存储没有跨系统事务；异常崩溃可能需要核对历史，删除平台会话也不会擦除 SDK 原生文件。

下一步应由开发者配置真实模型凭据，针对实际供应商完成一次小额度人工验收；在此之前不将受控模型测试称为外部模型上线验收。暂不扩大至后续 Phase 的复杂任务与调度能力。
