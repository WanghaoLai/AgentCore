import asyncio

from nanobot import Nanobot


async def main():

    async with Nanobot.from_config() as bot:

        await bot.run(
            "我的测试项目名称为 AgentCore。",
            session_key="experiment:session"
        )

        result = await bot.run(
            "我的测试项目名称是什么？",
            session_key="experiment:session"
        )

        print(result.content)


if __name__ == "__main__":
    asyncio.run(main())