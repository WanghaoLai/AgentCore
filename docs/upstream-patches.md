# 固定上游源码补丁记录

## Task 2.4：nanobot U0 与最小 U1

2026-11-19。输入为本仓库 nanobot-ai 0.4.1 固定快照，基线提交 `2fd3116`；不是重新下载外部 HEAD。MIT LICENSE、THIRD_PARTY_NOTICES 和原有版权声明均保留。Learn Claude Code、DeerFlow 没有修改。

原始 nanobot 全树 SHA-256：`c3becd34f2a58157c98c57f716f34ecceff5f8d9f1e8a871d6bc60c8edc7be09`。

Task 2.4 补丁后全树 SHA-256：`60b3695e272a066809090224c3af4a846de943e84e69a79a75eb737a234456d0`，2468 个跟踪文件。当前校验清单见 [upstream-versions.json](upstream-versions.json)，验证方式为 `python scripts/verify_upstreams.py`。

### 原因与范围

仅覆写 Registry.execute 无法控制 Runner 的直接 Tool.execute；代理 Tool 会破坏原生 MCP wrapper 类型、服务器归属、重连和清理。SessionPolicy 受限视图及 SubagentManager 新 Registry 也会丢失策略。已有公开接口不能完整覆盖，因此作下列最小扩展；平台不修改主 Loop 算法，不复制 schema 校验、工具调度、MCP 或子任务管理。

| 补丁 | 文件 / 符号 | 改动与默认兼容性 |
| --- | --- | --- |
| U0 | [tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py)：ToolRegistry、ToolExecutionAborted | 新增可选异步 execution_interceptor；execute_prepared 保持原始 Tool 和参数；restricted 保留 interceptor 与原始对象；直接 execute 复用该入口；显式透传控制异常 |
| U0 | [tools/execution.py](../references/nanobot/nanobot/agent/tools/execution.py)：_execute_tool_call_inner | 准备完成后委托 execute_prepared，传 call_id；控制异常与取消同样透传，一般工具异常仍按原生转换 |
| U0 | [loop.py](../references/nanobot/nanobot/agent/loop.py)：_restore_turn | SessionPolicy 过滤改用 restricted，保留执行约束 |
| 最小 U1 | [subagent.py](../references/nanobot/nanobot/agent/subagent.py)：__init__、_build_tools、_create_task | 可选 tool_registry_factory 和同步 before_spawn；factory 错误不降级；guard 在 session、Task、运行记录分配前执行 |
| 最小 U1 | loop.py：__init__ | 仅转传 subagent_registry_factory 与 subagent_before_spawn；from_config 原有 extra 参数通道不变 |

无 interceptor 时仍执行 native Tool.execute；无 factory/guard 时原生子任务路径不变。新增身份检查拒绝已从当前 Registry 移除或替换的 prepared Tool，避免使用失效准备结果执行。接口仅供可信进程内代码调用，execute_prepared 的调用方仍须先 prepare_call；它不是不可信 RPC 入口。

ToolExecutionAborted 是普通 RuntimeError 子类，通过明确的 except 分支透传，没有用 BaseException 绕过异常处理。业务拒绝由平台 interceptor 返回 ToolResult.error(error_code="policy_denied")；执行控制失效抛出该控制异常。原生错误提示、事件和普通工具异常处理保留。

### U1 与原设计差异

原设计提出 registry factory 加额外 turn Hook factories。本任务实际增加 registry factory 和 **创建前 guard**，平台始终关闭真实子 Agent 创建。没有添加尚无消费场景的 child Hook factory，也没有宣称已完成 child scope、生命周期和根预算传播。factory 已用于真实 _build_tools 验证；guard 已覆盖 spawn/run_inline 两个创建入口且分配数量为零。未来开放真实子 Agent 时需另行完成作用域、Hook 预构造、预算、异常和取消验收。

### 验证、回滚与版本维护

