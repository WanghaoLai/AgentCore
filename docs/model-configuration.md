# 模型配置与个人 API Key

当前页面支持直接输入服务商 API Key，无需普通用户修改 `.env`。默认运行于本地可信环境；应用层的归属检查不等于生产级多租户隔离。

## 使用步骤

1. 真实登录后打开“模型配置”，点击“添加模型”。owner、admin、member 都可新增自己的配置；viewer 只读。
2. 选择服务商，系统根据 nanobot 的服务商元数据自动填充默认地址。Qwen 可选择北京或新加坡接入点；其他地域、业务空间和自建网关可编辑地址。Custom 需要手动填写 Base URL。
3. 输入 API Key。默认隐藏，点击小眼睛可查看本次输入；输入完成失焦后尝试获取模型，也可点击“获取模型”。Ollama 可以不填 Key。
4. 在可搜索下拉框选择模型；接口不可用、没有列出目标模型或使用专属部署时，可以手动输入模型 ID 并回车确认。
5. 按模型实际支持范围设置温度和输出 token 上限。点击“测试连接”会发送一次简短生成请求，可能产生少量费用；不会自动反复测试。
6. 保存后新建个人 Agent，关联该模型，再到工作台创建会话。

获取列表成功只表示列表接口可用，不能保证所选模型支持对话、流式输出或工具调用。列表失败也不一定代表 Key 错误；页面允许手动输入。真实生成测试是独立按钮，Agent 工具能力仍需实际对话验证。

## 保存、更换与移除

- 保存后只返回“已配置”、密钥末尾掩码、来源和管理权限，不返回完整 Key 或密文。
- 再次编辑时输入框为空；留空保持原密钥，输入新值替换旧密钥。
- “移除凭据”会在保存后删除密文，并自动禁用需要 Key 的模型；取消编辑不会删除。
- 切换服务商、地址或 Key 会取消旧列表请求，丢弃迟到结果；改变所选模型会清除旧连接测试状态。otin- 已保存密钥绑定当前服务商/地址。改变目标后必须重新输入 Key；后端不会拿旧密钥静默请求一个新地址。
- 关闭弹窗、切换页面时清空输入。Raw Key 不进入持久化 Pinia 模型、localStorage 或 sessionStorage。演示空间不接收真实密钥，不调用服务商。

## 归属与兼容

新增模型和 Agent 默认为个人配置，只允许本人管理、调用。同租户其他用户（包括管理员）不能直接读取、修改、测试或借用私人密钥。会话创建和实际运行都会再次校验模型及 Agent 的归属，防止只隐藏页面却仍可通过 API 调用。

已有模型和 Agent 在迁移后保留原数据，owner_user_id 为 NULL，维持原有租户共享与管理员管理规则；旧 env:NAME 引用继续生效。共享 Agent 不能改绑私人模型，需新建个人 Agent。旧共享配置不直接接收个人 Key，用户应新增个人模型配置；本阶段不增加私人密钥共享、密钥回显或共享额度功能。

当前名称仍遵循原有租户内唯一约束。用户可用自己的名称区分配置。

## 密钥存储与 Runtime

- `model_credentials` 保存 AES-256-GCM 密文、掩码、版本及归属；每次加密使用新的随机 nonce，并把租户、用户和凭据 UUID 作为认证附加数据，防止密文被挪到其他凭据行后继续解密。
- 平台加密主密钥独立于数据库和 JWT 签名密钥。可在服务端设置 `CREDENTIAL_ENCRYPTION_KEY`（32 字节密钥的 URL-safe Base64），或使用首次启动自动生成的 `.local/credential.key`（0600，Git 忽略）。普通用户不需修改环境文件。
- 备份数据库时必须另行保护并备份这份加密密钥。丢失/换掉后旧凭据不能解密，需要恢复原密钥或由用户重新填写。首版没有多版本主密钥轮换服务。
- 使用真实 SDK 的 `Config`、`AgentLoop.from_config` 与 `Nanobot` 公共构造入口在内存中组装，继续复用原生运行和流式机制。不会为用户切换进程全局环境变量，也不把明文 Key 写入生成配置文件。
- Runtime 仍绑定原有实例路径以保持 nanobot 原生会话位置；旧自动生成的 config.json 在运行时移除，存储命名空间保持不变。
- SDK 原生历史与 MySQL 可见消息继续分工。用户原始输入、内部上下文仍可能保存在 SDK 私有运行数据中，不应将整个 `.local` 当作公开文件目录。

