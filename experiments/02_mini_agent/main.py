"""MiniAgent 命令行入口。

    python main.py                 # 交互式多轮对话
    python main.py -p "1+1 等于几"  # 单次提问
    python main.py --no-stream     # 关闭流式输出
    python main.py --list-tools    # 查看工具
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from agent import Agent, RunResult
from config import ConfigError, Settings, load_settings
from tools import ToolRegistry, build_default_registry

HELP = "/help  /tools  /stats  /clear  /exit（也可直接输入 exit）"


def main() -> int:
    parser = argparse.ArgumentParser(description="MiniAgent：基于 OpenAI SDK 的最小 Agent")
    parser.add_argument("-p", "--prompt", help="单次提问后退出")
    parser.add_argument("--no-stream", action="store_true", help="关闭流式输出")
    parser.add_argument("--list-tools", action="store_true", help="列出工具后退出")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(levelname)s: %(message)s",
    )

    try:
        settings = load_settings()
    except (ConfigError, ValueError) as exc:
        if args.list_tools:
            _print_tools(build_default_registry())
            return 0
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    if args.list_tools:
        _print_tools(build_default_registry(settings.file_root))
        return 0

    try:
        return asyncio.run(_run(settings, args))
    except KeyboardInterrupt:
        print("\n已退出。")
        return 0


async def _run(settings: Settings, args: argparse.Namespace) -> int:
    if args.no_stream:
        settings.stream = False

    async with Agent(settings) as agent:
        if args.prompt:
            await _ask(agent, args.prompt, echo=True)
            return 0

        print("MiniAgent 交互模式（/help 查看命令，输入 exit 或 /exit 退出）")
        while True:
            try:
                text = input("\n你> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n再见。")
                return 0
            if not text:
                continue

            # 直接输入 exit / quit（不区分大小写）也可退出
            if text.lower() in {"exit", "quit"}:
                print("再见。")
                return 0

            if text.startswith("/"):
                if text in {"/exit", "/quit"}:
                    print("再见。")
                    return 0
                if text == "/help":
                    print(HELP)
                elif text == "/tools":
                    _print_tools(agent.registry)
                elif text == "/stats":
                    _print_stats(agent)
                elif text == "/clear":
                    agent.clear()
                    print("已清空对话历史与统计。")
                else:
                    print("未知命令，输入 /help 查看。")
                continue

            try:
                await _ask(agent, text)
            except KeyboardInterrupt:
                print("\n已中断本次回答。")


async def _ask(agent: Agent, text: str, *, echo: bool = False) -> None:
    if echo:
        print(f"\n你> {text}")

    result = None
    printed = False
    async for event in agent.run_stream(text):
        kind = event["type"]
        if kind == "text":
            print(event["text"], end="", flush=True)
            printed = True
        elif kind == "tool_start":
            if printed:
                print()
                printed = False
            print(f"  [工具] {event['name']}({_short(event['arguments'])})")
        elif kind == "tool_end":
            status = "成功" if event["ok"] else "失败"
            print(f"  [结果] {status}：{_short(event['content'], 180)}")
        elif kind == "error":
            print(f"\n[错误] {event['message']}", file=sys.stderr)
            printed = False
        elif kind == "done":
            result = event["result"]

    if printed:
        print()
    if result is not None:
        _print_result(result)


def _print_result(result: RunResult) -> None:
    usage = result.usage
    source = "估算" if usage["estimated"] else "API"
    print(
        f"[Token] 本轮 {usage['total_tokens']}"
        f"（prompt {usage['prompt_tokens']} / completion {usage['completion_tokens']}，{source}）"
    )
    if result.tools_used:
        print(f"[工具] {', '.join(result.tools_used)}")
    if result.stop_reason == "max_iterations":
        print(f"[提示] 达到最大循环次数 {result.iterations}。")
    if result.stop_reason == "error" and result.error:
        print(f"[错误] {result.error}", file=sys.stderr)


def _print_stats(agent: Agent) -> None:
    print(f"LLM 调用 {agent.llm_calls} 次 / 工具调用 {agent.tool_calls} 次 / 错误 {agent.errors} 次")
    print(
        f"累计 Token：{agent.usage['total_tokens']}"
        f"（prompt {agent.usage['prompt_tokens']} / completion {agent.usage['completion_tokens']}）"
    )


def _print_tools(registry: ToolRegistry) -> None:
    for schema in registry.schemas():
        function = schema["function"]
        print(f"- {function['name']}：{function['description']}")


def _short(text: str, limit: int = 120) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


if __name__ == "__main__":
    raise SystemExit(main())
