# AgentCore Vue 前端

当前模型配置已支持页面录入个人 API Key、加密存储和模型发现，新增 0003 迁移；具体字段和权限以 [模型配置文档](model-configuration.md) 为准。


安装、初始化管理员与完整验收参见 [Phase 1 文档](phase1.md)。

前端采用 Vue 3、Vite、TypeScript、Element Plus、Pinia、Vue Router 和 Axios。工作台复用已有 POST SSE Fetch 客户端；页面样式参考提供的原型，采用浅灰侧栏、蓝紫主色、卡片式配置和工具执行时间线。

## 启动与构建

需要 Node.js 22.13+，建议 Node.js 24。从项目根目录执行：

```sh
npm ci --prefix frontend
npm run dev --prefix frontend
```

打开终端打印的地址，默认 `http://127.0.0.1:5173/app/`。入口会进入登录页；点击“免登录体验演示空间”可直接体验全部页面。默认使用真实平台登录；显式设置 `VITE_DATA_MODE=demo` 时登录表单才使用演示身份。

```sh
npm run typecheck --prefix frontend
npm test --prefix frontend
npm run format:check --prefix frontend
npm run build --prefix frontend
```

构建产物输出到 `frontend/dist`，已被 Git 忽略。FastAPI 增加 `/app/` 静态入口与 Vue Router history 回退，构建后可通过 `http://127.0.0.1:8000/app/` 访问。未构建时该入口返回 503；缺失资源和越界路径返回 404。原 `/chat` 跳转至带认证的工作台。

反向代理部署时，`/app/assets/` 提供构建资源，其余 `/app/*` 页面路径回退到 `frontend/dist/index.html`；`/api/*`、`/health` 转发给 FastAPI。构建 base 为 `/app/`，不要把 API 请求回退成 HTML。

## 页面与交互

| 路径（均在 `/app` 下） | 能力 |
| --- | --- |
| `/login` | 邮箱/密码校验、密码显隐、记住邮箱、演示入口、登录跳转保护 |
| `/overview` | 当前配置与会话概览、最近动态、继续会话、实际 `/health` 连接状态 |
| `/workbench` | 选择 Agent 新建会话、Markdown 回答、流式增量、工具状态、运行概览、停止生成、复制回答、会话导出 |
| `/sessions` | 会话搜索、Agent 筛选、收藏、重命名、归档/恢复、删除、分页、历史查看与导出 |
| `/agents` | 分类/状态筛选、创建与编辑、提示词和模型关联、启停、副本、受关联保护的删除 |
| `/models` | 模型配置、服务地址、凭据引用、Temperature、输出 token 上限、启停、受关联保护的删除 |
| `/profile` | 显示名称、空间与角色信息、浏览器保存偏好、演示重置、连接模式说明 |

空状态、错误提示、表单校验和移动端侧栏已补齐。手机端隐藏运行侧栏，保留完整对话和输入操作。`N` 可在非输入区域新建会话；`⌘K` / `Ctrl+K` 搜索会话；输入区 Enter 发送、Shift+Enter 换行，输入法组词期间不会误发送。

附件首版仅支持最多 3 个、每个不超过 64 KB 的 TXT/MD/CSV 文本。内容在浏览器读取，发送时拼接到本条消息，整体遵守 20000 字符限制；不提供独立文件上传、二进制解析或文件知识库服务。

## 演示与后端边界

默认 `VITE_DATA_MODE=api`。显式演示模式或演示入口的行为：

- 登录身份、配置和示例会话为本地演示；工具状态与回复为模拟输出，界面和回复均有说明。
- 默认数据仅在页面内存；刷新后回到示例。个人中心可明确开启浏览器持久化，也可关闭或重置。该选项只影响同一浏览器的演示数据，不能代替账户级后端存储。
- 密码不保存，访问令牌不生成。仅演示身份开关保存在 sessionStorage，用户选择“记住邮箱”时才保存邮箱。
- 不向 MySQL 写入示例，不连接真实模型，不改动 nanobot 原生会话存储。

复制 `frontend/.env.example` 为 `frontend/.env.local` 可配置：

```dotenv
VITE_DATA_MODE=api
VITE_API_BASE_URL=/api/v1
VITE_PROXY_TARGET=http://127.0.0.1:8000
```