验证明细见 [Task 2.4 实施记录](phase2-task2.4.md)：平台真实 Runner/SDK 测试、341 项受影响原生回归，以及 2 项本机 HTTP MCP 重连测试。后两项最初受沙箱端口限制，解除该测试环境限制后通过；未跳过。原生异步回归使用上游已声明的 pytest-asyncio 开发依赖，平台开发清单补入该测试依赖，无新生产依赖。

回滚本任务完整 commit（包含调用侧、原生修改、指纹和测试），不能仅回滚 native 扩展而保留启用的治理调用侧。存在后续提交时按 Git 依赖检查后 revert；不得硬重置用户内容。关闭 HARNESS 可恢复既有平台能力装配，但保留可选原生扩展；旧调用者不传新参数时走原有能力路径。

升级 nanobot 时先比较上述四个源码文件和实际调用链，重放全部扩展契约及受影响原生测试，再更新清单；不允许仅改指纹以掩盖补丁丢失。


## Task 2.5：nanobot U2 模型尝试准入

2026-11-19，输入为 Task 2.4 提交 `1fe2352` 后快照，SHA-256 `60b3695e272a066809090224c3af4a846de943e84e69a79a75eb737a234456d0`。本次后当前 SHA-256：`053fd9d5e67d2e25e9245af957a1e8e39e575b2017668298af08a4398f5b83de`，仍为 2468 个跟踪文件。此前 U0/最小 U1 保留；两个其他参考项目和所有许可证不变。

- [providers/base.py](../references/nanobot/nanobot/providers/base.py)：新增可选 LLMCallInterceptor / set_llm_call_interceptor；_safe_chat 和 _safe_chat_stream 在普通错误转换区外委托 interceptor，原逻辑保留于 uncontrolled 方法。默认 None 兼容；已有 observer 和 usage 流程不改写。
- [providers/fallback_provider.py](../references/nanobot/nanobot/providers/fallback_provider.py)：把 interceptor 转传 primary 与延迟 fallback 叶子；ExecutionControlError 不转换成模型错误，也不在候选创建失败分支跳过。常规 retry 路径在叶子计数。
- [agent/runner.py](../references/nanobot/nanobot/agent/runner.py)：迭代耗尽后的额外收尾透传 ExecutionControlError，普通模型失败仍按原生降级。
- [agent/execution_policy.py](../references/nanobot/nanobot/agent/execution_policy.py)：复用已有 ExecutionControlError，扩展其描述；InboundMessage 仅用于类型注解，移入 TYPE_CHECKING，避免 Provider → bus → Provider 循环导入。不增加第二个控制异常总线。

未改写 retry、fallback 路由、Consolidator/Memory、主循环或客户端发送点；U3 没有实施。普通 RuntimeError 仍按原错误转换；只有已有的明确执行控制异常透传。raw chat / chat_stream、uncontrolled 方法及任意可信 Python 自行发送不作为受管业务 API；当前平台实际执行通过 retry-managed native safe-call，已检查所有 Provider 的覆盖/覆写点，只有 FallbackProvider 有额外 retry 装配。

验证见 [Task 2.5](phase2-task2.5.md)：真实重试、fallback、收尾、摘要降级和受控 native child 的根预算，原生默认行为回归，以及开启 Harness 的 OTLP 基线。关闭 Harness 时不安装 interceptor；运行中已隔离 worker 不通过关开恢复。回滚须同时撤销本任务调用侧与原生接口，并恢复上一版指纹；不能单独删 setter 后以无预算方式继续执行。

## Task 2.7：结构化工具结果的写盘失败回退

2026-11-20，输入为 `061378c` 的固定快照，nanobot 指纹仍为 `053fd9d5e67d2e25e9245af957a1e8e39e575b2017668298af08a4398f5b83de`。仅修改 [agent/context_governance.py](../references/nanobot/nanobot/agent/context_governance.py) 的 ContextGovernor.normalize_tool_result.persist_text：在单个文本块的原生持久化调用处捕获普通异常，使用已有 truncate_text 回退，日志仅为固定文本。

