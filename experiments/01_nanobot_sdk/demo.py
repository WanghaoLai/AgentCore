import asyncio

from nanobot import Nanobot


async def main():

    async with Nanobot.from_config() as bot:

        result = await bot.run(
            "请简要介绍 AI Agent 的工作原理。"
        )

        print("回答：", result.content)
        print("使用的工具：", result.tools_used)
        print("Token 使用量：", result.usage)
        print("停止原因：", result.stop_reason)


if __name__ == "__main__":
    asyncio.run(main())