# AgentCore

基于 FastAPI 与 nanobot SDK 的 Agent 运行接口。

支持 `POST /api/v1/chat/stream` 的 SSE 流式响应和 `/chat` 的 Fetch 聊天页面，包含标准事件转换、错误处理、断连清理与敏感数据过滤。

安装、运行、测试及事件协议见 [SSE 流式对话](docs/streaming.md)。

MySQL 连接、8 张基础业务表、初始化命令与数据约束见 [数据库设计](docs/database.md)。

完整 Vue 前端（登录、工作台、会话、Agent、模型和个人中心）的启动与接口约定见 [前端开发文档](docs/frontend.md)。