## 模型发现与接口

OpenAI 兼容服务优先复用仓库中 `nanobot.webui.settings_models.provider_models_payload` 的查询与解析逻辑，由 AgentCore 注入有超时、大小限制及禁止重定向的 HTTP 传输。Claude 使用其独立分页接口，最多读取 5 页。结果只返回允许的模型 ID/标签，不透传服务商任意字段或异常正文。

参考官方协议：[DeepSeek 模型列表](https://api-docs.deepseek.com/api/list-models/)、[Claude Models](https://platform.claude.com/docs/en/api/models/list)、[百炼地域说明](https://help.aliyun.com/zh/model-studio/regions/)。服务商地址和 API 会演进，专属域名/不同地域不保证共用一个模型列表接口；失败可手动配置。

| 接口（统一 /api/v1） | 用途 |
| --- | --- |
| GET /model-providers | 服务商、默认地址、地域接入点、是否需要 Key |
| GET/POST /model-configs | 读取公开配置 / 保存个人配置与 write-only api_key |
| PATCH/DELETE /model-configs/{id} | 更新/删除；空 Key 保持，clear_api_key 移除 |
| POST /model-configs/discover | 使用尚未保存的 Key 获取列表，不落库 |
| POST /model-configs/test | 使用尚未保存的 Key 测试实际生成，不落库 |
| POST /model-configs/{id}/discover | 授权后使用已保存 Key，或本次新输入的 Key 获取列表 |
| POST /model-configs/{id}/test | 授权后测试选定模型 |

上游认证失败映射为平台 422 和固定错误码，不冒充平台 JWT 失效而退出登录。模型列表请求不跟随服务商重定向；生成请求复用 SDK Provider。连接前阻止元数据/link-local 地址。当前允许本机和局域网模型端点，面向可信本地部署，不宣称完整网络沙箱。

## 升级与验证

```sh
./stop.sh
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini upgrade head
PYTHONPATH=backend .venv/bin/alembic -c backend/alembic.ini check
./start.sh
```

`0003_model_credentials` 新增凭据表、模型的 credential_id/owner_user_id、Agent 的 owner_user_id 及关联约束，不删除已有配置。启动检查要求数据库已升级。降级会丢失密钥，因此迁移拒绝自动执行破坏性降级。

```sh
AGENTCORE_MYSQL_TEST=1 .venv/bin/python -m pytest -q
npm test --prefix frontend
npm run build --prefix frontend
# 真实浏览器 + 临时 MySQL + 本地受控服务商，需先安装匹配的 Playwright 浏览器
PLAYWRIGHT_BROWSERS_PATH="$PWD/.local/playwright" AGENTCORE_MYSQL_TEST=1 AGENTCORE_BROWSER_TEST=1 .venv/bin/python -m pytest backend/tests/test_platform_mysql.py -q
```

验收覆盖加密、认证附加数据、轮换/移除、不回显、私有资源越权、SDK 模型列表解析、错误过滤、前端迟到响应、输入不持久化，以及真实 SDK 请求和浏览器联调。测试不会使用用户真实服务商密钥或消耗外部模型额度。

本次验收：后端 130 项、前端 63 项通过，包含真实 SDK 与浏览器闭环；生产构建、类型/格式检查通过。实际 agentcore 已升级至 0003_model_credentials，Alembic check 无差异，原有配置保留。
