# AgentCore Vue 前端

前端采用 Vue 3、Vite、TypeScript、Element Plus、Pinia、Vue Router 和 Axios。工作台复用已有 POST SSE Fetch 客户端；页面样式参考提供的原型，采用浅灰侧栏、蓝紫主色、卡片式配置和工具执行时间线。

## 启动与构建

需要 Node.js 22.13+，建议 Node.js 24。从项目根目录执行：

```sh
npm ci --prefix frontend
npm run dev --prefix frontend
```

打开终端打印的地址，默认 `http://127.0.0.1:5173/app/`。入口会进入登录页；点击“免登录体验演示空间”可直接体验全部页面。也可填写邮箱与任意非空密码后“登录演示空间”，页面会明确提示这是演示，不发送或保存密码。

```sh
npm run typecheck --prefix frontend
npm test --prefix frontend
npm run format:check --prefix frontend
npm run build --prefix frontend
```

构建产物输出到 `frontend/dist`，已被 Git 忽略。FastAPI 增加 `/app/` 静态入口与 Vue Router history 回退，构建后可通过 `http://127.0.0.1:8000/app/` 访问。未构建时该入口返回 503；缺失资源和越界路径返回 404。原 `/chat` 保留基础 SSE 验证页，其 HTML 移至 `frontend/legacy.html`；现有 `/api/v1/chat`、`/api/v1/chat/stream` 和数据库功能保持原有职责。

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

默认 `VITE_DATA_MODE=demo`：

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

`api` 模式启用真实登录与资源 API 调用，登录表单将密码提交给 `/auth/login`，不接受浏览器自造 JWT；访问令牌只保存在页面内存。刷新后需重新登录。所有资源请求通过 Axios 附带 Bearer header，SSE 使用 Fetch 附带同一 header；401 会退出并清理运行状态。生产环境应通过 HTTPS 提供服务。前端不会计算密码哈希，Argon2id 应由后端负责。

**当前后端只有聊天、SSE、健康检查和数据库连接。认证、资源 CRUD 与消息落库接口尚未实现。** 本次提供独立服务层及 DTO 约定，不冒充已联通；API 失败会显示明确错误，不静默回退或伪造成功。接口模式需要后端补齐下述接口后使用，演示空间可随时独立体验。

`VITE_*` 会成为浏览器可见配置，不能填入数据库密码、模型 API key 或 JWT 签名密钥。前端的 env 目录为 `frontend`，不会读取项目根目录的 MySQL `.env`。

## 预留 API 约定

统一前缀 `/api/v1`，组件使用 camelCase，`src/api/index.ts` 负责 snake_case DTO 转换。列表响应暂约定为数组；分页、租户切换及后端返回包装格式可在联调时集中调整服务层。

| 方法和路径 | 用途 | 当前后端 |
| --- | --- | --- |
| `POST /auth/login` | `{email,password}` → `{access_token,user}` | 待实现 |
| `PATCH /users/me` | 修改 `display_name` | 待实现 |
| `GET/POST /agents`、`PATCH/DELETE /agents/{id}` | Agent 列表及配置管理 | 待实现 |
| `GET/POST /model-configs`、`PATCH/DELETE /model-configs/{id}` | 模型配置管理 | 待实现 |
| `GET/POST /sessions`、`PATCH/DELETE /sessions/{id}` | 会话列表、创建、修改、删除 | 待实现 |
| `GET /sessions/{id}/messages` | 用户可见消息历史 | 待实现 |
| `POST /chat/stream` | `{message,session_id}` → AgentCore 标准 SSE | 已实现 |
| `GET /health`（无 `/api/v1` 前缀） | 服务连接状态 | 已实现 |

登录用户 DTO：`id,email,display_name,role_code,tenant_id,tenant_name`。服务端需从认证上下文确定用户及租户，禁止信任浏览器提交的角色。

Agent 核心字段：`name,description,model_config_id,system_prompt,is_enabled`；`category/icon` 是本版界面的展示扩展字段。模型核心字段：`name,provider,model,base_url,credential_ref,temperature,max_tokens,is_enabled`。会话使用 `agent_id,title,status`，`starred` 为收藏扩展字段。当前数据库没有 `category/icon/starred` 列；后端接入这些增强功能前需确定持久化方案并添加显式迁移，或由接口提供展示元数据。不要将任意前端字段直接写入 ORM。

消息读取只映射 `user/assistant` 角色和公开字段，丢弃内部角色与额外 SDK 字段。客户端不会将历史记录重新发送给模型；单次 SSE 只发送当前消息及 `session_id`，符合 MySQL 与 nanobot 的职责划分。现有后端 SSE 当前使用运行时默认 Agent；平台接入后，须先校验会话归属，再从受控会话记录解析 Agent/模型配置，不能假设仅有前端选择就已改变执行配置。

前端管理按钮按 `owner/admin` 显示可用状态，但真正 RBAC、租户隔离与字段读取权限必须由后端实现。JWT 签发/验证、Argon2id 密码校验、注册/重置邮件与实际配置凭据解析均未在本次前端中实现。

## 运行与数据保护

- 对话回调绑定发起时的会话；切换会话不会串流。准备会话与生成期间拒绝重复发送。
- 停止或退出通过 AbortController 取消读取；未完成消息和工具标记为已停止。退出后的迟到接口响应不能恢复已清空的工作空间。
- 最终 `run.completed.content` 替换增量内容，避免重复追加；失败、异常 EOF、格式错误均显示未完成状态，绝不自动重试 POST。
- 原始 HTML 禁用，Markdown 再经 DOMPurify 过滤；外链使用 `noopener noreferrer`，远程图片/媒体不会自动加载。
- 模型表单只接收 `env:` / `secret:` 凭据引用，拒绝明文密钥以及含用户密码或查询参数的服务地址。错误弹窗不展示后端堆栈与原始错误体。

## 验证

前端包含原有 SSE 协议测试，以及 Pinia 状态、配置关联、消息归属、取消、退出清理、API DTO、凭据边界和 Markdown 渲染测试。后端新增生产静态资源与 SPA 路由测试。

```sh
npm test --prefix frontend
npm run typecheck --prefix frontend
npm run format:check --prefix frontend
npm run build --prefix frontend
AGENTCORE_MYSQL_TEST=1 python3 -m pytest -q
```

浏览器已人工检查七个页面、Agent/模型保存、会话筛选、个人信息编辑、流式演示与主动停止，以及 390px 手机断点和侧栏可访问性。真实模型与新增平台 API 的联调，需等待后端认证及资源接口接入。