`api` 模式启用真实登录与资源 API 调用，登录表单将密码提交给 `/auth/login`，不接受浏览器自造 JWT；访问令牌只保存在页面内存。刷新通过 HttpOnly Cookie 恢复身份与内存令牌，再读取数据库历史。所有资源请求通过 Axios 附带 Bearer header，SSE 使用 Fetch 附带同一 header；401 会退出并清理运行状态。生产环境应通过 HTTPS 提供服务。前端不会计算密码哈希，Argon2id 应由后端负责。

后端已实现下述接口；API 失败会显示错误，不静默回退为演示数据。

`VITE_*` 会成为浏览器可见配置，不能填入数据库密码、模型 API key 或 JWT 签名密钥。前端的 env 目录为 `frontend`，不会读取项目根目录的 MySQL `.env`。

## API 约定

统一前缀 `/api/v1`，组件使用 camelCase，`src/api/index.ts` 负责 snake_case DTO 转换。列表响应暂约定为数组；分页、租户切换及后端返回包装格式可在联调时集中调整服务层。

| 方法和路径 | 用途 | 当前后端 |
| --- | --- | --- |
| `POST /auth/login` | `{email,password}` → `{access_token,user}` | 已实现 |
| `PATCH /users/me` | 修改 `display_name` | 已实现 |
| `GET/POST /agents`、`PATCH/DELETE /agents/{id}` | Agent 列表及配置管理 | 已实现 |
| `GET/POST /model-configs`、`PATCH/DELETE /model-configs/{id}` | 模型配置管理 | 已实现 |
| `GET/POST /sessions`、`PATCH/DELETE /sessions/{id}` | 会话列表、创建、修改、删除 | 已实现 |
| `GET /sessions/{id}/messages` | 用户可见消息历史 | 已实现 |
| `POST /chat/stream` | `{message,session_id}` → AgentCore 标准 SSE | 已实现 |
| `GET /health`（无 `/api/v1` 前缀） | 服务连接状态 | 已实现 |

登录用户 DTO：`id,email,display_name,role_code,tenant_id,tenant_name`。服务端需从认证上下文确定用户及租户，禁止信任浏览器提交的角色。

Agent 字段包括 `name,description,category,icon,model_config_id,system_prompt,is_enabled`；模型字段包括 `name,provider,model,base_url,credential_ref,temperature,max_tokens,is_enabled`；会话支持 `agent_id,title,status,starred`。展示字段已通过 Alembic 迁移持久化。

消息只映射 user/assistant 公开字段，不将历史重新发送给模型。后端根据会话验证归属并解析 Agent 与模型配置。管理按钮由前端辅助展示，实际 JWT、Argon2id 和角色权限在后端验证。凭据解析首版只支持 `env:`。

## 运行与数据保护

- 对话回调绑定发起时的会话；切换会话不会串流。准备会话与生成期间拒绝重复发送。
- 停止或退出通过 AbortController 取消读取；未完成消息和工具标记为已停止。退出后的迟到接口响应不能恢复已清空的工作空间。
- 最终 `run.completed.content` 替换增量内容，避免重复追加；失败、异常 EOF、格式错误均显示未完成状态，绝不自动重试 POST。
- 原始 HTML 禁用，Markdown 再经 DOMPurify 过滤；外链使用 `noopener noreferrer`，远程图片/媒体不会自动加载。
- 模型表单接收凭据引用，后端首版只支持 `env:`，拒绝明文密钥以及含用户密码或查询参数的服务地址。错误弹窗不展示后端堆栈与原始错误体。

## 验证

前端包含原有 SSE 协议测试，以及 Pinia 状态、配置关联、消息归属、取消、退出清理、API DTO、凭据边界和 Markdown 渲染测试。后端新增生产静态资源与 SPA 路由测试。

```sh
npm test --prefix frontend
npm run typecheck --prefix frontend
npm run format:check --prefix frontend
npm run build --prefix frontend
AGENTCORE_MYSQL_TEST=1 python3 -m pytest -q
```

真实浏览器闭环脚本为 `tests/platform-browser.mjs`，由后端受控模型/MySQL 测试启动，运行方式见 Phase 1 文档。