必要原因：旧的外围 catch 对 str 已会截断，但对多模态 list 直接返回 original_result，磁盘满时长文本块恢复为无界原文。平台只能从 native Hook 观察已完成结果，不能靠返回值替换该结果；另写平台压缩器会重复原生逻辑。因此将回退局限于原生单块函数，不改主循环、摘要算法、配对或正常的完整引用路径。合法 list 的文本块逐个回退，图片/其他块保持结构和原对象，输入不被原地修改；不对任意 list/dict 做 str。read_file 既有豁免和 max_chars<=0 的原生禁用语义保留，平台配置强制正上限。总块数、图像字节和未识别结构的外部工具输入限制仍由未来具体工具契约验收，不宣称此补丁提供通用对象内存沙箱。

修改后仍为 2468 个跟踪文件，SHA-256 为 `a31dfe09c1487cf669c8ee86e6d23e985ec6f8d2adcd3e3ce7d0dbecded210fe`。Learn Claude Code/DeerFlow、许可证及版权不变。平台专项验证 str/list 写盘失败，多模态保留；受影响原生 8 组测试 **186 passed**，命令及其余结果见 [Task 2.7](phase2-task2.7.md)。回滚须同时恢复补丁、指纹和对应验收；不能仅改指纹掩盖源码差异。

## Task 2.8：MCP 原始身份与注册过滤

2026-11-20，输入为 `050b8f1` 的固定快照，nanobot SHA-256 为 `a31dfe09c1487cf669c8ee86e6d23e985ec6f8d2adcd3e3ce7d0dbecded210fe`。仅扩展两个既有文件，不重写 MCP 协议、连接/重连/关闭或 Agent Loop：

- [tools/registry.py](../references/nanobot/nanobot/agent/tools/registry.py)：ToolRegistry 可选同步 registration_filter(registry, tool)，返回 False 时不写入实例/schema 缓存；错误直接传播；restricted 保留同一过滤器。默认 None 兼容原有调用者。平台借此在发现/重连/动态注册前核对能力并防止别名覆盖。已有 ToolExecutionAborted 公开异常名补入 N818 兼容说明，避免为命名规则破坏前期扩展接口。
- [tools/mcp.py](../references/nanobot/nanobot/agent/tools/mcp.py)：三个原生 wrapper 新增公开 mcp_identity，返回 kind/server_name/原始工具名、URI 或 prompt 名/readonly。Tool readonly 独立保存明确 readOnlyHint=True，Resource/Prompt 为 True；不把 idempotentHint 或原 replay_safe 当作只读权限，不改 Tool.read_only 并发分类。

必要原因：原 native enabled_tools 的工具子集会跳过资源/提示，`["*"]` 才发现全部；执行拦截不能阻止未授权 schema 暴露给模型。原模型别名会清洗/截断，且没有公开 raw identity 接口。覆写私有属性或代理 Tool 会破坏类型/重连契约；新增两个小型公开扩展比复制整个 Client/Registry 更小。平台仍使用原 MCPProvider 的 server_loader 和生命周期，只在同一 Registry 分别核对登记与执行；发现失败不退化为全量授权。

补丁后仍为 2468 个跟踪文件，SHA-256 为 `fc4d31d4d36f89087f3dcb9a100fcd1d30bbd1d9712f0e6e35962d62a22f07aa`。Learn Claude Code/DeerFlow 指纹、许可证和版权不变。原生受影响 14 组回归 **417 passed，0 skipped**，含真实本机 HTTP 重连及默认无 filter 的行为；平台真实 stdio/HTTP、受限视图、碰撞、取消和执行计数见 [Task 2.8](phase2-task2.8.md)。

回滚需整体恢复本任务运行装配、这两处扩展和旧指纹；不允许只移除注册过滤器仍继续装配 MCP。升级上游时核对原始身份来源、readonly 语义、所有 register 调用与 restricted/重连路径，再运行原生和平台协议验收，不能只更新 hash。
