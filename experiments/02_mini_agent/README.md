# MiniAgent（轻量版）

不依赖 nanobot / LangChain / LangGraph，使用 **OpenAI 官方 Python SDK** 实现的极简 Agent。
保留完整能力：多轮对话、Tool Calling、工具注册与参数校验、Agent Loop、最大循环限制、
错误处理、Hooks、Token 统计与流式输出。

## 文件

| 文件 | 职责 |
| --- | --- |
| `config.py` | 从环境变量 / `.env` 读取配置 |
| `llm.py` | OpenAI SDK 封装：普通调用、流式输出、工具调用解析 |
| `tools.py` | 工具注册、JSON Schema 生成、参数校验与三个内置工具 |
| `history.py` | 多轮消息历史 |
| `hooks.py` | 极简 Hooks |
| `agent.py` | Agent Loop 与事件流 |
| `main.py` | 命令行入口 |

## 快速开始

```bash
cd experiments/02_mini_agent
pip install -r requirements.txt

# 在 .env 中填入 MINI_AGENT_API_KEY（必要时设置 BASE_URL / MODEL）
python main.py
```

```bash
python main.py -p "帮我算一下 (12+3)*4"   # 单次提问
python main.py --no-stream              # 关闭流式
python main.py --list-tools             # 查看工具
```

交互命令：`/help`、`/tools`、`/stats`、`/clear`、`/exit`；
也可以直接输入 `exit`（或 `quit`）退出。

## 配置

优先级：环境变量 > `.env` > 默认值。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MINI_AGENT_API_KEY` | 必填 | 也兼容 `OPENAI_API_KEY`、`DEEPSEEK_API_KEY` |
| `MINI_AGENT_BASE_URL` | `https://api.openai.com/v1` | 任何 OpenAI 兼容地址 |
| `MINI_AGENT_MODEL` | `gpt-4o-mini` | 模型名 |
| `MINI_AGENT_MAX_ITERATIONS` | `8` | Agent 最大循环次数 |
| `MINI_AGENT_TEMPERATURE` | `0.7` | 采样温度 |
| `MINI_AGENT_TIMEOUT` | `60` | 请求超时（秒） |
| `MINI_AGENT_STREAM` | `true` | 默认是否流式 |
| `MINI_AGENT_SYSTEM_PROMPT` | 内置 | 系统提示词 |
| `MINI_AGENT_FILE_ROOT` | 项目目录 | `read_test_file` 的沙箱根目录 |

## 内置工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `calculator` | `expression` | AST 白名单安全计算 `+ - * / // % **` 与括号 |
| `get_current_time` | `timezone?`、`time_format?` | 获取指定 IANA 时区的当前时间 |
| `read_test_file` | `path`、`max_bytes?` | 读取沙箱内的 UTF-8 文本文件 |

- 不提供 Shell / 命令执行工具；
- 计算器不使用 `eval`，只接受数字、括号与白名单运算符；
- 文件读取只接受相对路径，拒绝越界路径、隐藏文件（如 `.env`）与二进制文件。

参数校验（`tools.py`）会检查：JSON 是否为对象、未知参数、必填项、类型、
`enum`、`minimum` / `maximum`。校验失败会把错误作为工具结果交还给模型修正。

## Hooks

`Hooks` 支持同步 / 异步回调，`"*"` 可监听所有事件；回调异常不会中断 Agent。

```python
@agent.hooks.on("tool_end")
def on_tool(data):
    print(f"工具 {data['name']}：{data['content']}")

@agent.hooks.on("llm_end")
async def on_llm(data):
    print("本次用量：", data["response"]["usage"])
```

事件：`agent_start`、`iteration_start`、`text_delta`、`llm_end`、
`tool_start`、`tool_end` / `tool_error`、`max_iterations`、`agent_end`。

## Token 统计

优先使用 SDK 返回的 `usage`；流式请求通过 `stream_options.include_usage` 获取，
接口不支持时自动去掉该参数重试。若服务端仍未返回 usage，则按字符数粗略估算，
并在输出中标记为“估算”。

## Agent Loop

```text
用户输入 → 调用模型 → 有 tool_calls？
                         ├─ 否：结束（completed）
                         └─ 是：执行工具 → 追加 tool 消息 → 下一轮
达到最大次数 → 结束（max_iterations）；调用失败 → 结束（error）
```

## 限制

- 仅支持 OpenAI 兼容协议；
- 工具顺序执行，未做并行；
- 历史仅保存在内存中，退出即丢失；
- 文件沙箱是应用层限制，不是操作系统级安全边界。
