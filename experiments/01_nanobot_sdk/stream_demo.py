import asyncio

from nanobot import STREAM_EVENT_TEXT_DELTA, Nanobot


async def main():

    async with Nanobot.from_config() as bot:

        async for event in bot.stream(
            "详细介绍什么是 Agent Harness。"
        ):

            if event.type == STREAM_EVENT_TEXT_DELTA:
                print(
                    event.delta,
                    end="",
                    flush=True
                )

        print()


if __name__ == "__main__":
    asyncio.run(main())
